#!/usr/bin/env python3
"""Application entry point.

    python main.py --boundary missions/input/survey.kml

This is the "start here" file the review asked for: it wires config,
logging, simulated hardware, mission planning, execution, and reporting
together via `usv.application.Application`, and is the only file that
knows about the whole stack end to end.

For real hardware, this is where you'd flip `simulate=False` once
`hal/rpi.py` drivers exist (see Application._init_hardware).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from usv.application import Application, ApplicationPaths  # noqa: E402
from usv.exceptions import USVError  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Autonomous Bathymetry USV — mission runner")
    parser.add_argument(
        "--boundary", required=True, help="Path to a KML survey-boundary file"
    )
    parser.add_argument(
        "--config", default="config/default.yaml", help="Path to YAML config"
    )
    parser.add_argument("--line-spacing", type=float, default=None, help="Override survey line spacing (m)")
    parser.add_argument("--max-steps", type=int, default=60000, help="Max control-loop iterations")
    parser.add_argument("--dt", type=float, default=0.1, help="Control loop timestep (s)")
    parser.add_argument(
        "--simulate", action="store_true", default=True, help="Run against simulated hardware (default)"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    paths = ApplicationPaths(
        config_path=Path(args.config),
        missions_dir=Path("missions"),
        output_dir=Path("output"),
        logs_dir=Path("logs"),
    )
    app = Application(paths, simulate=args.simulate)

    try:
        app.initialize()
        app.load_mission_from_kml(args.boundary, line_spacing_m=args.line_spacing)
        report_path = app.run_mission(max_steps=args.max_steps, dt=args.dt)
        print(f"Mission complete. Final state: {app.state.value}")
        print(f"Report written to: {report_path}")
        return 0
    except USVError as e:
        print(f"USV application error: {e}", file=sys.stderr)
        return 1
    finally:
        app.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
