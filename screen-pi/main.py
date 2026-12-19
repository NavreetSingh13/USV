#!/usr/bin/env python3
"""Screen Pi Entry Point - Remote Station Kiosk.

This is the main entry point for the USV screen/remote Pi.
It runs the operator kiosk with touchscreen and/or physical buttons,
displays boat telemetry, camera feed, and mission status.

Usage:
    python main.py [options]
    python main.py --headless [--duration=60]

For systemd service:
    ExecStart=/home/pi/usv/screen_pi/scripts/start_screen.sh

Modes:
    --headless          Run without display (prints to terminal)
    --use-gpio          Enable physical GPIO buttons
    --duration=N        Run for N seconds then exit (for testing)
    --log-level=L       Log level: DEBUG, INFO, WARNING, ERROR
    --dry-run           Check config and link budget, don't start
    --boat-ip=IP        Override the boat address (default: from config, `auto`)
    --screen-config=F   Kiosk config (default: config/screen.yaml)
    --ground-config=F   Boat/console config (default: the one screen.yaml names)

Workflow:
  1. Start → WI-FI SETUP from screen (step 0), join same Wi-Fi as Boat Pi
  2. Auto-discover Boat Pi (no IP needed) → verify LINK UP, video LIVE
  3. Select spacing, UPLOAD KML (auto-creates waypoints) or LOAD MISSION
  4. Review planned waypoints, GPS/home, WPs created/reached on map
  5. Press START (ARM gate confirms link is UP)
  6. Monitor mission: position, camera, GPS/home, waypoints, telemetry
  7. Controls: START/PAUSE/RESUME/HOLD/RETURN_HOME/ABORT + manual takeover
  8. Mission complete → review/download telemetry & mission report
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

from kiosk._paths import ensure_importable

ensure_importable()

from gs.config import GSConfig, load_gs_config
from gs.events import EventLog
from kiosk.config import ScreenConfig, load_screen_config
from kiosk.supervisor import Supervisor
from kiosk.ui import KioskView, iter_rows

LOG = logging.getLogger("kiosk")

HEADLESS_INTERVAL_S = 0.5


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kiosk",
        description="Screen Pi kiosk for supervising and arming the USV.",
    )
    parser.add_argument(
        "--screen-config",
        type=Path,
        default=Path("config/screen.yaml"),
        help="kiosk configuration (default: %(default)s)",
    )
    parser.add_argument(
        "--ground-config",
        type=Path,
        default=None,
        help="boat/console configuration; defaults to the one the screen config names",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="print the operator view to stdout instead of opening a window",
    )
    parser.add_argument(
        "--use-gpio",
        action="store_true",
        help="read the physical buttons. Off by default so the kiosk runs on a "
        "desk without a button panel wired up.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="run for this many seconds then exit; for smoke tests and range runs",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="console log level (default: %(default)s)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="build everything and report, but never start the threads",
    )
    parser.add_argument(
        "--boat-ip",
        type=str,
        default=None,
        help="override boat IP address from config",
    )
    return parser


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def resolve_ground_config(
    screen: ScreenConfig,
    screen_config_path: Path,
    explicit: Path | None = None,
) -> Path | None:
    """Find the boat configuration this kiosk is paired with.

    An explicit path wins, then the one the screen config names, then the
    places it can plausibly be in this repository or in a deployed bundle.
    """
    if explicit is not None:
        return explicit if explicit.is_file() else None

    candidates: list[Path] = []
    named = (screen.ground_config or "").strip()
    if named:
        named_path = Path(named)
        if named_path.is_absolute():
            return named_path if named_path.exists() else None
        candidates.append(screen_config_path.parent / named_path)
        candidates.append(Path.cwd() / named_path)
    here = Path(__file__).resolve().parent
    for relative in (
        Path("config/ground_station.yaml"),
        Path("../config/ground_station.yaml"),
    ):
        candidates.append(here / relative)
        candidates.append(Path.cwd() / relative)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_configs(args: argparse.Namespace) -> tuple[ScreenConfig, GSConfig, Path]:
    screen = load_screen_config(args.screen_config)
    path = resolve_ground_config(screen, Path(args.screen_config), args.ground_config)
    if path is None:
        raise SystemExit(
            "no boat configuration found. The kiosk cannot plan a link budget "
            "without knowing what the boat is sending. Pass --ground-config, or "
            "set 'ground_config' in the screen config."
        )
    ground = load_gs_config(path)

    if args.boat_ip:
        ground.boat_host = args.boat_ip
        LOG.info("Overriding boat IP to %s", args.boat_ip)

    return screen, ground, path


def build_supervisor(
    screen: ScreenConfig,
    ground: GSConfig,
    *,
    use_gpio: bool = False,
) -> Supervisor:
    events = EventLog(capacity=1000)
    sup = Supervisor(ground, screen, events=events, use_gpio=use_gpio)
    _install_video_decoder(sup)
    return sup


def _install_video_decoder(sup: Supervisor) -> None:
    """Give the video receiver a JPEG decoder when Pillow is available."""
    try:
        import io

        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow is optional on a Pi
        LOG.info("Pillow not installed; camera frames will not be displayed")
        return

    def _decode(jpeg: bytes) -> Any:
        image = Image.open(io.BytesIO(jpeg))
        image.load()
        return image

    sup.app.video.set_decoder(_decode)


def _report(sup: Supervisor, view: KioskView) -> None:
    text, severity = view.headline()
    advisory = view.advisory()
    print()
    print(f"  {text}   [{severity.upper()}]")
    if advisory:
        print(f"  -> {advisory}")
    for title, row in iter_rows(view.panels()):
        print(f"  {title:<7} {row}")
    stats = sup.stats()
    print(
        f"  events: commands sent {stats.commands_sent}  "
        f"restarts {sup.liveness.restarts}  display {sup.liveness.state.value}"
    )


def run_headless(sup: Supervisor, duration: float | None) -> int:
    view = KioskView(sup)
    sup.start()
    deadline = None if duration is None else time.monotonic() + duration
    try:
        while True:
            sup.tick()
            sup.drain_pending()
            _report(sup, view)
            if deadline is not None and time.monotonic() >= deadline:
                return 0
            time.sleep(HEADLESS_INTERVAL_S)
    except KeyboardInterrupt:
        print("\nstopped", file=sys.stderr)
        return 0
    finally:
        sup.stop()


def run_windowed(sup: Supervisor) -> int:
    try:
        from kiosk.ui import KioskWindow
    except ImportError as exc:
        raise SystemExit(
            f"the kiosk display needs tkinter, which is not available ({exc}). "
            "Install python3-tk, or run with --headless."
        ) from exc

    try:
        window = KioskWindow(sup)
    except Exception as exc:
        raise SystemExit(
            f"could not open a window ({exc}). On a headless Pi, use "
            "'sudo systemctl start usv-screen' with a virtual display, or run "
            "with --headless to check the link without a screen."
        ) from exc

    def _quit(_signum: int, _frame: Any) -> None:
        window.root.quit()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _quit)

    # The liveness watchdog runs on its own thread, so it cannot stop the
    # supervisor (that would join the calling thread). Re-exec the process
    # instead: the kernel closes the sockets and the new image starts clean.
    def _restart_process(reason: str) -> None:
        LOG.critical("UI stalled (%s); restarting the kiosk process", reason)
        logging.shutdown()
        os.execv(sys.executable, [sys.executable, *sys.argv])

    sup.set_restart_handler(_restart_process)

    sup.start()
    try:
        window.run()
    finally:
        window.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.log_level)

    screen, ground, ground_path = load_configs(args)
    LOG.info("boat config: %s", ground_path)
    LOG.info(
        "screen config: hold %.1fs, countdown %.0fs, two-step %s",
        screen.arm_hold_ms / 1000.0,
        screen.arm_countdown_s,
        screen.require_two_step_arm,
    )

    sup = build_supervisor(screen, ground, use_gpio=args.use_gpio)

    if args.dry_run:
        sup._log_plan()
        report = sup.budget_report
        print(f"budget: {report.verdict.value} ({report.used_kbps:.0f} of {report.capacity_kbps:.0f} kbps)")
        for reason in report.reasons:
            print(f"  - {reason}")
        print(f"would run {'with' if args.headless else 'with a window'}; not starting")
        return 0

    if args.headless:
        return run_headless(sup, args.duration)
    return run_windowed(sup)


if __name__ == "__main__":
    raise SystemExit(main())