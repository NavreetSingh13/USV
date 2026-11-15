"""Shared fixtures for the screen-Pi test suite.

Two jobs, both of them about making the code testable without a Pi:

1. Put ``screen_pi/`` and the boat's ``src/`` on ``sys.path``, because the
   kiosk imports ``gs`` and the manual end-to-end test imports the real
   ``usv.application`` / ``usv.link.ground_link``. Done once here so no test
   file has to think about it.
2. Hand out free loopback ports. Copied rather than imported from the console
   suite on purpose: both suites are runnable independently of each other, and
   a test that only works when the other suite happens to be importable is a
   test that breaks in CI.

Everything else here is a fake clock or a loopback config. No test in this
suite touches real GPIO, a real socket on a real interface, or a display.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest

SCREEN_PI = Path(__file__).resolve().parent.parent
REPO = SCREEN_PI.parent
BOAT_SRC = REPO / "boat_pi" / "src"
# This directory, so the shared test doubles in fakes.py are importable as a
# plain module. pytest's own rootdir insertion only covers conftest.py, and a
# test module importing another test module to borrow its doubles is a sign
# the doubles were in the wrong file.
TESTS = Path(__file__).resolve().parent

for _p in (SCREEN_PI, BOAT_SRC, TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def free_port(kind: str = "udp", avoid: set[int] | None = None) -> int:
    """Ask the OS for a free port, then release it.

    ``kind`` must match the protocol the caller will bind; TCP and UDP port
    spaces are independent, so a port proven free for UDP may be taken on
    TCP. ``avoid`` skips ports already handed out, because Windows recycles
    ephemeral ports aggressively enough that asking four times in a row can
    return the same number twice — and two streams sharing a port shadow each
    other in ways that point at the wrong subsystem entirely.
    """
    if kind == "tcp":
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    else:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    if avoid and port in avoid:
        for _ in range(50):
            port = free_port(kind, avoid)
            if port not in avoid:
                return port
        raise RuntimeError(f"could not find a free {kind} port outside {sorted(avoid)}")
    return port


@pytest.fixture
def screen_config(tmp_path):
    """A ScreenConfig with its filesystem paths pointed at a temp dir.

    ``storage_path`` stays at ``"/"`` because ``validate()`` insists on an
    absolute path — that is the behaviour under test elsewhere — and on
    loopback every test is on the same volume anyway.
    """
    from kiosk.config import ScreenConfig

    cfg = ScreenConfig(
        video_dir=str(tmp_path / "video"),
        event_log_dir=str(tmp_path / "logs"),
    )
    return cfg


@pytest.fixture
def gs_config(tmp_path):
    """A GSConfig that only ever talks to 127.0.0.1 on ephemeral ports."""
    from gs.config import GSConfig

    drawn: set[int] = set()
    cfg = GSConfig(
        boat_host="127.0.0.1",
        bind_ip="127.0.0.1",
        telemetry_port=free_port(avoid=drawn),
        command_port=free_port(avoid=drawn),
        file_port=free_port("tcp", avoid=drawn),
        video_port=free_port(avoid=drawn),
        ping_interval_s=0.05,
        stale_telemetry_s=0.3,
        link_loss_timeout_s=0.8,
        ack_timeout_s=0.05,
        ack_retries=3,
        critical_ack_timeout_s=0.03,
        critical_ack_retries=4,
        video_stale_s=0.5,
        ui_refresh_ms=50,
        record_rate_hz=100.0,
        missions_dir=str(tmp_path / "missions"),
        output_dir=str(tmp_path / "output"),
        log_dir=str(tmp_path / "logs"),
    )
    drawn.update({cfg.telemetry_port, cfg.command_port, cfg.file_port, cfg.video_port})
    assert len(drawn) == 4, f"fixture handed out a duplicate port: {sorted(drawn)}"
    cfg.validate()
    return cfg


@pytest.fixture
def events():
    from gs.events import EventLog

    return EventLog(capacity=200)


@pytest.fixture
def clock():
    """A hand-cranked monotonic clock from the input layer."""
    from kiosk.inputmap import Clock

    return Clock()


@pytest.fixture
def rig(gs_config, screen_config, events, clock):
    """A supervisor wired to a fake link, with a hand-cranked clock.

    Shared rather than declared per test module because the supervisor's
    policy tests and the display's tests both need one, and they need it to be
    the *same* one — a view that renders a link the supervisor would have
    refused to arm over is a bug worth catching.
    """
    from fakes import build_rig

    return build_rig(gs_config, screen_config, events, clock)


@pytest.fixture
def instant_rig(gs_config, screen_config, events, clock):
    """``arm_countdown_s: 0`` — fires the instant the hold completes."""
    from fakes import build_rig, screen_cfg_like

    return build_rig(gs_config, screen_cfg_like(screen_config, arm_countdown_s=0.0), events, clock)


@pytest.fixture
def fitting_rig(gs_config, screen_config, events, clock):
    """A rig whose boat config actually fits the link.

    The stock ``gs_config`` asks for 15 fps at 640 wide and quality 60, which
    is roughly 4x what a 1500 kbps HaLow link can carry — real, and the reason
    the budget work exists, but it means "a healthy kiosk stays quiet" cannot
    be tested against it. This is the configuration the operator would arrive
    at after turning the camera down.
    """
    from fakes import build_rig
    from gs.config import GSConfig

    cfg = GSConfig(
        boat_host=gs_config.boat_host,
        telemetry_port=gs_config.telemetry_port,
        command_port=gs_config.command_port,
        file_port=gs_config.file_port,
        video_port=gs_config.video_port,
        video_max_fps=10.0,
        video_requested_width=320,
        video_requested_quality=50,
        stale_telemetry_s=gs_config.stale_telemetry_s,
        link_loss_timeout_s=gs_config.link_loss_timeout_s,
        ui_refresh_ms=gs_config.ui_refresh_ms,
        missions_dir=gs_config.missions_dir,
        output_dir=gs_config.output_dir,
        log_dir=gs_config.log_dir,
    )
    return build_rig(cfg, screen_config, events, clock)


def _write_text(path: Path, text: str) -> str:
    """Write a file and return its path as a string. Keeps fixtures readable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.fixture
def write_text():
    """Write a temp file and hand back its path.

    A fixture rather than an import from ``tests.conftest``: a test module
    importing its own conftest works only as long as no *other* ``tests``
    package is earlier on ``sys.path``, and this repository has more than one.
    """
    return _write_text
