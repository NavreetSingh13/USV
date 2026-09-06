#!/usr/bin/env python3
"""KML-driven full-workflow USV test entry point (the same mission core as main.py).

Run the ENTIRE USV workflow in one command from a survey-boundary KML file,
with or without real hardware. This is the file to use for acceptance/bench
testing: it exercises config -> self-test -> lawnmower planning -> home ->
pre-arm checks -> arm -> waypoint navigation (PID -> differential thrust) ->
CSV/JSON logging, exactly the PHASE 1-6 flow printed by ``main.py``.

    python scripts/run_survey.py missions/input/survey.kml          # simulated
    python scripts/run_survey.py MyBoundary.kml --line-spacing 5
    python scripts/run_survey.py MyBoundary.kml --no-simulate      # REAL Pi hardware
    python scripts/run_survey.py MyBoundary.kml --hardware-test    # per-subsystem readbacks
    python scripts/run_survey.py MyBoundary.kml --help

The mission core is imported from ``main._run_mission_workflow`` so the two
entry points can never drift apart.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "src"))

import main as _main
from usv.application import Application, ApplicationPaths
from usv.exceptions import USVError


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="run_survey",
        description=(
            "KML-driven full-workflow USV test - plan the lawnmower path from the "
            "KML, acquire home, run pre-arm checks, arm, navigate to every waypoint "
            "via the PID controller, and write the CSV/JSON mission outputs."
        ),
    )
    parser.add_argument(
        "boundary",
        help="Survey-boundary KML file (positional; also accepts .kmz)",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        default=None,
        help="Run against simulated hardware (default)",
    )
    parser.add_argument(
        "--no-simulate",
        dest="simulate",
        action="store_false",
        default=None,
        help="Run against REAL hardware drivers on the Raspberry Pi",
    )
    parser.add_argument(
        "--hardware-test",
        action="store_true",
        default=False,
        help="Run the per-subsystem hardware self-test instead of a mission",
    )
    parser.add_argument(
        "--config", default="config/default.yaml", help="Base YAML config path"
    )
    parser.add_argument(
        "--line-spacing", type=float, default=None, help="Survey line spacing (m)"
    )
    parser.add_argument(
        "--max-steps", type=int, default=60000, help="Max control-loop iterations"
    )
    parser.add_argument("--dt", type=float, default=0.1, help="Loop timestep (s)")
    parser.add_argument("--out-dir", default="output", help="Output/report directory")
    parser.add_argument(
        "--mission-dir", default="missions", help="Missions working directory"
    )
    parser.add_argument("--logs-dir", default="logs", help="Log directory")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    boundary = str(Path(args.boundary))
    if not Path(boundary).is_file():
        _main._step(f"USV error: boundary KML not found: {boundary}")
        return 1

    simulate = args.simulate is not False
    paths = ApplicationPaths(
        config_path=Path(args.config),
        missions_dir=Path(args.mission_dir),
        output_dir=Path(args.out_dir),
        logs_dir=Path(args.logs_dir),
    )
    app = Application(paths, simulate=simulate, ui_mode=None)

    try:
        _main._step(f"USV Survey Test - simulate={app.simulate}")
        _main._step("[PHASE 1/6] Starting up - loading config and hardware...")
        app.initialize()
        _main._step("[PHASE 1/6] Startup self-test PASSED - application initialized.")
        d = app.diagnostics()
        _main._step(
            f"[PHASE 1/6] Pre-launch checks: GNSS={d.gnss_healthy} "
            f"battery={d.battery_voltage:.1f}V thrusters={d.propulsion_healthy} "
            f"echo={d.echo_healthy} camera={d.camera_healthy} "
            f"faults={d.active_faults or 'none'}"
        )
        if app._camera_mgr is not None and not app._camera_mgr.is_healthy():
            _main._step(
                "[PHASE 1/6] WARNING: camera not healthy - the mission will "
                "continue but no video will be recorded."
            )

        if args.hardware_test:
            from usv.cli import _run_hardware_test

            return _run_hardware_test(app)

        _main._step(f"[PHASE 2/6] Survey boundary selected: {boundary}")
        return _main._run_mission_workflow(app, args, boundary)
    except USVError as e:
        _main._step(f"USV application error: {e}")
        return 1
    except KeyboardInterrupt:
        _main._step("Interrupted by operator - shutting down safely...")
        return 130
    finally:
        app.shutdown()
        _main._step("Shutdown complete.")


if __name__ == "__main__":
    raise SystemExit(main())
