#!/usr/bin/env python3
"""USV Bathymetry Boat — the one file you run.

Full autonomous survey mission in a single command (all subsystems are
imported from the ``usv`` package as an API — no other file needs to be
opened or run):

    python main.py                          # GUI: file dialog -> camera + telemetry
    python main.py --boundary missions/input/survey.kml
    python main.py --no-simulate            # REAL hardware on the Raspberry Pi
    python main.py --headless --simulate --boundary missions/input/sample_survey.kml
    python main.py --hardware-test          # per-subsystem PASS/FAIL table
    python main.py --help

Workflow — every phase is printed to the console for reference:

  PHASE 1/6  STARTUP + CAMERA: config, hardware self-test, camera is started
             BEFORE anything is armed so video is live for the whole mission.
  PHASE 2/6  BOUNDARY KML: the survey boundary is selected with a native
             "choose file" dialog on the boat's display (or --boundary).
  PHASE 3/6  PLAN: a lawnmower ("boustrophedon") waypoint grid is generated
             from the KML and exported to output/csv/<mission_id>/waypoints.csv.
  PHASE 4/6  HOME: the GNSS/DGPS receiver is turned on and the current live
             fix is averaged into a validated home position.
  PHASE 5/6  CHECKS + ARM: pre-arm checks (GNSS health, battery voltage,
             thrusters, mission, home) run; on any failure the motors are
             NOT armed. On success the motors are armed.
  PHASE 6/6  MISSION + LOGGING: the boat runs the waypoint plan using the
             exact GNSS/DGPS fix; telemetry.csv is logged every second and
             summary.csv (mission ID, home, waypoints, battery, ...) plus a
             JSON report are written when the mission ends.

Fail-safe behaviour (PHASE 6): on a sudden breakdown or critical issue the
boat automatically returns to the stored home position (battery critical,
thruster failure, non-GNSS sensor timeout). Loss of GNSS holds the boat in
place (it cannot steer home without a fix), and the physical E-stop stops
everything immediately.
"""

from __future__ import annotations

import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent / "src"))

from usv.application import Application, ApplicationPaths
from usv.cli import parse_args
from usv.exceptions import USVError
from usv.persistence.csv_export import TelemetryCsvLogger, write_waypoints_csv


# --------------------------------------------------------------------------- #
# console helpers
# --------------------------------------------------------------------------- #
def _now() -> str:
    # Wall-clock phase timestamps for the console (display only, not persisted).
    return datetime.now().strftime("%H:%M:%S")  # noqa: DTZ005


def _step(message: str) -> None:
    print(f"[{_now()}] {message}", flush=True)


def _pick_boundary_console(kml_dir: str) -> str:
    """Numbered-menu KML selector for headless/SSH operation."""
    d = Path(kml_dir)
    if not d.is_dir():
        raise USVError(f"Boundary directory not found: {kml_dir}")
    candidates = sorted(d.glob("*.kml")) + sorted(d.glob("*.kmz"))
    if not candidates:
        raise USVError(
            f"No .kml/.kmz files in {kml_dir} — place a survey boundary KML there "
            "or pass --boundary path/to/file.kml"
        )
    _step("Select a survey boundary KML file:")
    for i, c in enumerate(candidates):
        print(f"  [{i}] {c.name}")
    while True:
        try:
            choice = input(f"Choice [0-{len(candidates) - 1}]: ").strip()
            if choice == "" and len(candidates) == 1:
                return str(candidates[0])
            idx = int(choice)
            if 0 <= idx < len(candidates):
                return str(candidates[idx])
        except (ValueError, EOFError):
            pass
        print("Invalid selection, try again.")


# --------------------------------------------------------------------------- #
# mission workflow
# --------------------------------------------------------------------------- #
def _run_mission_workflow(app: Application, args, boundary: str) -> int:
    """Run the whole mission once a boundary KML path is known.

    This is shared by GUI mode (background thread, boundary chosen on the
    tk main thread) and headless mode (console picker / --boundary).
    """
    # PHASE 3/6 — Generate the lawnmower waypoint plan from the uploaded KML.
    mission = app.load_mission_from_kml(boundary, line_spacing_m=args.line_spacing)
    _step(
        f"[PHASE 3/6] Lawnmower plan generated: {len(mission.waypoints)} waypoints, "
        f"{mission.line_spacing_m:.1f}m line spacing"
    )
    _step(f"[PHASE 3/6] Planned KML: missions/planned/{mission.id}.kml")
    waypoints_path = write_waypoints_csv(mission, Path(args.out_dir))
    _step(f"[PHASE 3/6] Waypoint table written: {waypoints_path}")

    # PHASE 4/6 — Turn on GNSS and take the current live position as home.
    _step("[PHASE 4/6] Acquiring home position from the live GNSS/DGPS fix...")
    home = app.acquire_home()
    _step(
        f"[PHASE 4/6] Home position: {home.latitude:.6f}, {home.longitude:.6f} "
        f"({home.num_samples} samples, stddev {home.std_dev_m:.2f}m) valid={home.valid}"
    )

    # PHASE 5/6 — Pre-arm checks. On any failure the motors will NOT be armed.
    _step("[PHASE 5/6] Running pre-arm checks...")
    failures = app.pre_arm_checks()
    for f in failures:
        _step(f"[PHASE 5/6] Pre-arm check FAILED: {f}")
    if failures:
        _step("[PHASE 5/6] Pre-arm checks FAILED — motors will NOT be armed.")
        return 1
    _step(
        "[PHASE 5/6] Pre-arm checks PASSED: GNSS healthy, battery voltage OK, "
        "thrusters present, mission loaded, home set"
    )

    # PHASE 5/6 — Arm the motors.
    app.build_executor()
    app.arm()
    _step("[PHASE 5/6] Motors ARMED — thrusters enabled, ready to run the survey.")

    # PHASE 6/6 — Run the mission; sample telemetry into CSV at 1 Hz in parallel.
    csv_logger = TelemetryCsvLogger(mission.id, Path(args.out_dir))
    sampler = _TelemetrySampler(csv_logger, app._build_display_state)
    sampler.start()
    try:
        _step("[PHASE 6/6] Mission started — navigating waypoints using GNSS/DGPS fix.")
        app.run_mission(max_steps=args.max_steps, dt=args.dt)
        _step(f"[PHASE 6/6] Mission loop finished — final state: {app.state.value}")
    finally:
        sampler.stop()
        if app.last_report is not None:
            # A run is only "auto completed" if the survey waypoint plan was
            # finished; early return-home for a breakdown is flagged as such.
            reached = app.last_report.statistics.num_waypoints_reached
            auto = app.last_report.final_state == "COMPLETED" and reached >= len(
                mission.waypoints
            )
            summary_path = csv_logger.finish_summary(
                mission=mission,
                report=app.last_report,
                home=app.home,
                boundary_kml=boundary,
                auto=auto,
            )
            _step(f"[PHASE 6/6] Mission summary CSV written: {summary_path}")
        else:
            csv_logger.close()

    if app.executor is not None and app.mission is not None:
        _step(
            f"[PHASE 6/6] Waypoints reached: {app.executor.current_waypoint_index}/"
            f"{len(app.mission.waypoints)}"
        )
    _step(
        f"[PHASE 6/6] JSON report: {Path(args.out_dir) / 'reports' / f'{mission.id}.json'}"
    )
    _step(f"[PHASE 6/6] Telemetry CSV: {csv_logger.telemetry_path}")
    return 0


def _run_exit_code(app: Application, args, boundary: str | None = None) -> int:
    """Orchestrate the full workflow (boundary selection -> run -> CSV)."""
    if boundary is None:
        if args.headless:
            boundary = args.boundary
            if boundary is None:
                boundary = _pick_boundary_console(args.kml_dir)
        else:
            boundary = _choose_kml_gui(args)
    if not boundary:
        _step("[PHASE 2/6] No survey boundary selected — aborting.")
        return 1
    _step(f"[PHASE 2/6] Survey boundary selected: {boundary}")
    return _run_mission_workflow(app, args, boundary)


class _TelemetrySampler:
    """Samples the application display state into the CSV logger at 1 Hz."""

    def __init__(
        self, logger: TelemetryCsvLogger, state_provider, rate_hz: float = 1.0
    ):
        self._logger = logger
        self._provider = state_provider
        self._interval = 1.0 / rate_hz
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="usv-csv", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._logger.sample(self._provider())
            except Exception:  # noqa: BLE001, S110 - telemetry must not kill the run
                pass


# --------------------------------------------------------------------------- #
# GUI mode
# --------------------------------------------------------------------------- #
def _choose_kml_gui(args) -> str | None:
    """GUI: native "choose file" dialog for the survey boundary KML.

    Must only be called from the tkinter main thread (smoothest on the
    Raspberry Pi display). Falls back to ``--boundary`` when provided.
    """
    if args.boundary:
        return args.boundary
    _step("[PHASE 2/6] Opening file dialog — choose the survey boundary KML file...")
    from usv.ui.gui import pick_kml_file

    chosen = pick_kml_file(initialdir=args.kml_dir)
    return chosen if chosen else None


def _run_gui(app: Application, args) -> int:
    from usv.ui.gui import MissionGUI

    gui = MissionGUI(
        state_provider=app._build_display_state,
        frame_provider=app._camera_mgr.get_frame if app._camera_mgr else None,
    )
    result: dict[str, Any] = {"code": 0, "error": None}

    def worker(boundary: str) -> None:
        try:
            result["code"] = _run_mission_workflow(app, args, boundary)
        except USVError as e:
            result["error"] = str(e)
            result["code"] = 1
        except Exception:  # noqa: BLE001 — surface any failure to the console
            traceback.print_exc()
            result["error"] = "unexpected error (see traceback above)"
            result["code"] = 2
        finally:
            gui.mark_done()

    def on_ready() -> None:
        """Runs on the tkinter main thread once the window is displayed.

        The file dialog must run here (tkinter is single-threaded); the
        mission itself then runs in a background thread so the camera feed
        and telemetry stay live on screen.
        """
        try:
            boundary = _choose_kml_gui(args)
        except USVError as e:
            _step(f"[PHASE 2/6] {e}")
            result["error"] = str(e)
            result["code"] = 1
            gui.mark_done()
            return
        if not boundary:
            result["code"] = 1
            gui.mark_done()
            return
        _step(f"[PHASE 2/6] Survey boundary selected: {boundary}")
        threading.Thread(
            target=worker, args=(boundary,), name="usv-mission", daemon=True
        ).start()

    gui.root.after(100, on_ready)
    gui.run()  # blocks until the window closes (mission done or operator close)
    if result["error"]:
        print(f"Mission failed: {result['error']}", file=sys.stderr)
    return result["code"]


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    simulate = args.simulate is not False
    paths = ApplicationPaths(
        config_path=Path(args.config),
        missions_dir=Path("missions"),
        output_dir=Path(args.out_dir),
        logs_dir=Path("logs"),
    )
    app = Application(
        paths,
        simulate=simulate,
        ui_mode=None if args.headless else "gui",
    )

    try:
        _step(f"USV Bathymetry Boat — simulate={app.simulate} headless={args.headless}")

        # PHASE 1/6 — Startup: config, hardware self-test, camera, UI.
        _step("[PHASE 1/6] Starting up — loading config and hardware...")
        app.initialize()
        _step("[PHASE 1/6] Startup self-test PASSED — application initialized.")
        d = app.diagnostics()
        _step(
            f"[PHASE 1/6] Pre-launch checks: GNSS={d.gnss_healthy} "
            f"battery={d.battery_voltage:.1f}V thrusters={d.propulsion_healthy} "
            f"echo={d.echo_healthy} camera={d.camera_healthy} "
            f"faults={d.active_faults or 'none'}"
        )
        if app._camera_mgr is not None and not app._camera_mgr.is_healthy():
            _step(
                "[PHASE 1/6] WARNING: camera not healthy — the mission will "
                "continue but no video will be recorded."
            )
        _step("[PHASE 1/6] Camera started BEFORE arming (preview/recording live).")

        if args.hardware_test:
            from usv.cli import _run_hardware_test

            return _run_hardware_test(app)

        if args.headless:
            _step(
                "[PHASE 2/6] Headless mode — boundary via --boundary or console menu."
            )
            return _run_exit_code(app, args)
        return _run_gui(app, args)

    except USVError as e:
        _step(f"USV application error: {e}")
        return 1
    except KeyboardInterrupt:
        _step("Interrupted by operator — shutting down safely...")
        return 130
    finally:
        app.shutdown()
        _step("Shutdown complete.")


if __name__ == "__main__":
    raise SystemExit(main())
