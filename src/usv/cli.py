"""Shared CLI entry logic used by both `main.py` and the `usv-run` console script."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from usv.application import Application, ApplicationPaths
from usv.exceptions import USVError


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="usv",
        description="Autonomous Bathymetry USV — autonomous survey mission runner",
    )
    parser.add_argument(
        "--boundary",
        default=None,
        help="Path to a KML survey-boundary file (interactive picker if omitted)",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        default=None,
        help="Run against simulated hardware (default)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=False,
        help="Disable interactive UI (text status only)",
    )
    parser.add_argument(
        "--config",
        default="config/default.yaml",
        help="Path to the base YAML config file",
    )
    parser.add_argument(
        "--line-spacing",
        type=float,
        default=None,
        help="Override survey line spacing (m)",
    )
    parser.add_argument(
        "--max-steps", type=int, default=60000, help="Max control-loop iterations"
    )
    parser.add_argument(
        "--dt", type=float, default=0.1, help="Control loop timestep (s)"
    )
    parser.add_argument(
        "--auto-start",
        action="store_true",
        default=False,
        help="Skip interactive confirmations (for tests/automation)",
    )
    parser.add_argument(
        "--kml-dir",
        default="missions/input",
        help="Directory containing KML boundaries",
    )
    parser.add_argument("--out-dir", default="output", help="Directory for reports")
    return parser.parse_args(argv)


def _pick_boundary(kml_dir: str) -> str:
    """Interactive selector for the survey boundary KML file."""
    d = Path(kml_dir)
    if not d.is_dir():
        raise USVError(f"Boundary directory not found: {kml_dir}")
    candidates = sorted(d.glob("*.kml"))
    candidates += sorted(d.glob("*.kmz"))
    if not candidates:
        raise USVError(
            f"No .kml/.kmz files found in {kml_dir} — place a survey boundary KML there "
            "or pass --boundary path/to/file.kml"
        )
    print("Select a survey boundary KML file:")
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


def _confirm(prompt: str) -> bool:
    try:
        return input(f"{prompt} ").strip().lower() in ("y", "yes")
    except EOFError:
        # Non-interactive stdin: default to continue (callers should use
        # --auto-start when they want no prompts).
        return True


def run_main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    simulate = args.simulate is not False

    boundary = args.boundary
    if boundary is None:
        boundary = _pick_boundary(args.kml_dir)

    paths = ApplicationPaths(
        config_path=Path(args.config),
        missions_dir=Path("missions"),
        output_dir=Path(args.out_dir),
        logs_dir=Path("logs"),
    )
    app = Application(paths, simulate=simulate)

    try:
        app.initialize()
        if args.headless:
            assert app.config is not None
            app.config.ui.enabled = False

        print(f"Mission file: {boundary}")
        mission = app.load_mission_from_kml(boundary, line_spacing_m=args.line_spacing)
        print(
            f"Mission loaded: {mission.name} — {len(mission.waypoints)} waypoints, "
            f"{mission.line_spacing_m:.1f}m spacing"
        )
        print(f"Planned KML: missions/planned/{mission.id}.kml")

        if not args.auto_start and not _confirm("Confirm mission plan (y/N):"):
            app.shutdown()
            print("Mission cancelled by operator.")
            return 0

        print("Acquiring home position (requires valid GNSS fix)...")
        home = app.acquire_home()
        print(
            f"Home: {home.latitude:.6f}, {home.longitude:.6f} "
            f"({home.num_samples} samples, stddev {home.std_dev_m:.2f}m)"
        )

        failures = app.pre_arm_checks()
        if failures:
            print(f"Pre-arm checks FAILED: {failures}")
            app.shutdown()
            return 1

        if not args.auto_start and not _confirm(
            "Arm thrusters and start mission (y/N):"
        ):
            app.shutdown()
            print("Mission cancelled by operator.")
            return 0

        report_path = app.run_mission(max_steps=args.max_steps, dt=args.dt)
        print(f"Mission complete. Final state: {app.state.value}")
        print(f"Report written to: {report_path}")
        return 0
    except USVError as e:
        print(f"USV application error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted by operator — shutting down safely...", file=sys.stderr)
        return 130
    finally:
        app.shutdown()


if __name__ == "__main__":
    raise SystemExit(run_main())
