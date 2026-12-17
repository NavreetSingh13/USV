"""Boat Pi Entry Point - Vehicle Computer.

This is the main entry point for the USV boat computer (vehicle Pi).
It runs the autonomous survey mission, handles all hardware interfaces,
and communicates with the remote station over Wi-Fi / WiFi HaLow.

Usage:
    python main.py                          # GUI: file dialog -> camera + telemetry
    python main.py --boundary missions/input/survey.kml
    python main.py --no-simulate            # REAL hardware on the Raspberry Pi
    python main.py --headless --simulate --boundary missions/input/sample_survey.kml
    python main.py --hardware-test          # per-subsystem PASS/FAIL table
    python main.py --no-simulate --remote   # GROUND-STATION mode (boat side)
    python main.py --help

For systemd service:
    ExecStart=/home/pi/usv/boat_pi/scripts/start_boat.sh

Workflow (6 Phases):
  PHASE 1/6  STARTUP + CAMERA: config, hardware self-test, camera is started
             BEFORE anything is armed so video is live for the whole mission.
  PHASE 2/6  BOUNDARY KML: the survey boundary is selected with a native
             "choose file" dialog on the boat's display (or --boundary).
  PHASE 3/6  HOME: the GNSS/DGPS receiver is turned on and the current live
             fix is averaged into a validated home position (available to any
             planning/geofencing/RTH-limit logic before waypoints are made).
  PHASE 4/6  PLAN: a lawnmower ("boustrophedon") waypoint grid is generated
             from the KML and exported to output/csv/<mission_id>/waypoints.csv.
  PHASE 5/6  CHECKS + ARM: pre-arm checks (GNSS health, battery voltage,
             thrusters, mission, home) run; on any failure the motors are
             NOT armed. On success the motors are armed.
  PHASE 6/6  MISSION + LOGGING: the boat runs the waypoint plan using the
             exact GNSS/DGPS fix; telemetry.csv is logged every second and
             summary.csv (mission ID, home, waypoints, battery, ...) plus a
             JSON report are written when the mission ends.

GROUND-STATION MODE (--remote)
  The normal workflow above is the *local* one. In --remote mode the boat
  instead comes up, streams telemetry and camera video to the remote station,
  and waits. The remote operator uploads a boundary KML, loads it, and
  presses START; the boat then owns the whole mission and stays on-board for
  navigation, thrust and every failsafe. PAUSE / RESUME / HOLD / RETURN_HOME /
  ABORT arrive over the link and are applied by the boat's own state machine.
  If the link drops, the boat executes the configured loss_action — it never
  keeps running the last motor command.

DGPS Support:
  DGPS is optional. If not connected, the workflow continues with standard GNSS.
  Use pass/fail/skip logic: DGPS check passes if available, skips if not configured.

WiFi HaLow Support:
  For remote areas without internet. Configured in config/wifi_halow.yaml.
  The link layer works identically over HaLow - only the physical layer changes.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Add src to path for direct execution
sys.path.insert(0, str(Path(__file__).parent / "src"))

from usv.application import Application, ApplicationPaths, ControlAction
from usv.cli import parse_args
from usv.exceptions import USVError
from usv.persistence.csv_export import TelemetryCsvLogger, write_waypoints_csv


# --------------------------------------------------------------------------- #
# console helpers
# --------------------------------------------------------------------------- #
def _now() -> str:
    # Operator-facing wall clock: render UTC in the host's local zone without
    # ever depending on the (possibly unset) process-local tz database.
    return datetime.now(tz=timezone.utc).astimezone().strftime("%H:%M:%S")


def _step(message: str) -> None:
    print(f"[{_now()}] {message}", flush=True)


def _pick_boundary_console(kml_dir: str) -> str:
    d = Path(kml_dir)
    if not d.is_dir():
        raise USVError(f"Boundary directory not found: {kml_dir}")
    candidates = sorted(d.glob("*.kml"))
    if not candidates:
        raise USVError(
            f"No .kml files in {kml_dir} — place a survey boundary KML there "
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
    _step("[PHASE 3/6] Acquiring home position from the live GNSS/DGPS fix...")
    home = app.acquire_home()
    _step(
        f"[PHASE 3/6] Home position: {home.latitude:.6f}, {home.longitude:.6f} "
        f"({home.num_samples} samples, stddev {home.std_dev_m:.2f}m) valid={home.valid}"
    )

    mission = app.load_mission_from_kml(boundary, line_spacing_m=args.line_spacing)
    _step(
        f"[PHASE 4/6] Lawnmower plan generated: {len(mission.waypoints)} waypoints, "
        f"{mission.line_spacing_m:.1f}m line spacing"
    )
    _step(f"[PHASE 4/6] Planned KML: missions/planned/{mission.id}.kml")
    waypoints_path = write_waypoints_csv(mission, Path(args.out_dir))
    _step(f"[PHASE 4/6] Waypoint table written: {waypoints_path}")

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

    app.build_executor()
    app.arm()
    _step("[PHASE 5/6] Motors ARMED — thrusters enabled, ready to run the survey.")

    csv_logger = TelemetryCsvLogger(mission.id, Path(args.out_dir))
    sampler = _TelemetrySampler(csv_logger, app.build_display_state)
    sampler.start()
    try:
        _step("[PHASE 6/6] Mission started — navigating waypoints using GNSS/DGPS fix.")
        app.run_mission(max_steps=args.max_steps, dt=args.dt)
        _step(f"[PHASE 6/6] Mission loop finished — final state: {app.state.value}")
    finally:
        sampler.stop()
        if app.thrusters is not None:
            try:
                app.thrusters.stop()
                if hasattr(app.thrusters, "disable"):
                    app.thrusters.disable()
            except Exception:  # noqa: BLE001 - stop must run even if disable fails
                pass
        if app.last_report is not None:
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
    _log = logging.getLogger("usv.telemetry_sampler")

    def __init__(
        self, logger: TelemetryCsvLogger, state_provider, rate_hz: float = 1.0
    ):
        self._logger = logger
        self._provider = state_provider
        self._interval = 1.0 / rate_hz
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._error_count = 0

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
                self._error_count = 0
            except Exception as exc:  # noqa: BLE001 - sampler must survive any fault
                self._error_count += 1
                if self._error_count <= 5 or self._error_count % 30 == 0:
                    self._log.warning(
                        "Telemetry sampling error (count=%d): %s",
                        self._error_count,
                        exc,
                    )


# --------------------------------------------------------------------------- #
# GUI mode
# --------------------------------------------------------------------------- #
def _choose_kml_gui(args) -> str | None:
    if args.boundary:
        return args.boundary
    _step("[PHASE 2/6] Opening file dialog — choose the survey boundary KML file...")
    from usv.ui.gui import pick_kml_file

    chosen = pick_kml_file(initialdir=args.kml_dir)
    return chosen if chosen else None


def _run_gui(app: Application, args) -> int:
    from usv.ui.gui import MissionGUI

    gui = MissionGUI(
        state_provider=app.build_display_state,
        frame_provider=app.camera.get_frame if app.camera else None,
    )
    result: dict[str, Any] = {"code": 0, "error": None}

    def worker(boundary: str) -> None:
        try:
            result["code"] = _run_mission_workflow(app, args, boundary)
        except USVError as e:
            result["error"] = str(e)
            result["code"] = 1
        except Exception:  # noqa: BLE001 - surface as a generic GUI error
            traceback.print_exc()
            result["error"] = "unexpected error (see traceback above)"
            result["code"] = 2
        finally:
            gui.mark_done()

    def on_ready() -> None:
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
    gui.run()
    if result["error"]:
        print(f"Mission failed: {result['error']}", file=sys.stderr)
    return result["code"]


# --------------------------------------------------------------------------- #
# Ground-station (remote) mode
# --------------------------------------------------------------------------- #
_LOCAL_KEYS = {
    "p": ("PAUSE", "pause the running mission"),
    "r": ("RESUME", "resume a paused mission"),
    "h": ("HOLD", "stop in place (safe hold)"),
    "t": ("RETURN_HOME", "return to the acquired home position"),
    "a": ("ABORT", "abort the mission permanently"),
    "s": (None, "print the link + vehicle status"),
}


def _local_key_pump(app: Application, stop: threading.Event) -> None:
    try:
        import select
    except Exception:  # noqa: BLE001 - no select => no keyboard, not fatal
        return

    def _loop() -> None:
        while not stop.is_set():
            try:
                if not sys.stdin.isatty():
                    return
                ready, _, _ = select.select([sys.stdin], [], [], 0.5)
                if not ready:
                    continue
                ch = sys.stdin.read(1).strip().lower()
            except Exception:  # noqa: BLE001 - stdin closed/redirected, stop pump
                return
            if not ch:
                continue
            entry = _LOCAL_KEYS.get(ch)
            if entry is None:
                continue
            verb, _help_text = entry
            if verb is None:
                _print_link_status(app)
                continue
            action = ControlAction(verb)
            result = app.request_control(action, f"local console ({verb})")
            level = "ok" if result.ok else "REJECTED"
            _step(f"[REMOTE] local {verb}: {level} — {result.detail}")

    threading.Thread(target=_loop, name="usv-local-keys", daemon=True).start()


def _print_link_status(app: Application) -> None:
    d = app.link_diagnostics()
    if not d.get("enabled"):
        _step("[REMOTE] ground station link is DISABLED (config link.enabled=false)")
        return
    last = d.get("last_assessment") or {}
    _step(
        f"[REMOTE] link={d.get('link_state')} age={d.get('link_age_s')}s "
        f"ground={d.get('ground_addr') or 'unknown'} rtt={d.get('rtt_ms')}ms "
        f"tx_tlm={d.get('tx_telemetry')} rx_cmd={d.get('rx_commands')} "
        f"rejected={d.get('cmd_rejected')} video_tx={d.get('video_frames_tx')} "
        f"files={d.get('files_rx')}"
    )
    if last:
        _step(f"[REMOTE] last assessment: {last.get('action')} — {last.get('reason')}")


def _run_remote(app: Application, args) -> int:
    link = app.link
    if link is None:
        _step(
            "[REMOTE] link.enabled is false — the boat will not accept remote "
            "commands. Set link.enabled: true in config/link.yaml."
        )
        return 1

    _step("[REMOTE] ===================== GROUND-STATION MODE =====================")
    _step(
        f"[REMOTE] supervising station: {app.config.link.ground_host}  "
        f"(this boat is listening on command port {app.config.link.command_port})"
    )
    _step(
        f"[REMOTE] loss action: {app.config.link.loss_action}   "
        f"link lost after {app.config.link.link_loss_timeout_s:.0f}s   "
        f"arm gate: "
        f"{'ON (will not arm without the station)' if app.config.link.require_link_before_arm else 'OFF'}"
    )
    _step(
        f"[REMOTE] video stream: {'ON' if app.config.video.enabled else 'OFF'} "
        f"({app.config.video.fps} fps)"
    )
    _step("[REMOTE] Waiting for the ground station. Nothing is armed.")
    _step(
        "[REMOTE] Local console fallback: p=pause r=resume h=hold "
        "t=return-home a=abort s=status"
    )

    stop = threading.Event()
    _local_key_pump(app, stop)
    period = max(0.0, float(args.link_status))
    try:
        while True:
            time.sleep(1.0)
            if period:
                _print_link_status(app)
    except KeyboardInterrupt:
        _step("[REMOTE] Operator interrupt — shutting down.")
        return 130
    finally:
        stop.set()
    return 0


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    simulate: bool = bool(args.simulate)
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
        tolerant_hardware=args.tolerant_hardware,
    )

    try:
        _step(f"USV Survey Boat — simulate={app.simulate} headless={args.headless}")

        _step("[PHASE 1/6] Starting up — loading config and hardware...")
        app.initialize()
        _step("[PHASE 1/6] Startup self-test PASSED — application initialized.")
        d = app.diagnostics()
        _step(
            f"[PHASE 1/6] Pre-launch checks: GNSS={d.gnss_healthy} "
            f"battery={d.battery_voltage:.1f}V thrusters={d.propulsion_healthy} "
            f"camera={d.camera_healthy} "
            f"faults={d.active_faults or 'none'}"
        )
        # GPS startup confirmation - required for autonomous navigation.
        try:
            cfg = app.config
            gnss_cfg = cfg.gnss if cfg is not None else None
            if gnss_cfg is not None:
                _step(
                    f"[PHASE 1/6] GPS port={gnss_cfg.port} baud={gnss_cfg.baud} "
                    f"(expected wiring: GPS TX->Pi RX pin10, GPS RX->Pi TX pin8)"
                )
            if app.gnss is not None:
                rec = app.gnss.read()
                if rec is not None:
                    _step(
                        f"[PHASE 1/6] GPS FIX: lat={rec.lat:.6f} lon={rec.lon:.6f} "
                        f"sats={rec.num_sats} hdop={rec.hdop:.2f} fix={rec.fix_quality}"
                    )
                else:
                    streaming = bool(getattr(app.gnss, "has_stream", lambda: False)())
                    _step(
                        f"[PHASE 1/6] GPS connected/streaming={streaming} but no qualified fix yet; "
                        "acquire_home() will wait for an accurate fix before arming."
                    )
        except Exception as exc:  # noqa: BLE001 - startup status only
            _step(f"[PHASE 1/6] GPS status check warning: {exc}")
        if app.camera is not None and not app.camera.is_healthy():
            _step(
                "[PHASE 1/6] WARNING: camera not healthy — the mission will "
                "continue but no video will be recorded."
            )
        _step("[PHASE 1/6] Camera started BEFORE arming (preview/recording live).")

        if args.hardware_test:
            from usv.cli import _run_hardware_test
            return _run_hardware_test(app)

        if args.remote:
            return _run_remote(app, args)

        if args.headless:
            _step("[PHASE 2/6] Headless mode — boundary via --boundary or console menu.")
            return _run_exit_code(app, args)
        return _run_gui(app, args)

    except USVError as e:
        _step(f"USV application error: {e}")
        return 1
    except KeyboardInterrupt:
        _step("Interrupted by operator — shutting down safely...")
        return 130
    except Exception:  # noqa: BLE001 - last-resort handler for the process
        _step("Unexpected error — emergency stop engaged.")
        traceback.print_exc()
        return 2
    finally:
        if app.thrusters is not None:
            try:
                app.thrusters.stop()
                if hasattr(app.thrusters, "disable"):
                    app.thrusters.disable()
            except Exception:  # noqa: BLE001 - never mask the shutdown sequence
                pass
        app.shutdown()
        _step("Shutdown complete.")


if __name__ == "__main__":
    raise SystemExit(main())