#!/usr/bin/env python3
"""Minimal example: run a full simulated survey mission using the
Application layer directly (no CLI parsing), useful as a starting point
for scripting or notebook-style exploration.

Usage:
    python examples/run_simulation.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from usv.application import Application, ApplicationPaths

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    paths = ApplicationPaths(
        config_path=ROOT / "config" / "default.yaml",
        missions_dir=ROOT / "missions",
        output_dir=ROOT / "output",
        logs_dir=ROOT / "logs",
    )
    app = Application(paths, simulate=True)
    app.initialize()
    print(f"State after init: {app.state.value}")

    mission = app.load_mission_from_kml(
        ROOT / "missions" / "input" / "sample_survey.kml"
    )
    print(f"Mission '{mission.name}' loaded with {len(mission.waypoints)} waypoints")

    report_path = app.run_mission(max_steps=60000, dt=0.1)
    print(f"Final state: {app.state.value}")
    print(f"Report written to: {report_path}")

    app.shutdown()


if __name__ == "__main__":
    main()
