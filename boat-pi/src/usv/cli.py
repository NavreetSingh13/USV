"""Command-line parsing and hardware self-test for the boat entry point.

The runtime workflow lives in ``main.py``; this module deliberately contains
only the shared argument definitions and the readback-only self-test so the
mission workflow cannot be launched from a second, divergent code path.
"""

from __future__ import annotations

import argparse

from usv.application import Application


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="usv",
        description="Autonomous Survey USV — autonomous survey mission runner",
    )
    parser.add_argument(
        "--boundary",
        default=None,
        help="Path to a KML survey-boundary file (interactive picker if omitted)",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        default=True,
        help="Run against simulated hardware (default)",
    )
    parser.add_argument(
        "--no-simulate",
        dest="simulate",
        action="store_false",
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
    parser.add_argument(
        "--remote",
        action="store_true",
        default=False,
        help=(
            "Ground-station mode: bring the vehicle up, stream telemetry and "
            "video, and wait for mission commands over the radio link instead "
            "of running the local console workflow. Requires link.enabled=true."
        ),
    )
    parser.add_argument(
        "--link-status",
        type=float,
        default=5.0,
        help="Seconds between link status lines in --remote mode (0 = quiet)",
    )
    parser.add_argument(
        "--tolerant-hardware",
        action="store_true",
        default=False,
        help="Tolerate missing non-critical sensors during self-test (bench bring-up)",
    )
    return parser.parse_args(argv)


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

    # Camera (optional)
    if app.camera is not None:
        camera_ok = app.camera.is_healthy()
        print(f"  [{'PASS' if camera_ok else 'SKIP'}] Camera (optional)")
    else:
        print("  [SKIP] Camera (optional, not configured)")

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

