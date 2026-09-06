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
        "--no-simulate",
        dest="simulate",
        action="store_false",
        default=None,
        help="Run against REAL hardware drivers (Raspberry Pi target)",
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
    parser.add_argument(
        "--hardware-test",
        action="store_true",
        default=False,
        help="Run a hardware self-test (HAL sensor readback) instead of a mission",
    )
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


def _run_hardware_test(app: Application) -> int:
    """Exercise every HAL interface and print a per-subsystem PASS/FAIL table.

    Against the simulated HAL (default) this verifies the full software
    instrument chain. With ``--no-simulate`` on a Raspberry Pi it exercises
    the real serial/I2C/GPIO/PWM drivers — health checks and readbacks only,
    never a commanded thrust. Exit non-zero on any unhealthy subsystem or
    missing readback.
    """
    print("=== USV hardware self-test ===")
    print(f"Simulate mode: {app.simulate}")
    failures: list[str] = []

    def _check(name: str, ok: bool, detail: str = "") -> None:
        status = "PASS" if ok else "FAIL"
        print(f"  [{status}] {name} {detail}")
        if not ok:
            failures.append(name)

    # GNSS
    gnss = app.gnss
    fix = gnss.read() if gnss is not None else None
    if fix is not None:
        fix_detail = (
            f"lat={fix.lat:.6f} lon={fix.lon:.6f} fix_q={fix.fix_quality} "
            f"sats={fix.num_sats} hdop={fix.hdop:.1f}"
        )
    else:
        fix_detail = "no fix readback"
    _check(
        "GNSS",
        gnss is not None and gnss.is_healthy() and fix is not None,
        fix_detail,
    )

    # Battery
    if app.battery is not None:
        v = app.battery.read_voltage()
        a = app.battery.read_current()
        pct = app.battery.read_percent()
        _check(
            "Battery",
            app.battery.is_healthy() and v > 0.0,
            f"{v:.2f}V {a:.2f}A {(pct if pct is not None else 0.0):.0f}%"
            + (" (sim)" if app.simulate else ""),
        )
    else:
        _check("Battery", False, "not initialized")

    # Echo sounder
    echo = app.echo
    echo_ok = echo is not None and echo.is_healthy() and echo.read() is not None
    _check("Echo sounder", echo_ok)

    # Compass
    if app.compass is not None:
        heading = app.compass.read_heading_deg()
        _check(
            "Compass",
            app.compass.is_healthy() and heading is not None,
            "x N/A" if heading is None else f"{heading:.1f} deg",
        )
    else:
        _check("Compass", False, "not fitted (GNSS-course fallback)")

    # Thrusters
    if app.thrusters is not None:
        ok = app.thrusters.is_healthy()
        _check("Thrusters", ok, "health-check only")
    else:
        _check("Thrusters", False, "not initialized")

    # E-stop
    if app.estop is not None:
        triggered = app.estop.is_triggered()
        _check("E-stop", True, f"triggered={triggered}")
    else:
        _check("E-stop", False, "not initialized")

    # Camera
    if app._camera_mgr is not None:
        _check("Camera", app._camera_mgr.is_healthy(), "")
    else:
        _check("Camera", False, "not initialized")

    print()
    if failures:
        print(f"Hardware self-test FAILED: {', '.join(failures)}")
        return 1
    if app.simulate:
        print(
            "Hardware self-test PASSED (simulated HAL) — not a substitute for "
            "physical bench/HIL validation."
        )
    else:
        print(
            "Hardware self-test PASSED (real drivers, readback only) — this is "
            "NOT a thrust test; see docs/HARDWARE_SETUP.md §4 before powering "
            "thrusters."
        )
    return 0


def run_main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    simulate = args.simulate is not False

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

        if args.hardware_test:
            return _run_hardware_test(app)

        boundary = args.boundary
        if boundary is None:
            boundary = _pick_boundary(args.kml_dir)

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
