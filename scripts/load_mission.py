#!/usr/bin/env python3
"""Utility script: import a KML survey boundary, validate/repair it, plan
a lawnmower survey path, and export the planned mission KML — without
running a mission. Useful for previewing a mission before execution
(design spec Phase 2: "Mission Preparation").

Usage:
    python scripts/load_mission.py missions/input/sample_survey.kml
    python scripts/load_mission.py missions/input/sample_survey.kml --line-spacing 10
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from usv.gis import parse_kml_polygon, validate_and_repair_polygon, write_mission_kml
from usv.mission.planner import plan_lawnmower_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Preview a planned survey mission from a boundary KML"
    )
    parser.add_argument("boundary_kml", help="Path to the survey boundary KML file")
    parser.add_argument(
        "--line-spacing", type=float, default=5.0, help="Survey line spacing in meters"
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Output path for the planned mission KML (default: missions/planned/<id>.kml)",
    )
    args = parser.parse_args()

    root_points = parse_kml_polygon(args.boundary_kml)
    repaired = validate_and_repair_polygon(root_points)
    mission = plan_lawnmower_path(repaired, line_spacing_m=args.line_spacing)

    out_path = (
        Path(args.out) if args.out else Path("missions/planned") / f"{mission.id}.kml"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_mission_kml(mission, out_path)

    print(f"Mission '{mission.name}' ({mission.id})")
    print(f"  Waypoints: {len(mission.waypoints)}")
    print(f"  Line spacing: {args.line_spacing} m")
    print(f"  Planned mission KML written to: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
