"""End-to-end manual control: kiosk command path to thruster output.

Every other manual test stops at a seam. The boat tests drive
``ManualController`` directly; the console tests use a ``FakeLink``. Neither
proves that the two halves agree on the wire, and that is exactly where a
manual-takeover feature fails: the operator presses TAKE MANUAL, the kiosk
believes it worked, and the boat never receives a valid setpoint.

This module removes the fakes that matter. It runs:

    GroundStationApp.manual()/manual_control()
        -> real GroundLink (UDP, 127.0.0.1)
        -> real GroundStationLink (UDP receive, ACK, discovery)
        -> real Application.handle_ground_command()
        -> real ManualController (ramp + timeout)
        -> real differential_mix
        -> the simulated thruster interface (last_left/last_right)

Only three things are simulated, and each for a stated reason:

* **Hardware** — ``Application(simulate=True)`` uses ``SimThrusters``. The
  pulse-width conversion below it is covered separately by
  ``boat_pi/tests/unit/test_real_drivers.py::test_servo_pwm_pulse_mapping``;
  this test's contract is the *percent* command the mixer produces.
* **The config file** — ``usv.application.load_config`` is monkeypatched so
  the test can inject loopback ports and short timeouts without writing a
  throwaway YAML tree.
* **Peer discovery** — the console is pinned to ``127.0.0.1``. A broadcast
  discovery packet does not reliably reach loopback, so the discovery
  behaviour itself is covered by ``test_link_discovery.py``; here the point is
  the command path after the address is known. The *boat* side still runs
  ``ground_host: auto`` and learns the console from its ping.

No test here touches GPIO, a display, or a real network interface.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Callable

import pytest

# Import the boat application as a module: ``initialize()`` resolves
# ``load_config`` through module globals, so patching the module attribute is
# what injects the test configuration.
import usv.application as boat_application
from gs.app import GroundStationApp
from gs.config import GSConfig
from gs.events import EventLog
from gslink import protocol as proto
from usv.application import Application, ApplicationPaths
from usv.config.schema import (
    AppConfig,
    CameraConfig,
    DatabaseConfig,
    LinkConfig,
    LoggingConfig,
    TelemetryConfig,
    UISConfig,
    VideoStreamConfig,
)

#: Everything waits for a real thread to observe a real datagram. Five
#: seconds is generous on purpose: a loaded CI box can pause a thread for
#: hundreds of milliseconds, and a flaky safety test is worse than a slow one.
WAIT_S = 5.0

#: Telemetry is sent at 20 Hz by the boat in this fixture, so a snapshot
#: older than this means something is genuinely wrong, not merely in flight.
POLL_S = 0.02


def _free_port(kind: str = "udp", avoid: set[int] | None = None) -> int:
    """Ask the OS for a free loopback port, then release it."""
    sock_type = socket.SOCK_STREAM if kind == "tcp" else socket.SOCK_DGRAM
    with socket.socket(socket.AF_INET, sock_type) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    if avoid and port in avoid:
        return _free_port(kind, avoid)
    return port


def _wait_until(
    predicate: Callable[[], bool],
    timeout: float = WAIT_S,
    interval: float = POLL_S,
    message: str = "",
) -> None:
    """Poll until ``predicate`` is true, or fail with a useful message."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(message or "condition was not reached before the timeout")


class _BoatRig:
    """A running boat application plus the config the test injected."""

    def __init__(self, app: Application, config: AppConfig) -> None:
        self.app = app
        self.config = config

    @property
    def thrusters(self):
        assert self.app.thrusters is not None
        return self.app.thrusters

    @property
    def manual_active(self) -> bool:
        manual = self.app.manual
        return bool(manual is not None and manual.active)

    def output(self) -> tuple[float, float]:
        """The last left/right percent the mixer sent to the thrusters."""
        return (self.thrusters.last_left, self.thrusters.last_right)


class _ConsoleRig:
    """A running ground station whose link is the real UDP implementation."""

    def __init__(self, app: GroundStationApp) -> None:
        self.app = app

    @property
    def link(self):
        return self.app.link

    @property
    def snapshot(self):
        return self.app.snapshot

    def stream(
        self,
        throttle_pct: float,
        steering_pct: float,
        duration_s: float = 0.4,
    ) -> None:
        """Emulate the kiosk's 10 Hz setpoint heartbeat.

        ``MANUAL_CONTROL`` is never retransmitted, so the operator's intent is
        a *stream*, not a command. A single setpoint would be indistinguishable
        from a lost one.
        """
        period = 1.0 / float(self.app.cfg.manual_send_hz)
        deadline = time.monotonic() + duration_s
        while time.monotonic() < deadline:
            self.app.manual_control(throttle_pct, steering_pct)
            time.sleep(period)


@pytest.fixture
def boat_and_console(tmp_path, monkeypatch):
    """Boot both halves on loopback and yield once they can hear each other."""
    drawn: set[int] = set()
    telemetry_port = _free_port(avoid=drawn)
    drawn.add(telemetry_port)
    command_port = _free_port(avoid=drawn)
    drawn.add(command_port)
    file_port = _free_port("tcp", avoid=drawn)
    drawn.add(file_port)
    video_port = _free_port(avoid=drawn)
    drawn.add(video_port)

    link = LinkConfig(
        enabled=True,
        boat_bind_ip="127.0.0.1",
        ground_host="auto",
        telemetry_port=telemetry_port,
        command_port=command_port,
        file_port=file_port,
        video_port=video_port,
        # Fast enough that a test does not spend seconds waiting for a
        # snapshot, slow enough that the console's link monitor still sees a
        # healthy stream rather than a flood.
        telemetry_rate_hz=20.0,
        heartbeat_timeout_s=0.3,
        link_loss_timeout_s=1.0,
        # The boat's own envelope is deliberately tighter than the protocol's
        # +/-100 so the clamp test can prove the boat defends itself even if a
        # console asks for more.
        manual_max_throttle_pct=60.0,
        manual_max_steering_pct=60.0,
        manual_ramp_rate_pct_per_s=600.0,
        manual_command_timeout_s=0.6,
    )
    boat_config = AppConfig(
        link=link,
        video=VideoStreamConfig(enabled=False),
        camera=CameraConfig(enabled=False),
        database=DatabaseConfig(enabled=False),
        telemetry=TelemetryConfig(enabled=False),
        ui=UISConfig(enabled=False),
        logging=LoggingConfig(directory=str(tmp_path / "logs"), level="WARNING"),
    )

    # ``initialize()`` calls the module-level ``load_config``. Patching it here
    # keeps the production path (same Application, same link, same handlers)
    # while skipping a throwaway YAML tree.
    monkeypatch.setattr(boat_application, "load_config", lambda _path: boat_config)

    paths = ApplicationPaths(
        config_path=tmp_path / "unused.yaml",
        missions_dir=tmp_path / "missions",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
    )
    boat = Application(paths, simulate=True, ui_mode=None)
    boat.initialize()

    gs_cfg = GSConfig(
        # Pinned rather than "auto": broadcast does not reliably reach the
        # loopback interface. Discovery has its own tests.
        boat_host="127.0.0.1",
        bind_ip="127.0.0.1",
        telemetry_port=telemetry_port,
        command_port=command_port,
        file_port=file_port,
        video_port=video_port,
        ping_interval_s=0.05,
        stale_telemetry_s=0.5,
        link_loss_timeout_s=1.0,
        ack_timeout_s=0.3,
        ack_retries=3,
        critical_ack_timeout_s=0.2,
        critical_ack_retries=4,
        video_enabled=False,
        record_telemetry_csv=False,
        ui_refresh_ms=50,
        # Let the console ask for the full protocol range; the boat's 60%
        # envelope is what must stop it.
        manual_max_throttle_pct=100.0,
        manual_max_steering_pct=100.0,
        manual_send_hz=10.0,
        missions_dir=str(tmp_path / "gs_missions"),
        output_dir=str(tmp_path / "gs_output"),
        log_dir=str(tmp_path / "gs_logs"),
    )
    gs_cfg.validate()

    console = GroundStationApp(gs_cfg, EventLog(capacity=200))
    console.start()

    try:
        # Wait for a full round trip: the console's ping reaches the boat, the
        # boat learns the console and telemetry comes back. Only then is the
        # boat willing to accept MANUAL (it refuses without ground contact).
        _wait_until(
            lambda: console.link.state.value in ("UP", "DEGRADED")
            and console.snapshot.updated_mono > 0.0,
            message=(
                "the console never established contact with the boat; "
                f"console state={console.link.state.value}, "
                f"boat link={boat.link.link_state.value if boat.link else 'none'}"
            ),
        )
        yield _BoatRig(boat, boat_config), _ConsoleRig(console)
    finally:
        # Stop the manual loop before shutdown so no thread writes thrusters
        # while the rest of the application is being torn down.
        try:
            if boat.manual is not None and boat.manual.active:
                boat._stop_manual("test teardown")
        except Exception:  # noqa: BLE001 — teardown must not mask the failure
            pass
        console.stop()
        boat.shutdown()


def _enter_manual(console: _ConsoleRig) -> None:
    ticket = console.app.manual()
    assert ticket.wait(WAIT_S), "MANUAL was never acknowledged"
    assert ticket.ok, f"MANUAL was refused: {ticket.detail}"


def test_manual_setpoint_reaches_thrusters_through_the_mixer(boat_and_console):
    """The full operator path produces the mixed left/right percentages."""
    boat, console = boat_and_console
    _enter_manual(console)
    assert boat.manual_active

    # differential_mix(30, 20) == (10, 50). Sending it for long enough to
    # outlast the ramp proves the *output*, not merely that a packet arrived.
    console.stream(30.0, 20.0, duration_s=0.5)

    _wait_until(
        lambda: abs(boat.output()[0] - 10.0) < 1.5
        and abs(boat.output()[1] - 50.0) < 1.5,
        message=f"thrusters never reached the mixed setpoint: {boat.output()}",
    )

    # And the operator's screen shows it, via the telemetry the boat sent back.
    _wait_until(
        lambda: console.snapshot.manual_active
        and abs((console.snapshot.manual_throttle_pct or 0.0) - 30.0) < 1.5
        and abs((console.snapshot.manual_steering_pct or 0.0) - 20.0) < 1.5,
        message=(
            "telemetry did not report the active manual setpoint: "
            f"active={console.snapshot.manual_active} "
            f"throttle={console.snapshot.manual_throttle_pct} "
            f"steering={console.snapshot.manual_steering_pct}"
        ),
    )

    # AUTO releases manual and stops the boat. Leaving the loop running would
    # let a stale stick position drive after the operator let go.
    ticket = console.app.auto()
    assert ticket.wait(WAIT_S) and ticket.ok, ticket.detail
    _wait_until(
        lambda: not boat.manual_active and boat.output() == (0.0, 0.0),
        message=f"AUTO did not stop manual output: {boat.output()}",
    )


def test_boat_clamps_a_setpoint_the_console_was_allowed_to_send(boat_and_console):
    """Defence in depth: the boat enforces its own envelope, not the console's."""
    boat, console = boat_and_console
    _enter_manual(console)

    # The console is configured to allow +/-100; the boat's link config says
    # 60. The operator must not be able to exceed the boat's limit by using a
    # differently-configured (or malicious) console.
    console.stream(100.0, 100.0, duration_s=0.5)

    _wait_until(
        lambda: abs((console.snapshot.manual_throttle_pct or 0.0) - 60.0) < 1.5
        and abs((console.snapshot.manual_steering_pct or 0.0) - 60.0) < 1.5,
        message=(
            "the boat did not clamp to its configured 60% envelope: "
            f"throttle={console.snapshot.manual_throttle_pct} "
            f"steering={console.snapshot.manual_steering_pct}"
        ),
    )
    # differential_mix(60, 60) == (0, 100): full turn authority, no forward.
    _wait_until(
        lambda: abs(boat.output()[0]) < 1.5 and abs(boat.output()[1] - 100.0) < 1.5,
        message=f"mixer output was not the clamped command: {boat.output()}",
    )


def test_stopping_the_setpoint_stream_stops_the_boat(boat_and_console):
    """A dead console must not leave the throttle latched."""
    boat, console = boat_and_console
    _enter_manual(console)
    console.stream(30.0, 0.0, duration_s=0.4)
    _wait_until(
        lambda: abs(boat.output()[0] - 30.0) < 1.5,
        message=f"thrusters never ramped up: {boat.output()}",
    )

    # Stop sending. The boat's manual_command_timeout_s is 0.6s in this
    # fixture; wait well past it for the controller's own fail-stop.
    _wait_until(
        lambda: not boat.manual_active and boat.output() == (0.0, 0.0),
        timeout=WAIT_S,
        message=f"the boat kept driving after setpoints stopped: {boat.output()}",
    )
    _wait_until(
        lambda: console.snapshot.manual_timed_out,
        message="the console was never told that manual control timed out",
    )


def test_hold_and_abort_are_acknowledged_without_a_mission(boat_and_console):
    """Safety verbs work in manual even when no mission is loaded.

    A rejected HOLD would look like a broken button at the worst moment. The
    boat must answer "stopped", release manual, and zero thrust.
    """
    boat, console = boat_and_console

    _enter_manual(console)
    console.stream(30.0, 0.0, duration_s=0.3)
    ticket = console.app.hold()
    assert ticket.wait(WAIT_S), "HOLD was never acknowledged"
    assert ticket.ok, f"HOLD was refused with no mission loaded: {ticket.detail}"
    _wait_until(
        lambda: not boat.manual_active and boat.output() == (0.0, 0.0),
        message=f"HOLD did not stop manual thrust: {boat.output()}",
    )

    _enter_manual(console)
    console.stream(30.0, 0.0, duration_s=0.3)
    ticket = console.app.abort()
    assert ticket.wait(WAIT_S), "ABORT was never acknowledged"
    assert ticket.ok, f"ABORT was refused with no mission loaded: {ticket.detail}"
    _wait_until(
        lambda: not boat.manual_active and boat.output() == (0.0, 0.0),
        message=f"ABORT did not stop manual thrust: {boat.output()}",
    )


def test_start_and_resume_are_refused_while_manual_is_active(boat_and_console):
    """Two controllers must never own the thrusters at once."""
    boat, console = boat_and_console
    _enter_manual(console)

    start = console.app.start_mission()
    assert start.wait(WAIT_S), "START was never acknowledged"
    assert not start.ok, "the boat armed a mission while manual control was active"
    assert "manual" in start.detail.lower(), start.detail

    resume = console.app.resume()
    assert resume.wait(WAIT_S), "RESUME was never acknowledged"
    assert not resume.ok, "the boat resumed a mission while manual control was active"
    assert "manual" in resume.detail.lower(), resume.detail

    # And the refusals did not disturb the manual loop.
    assert boat.manual_active


def test_setpoint_without_manual_is_refused(boat_and_console):
    """A setpoint is only meaningful after an explicit takeover."""
    boat, console = boat_and_console
    console.stream(30.0, 0.0, duration_s=0.2)
    assert not boat.manual_active, "a setpoint started manual control by itself"
    assert boat.output() == (0.0, 0.0), f"the boat moved without MANUAL: {boat.output()}"

    # ``manual_control()`` is deliberately not retransmitted, so its ACK is
    # never correlated with a ticket (a stale throttle must not be replayed).
    # Send the same payload with a tracked ticket to read the boat's refusal.
    ticket = console.link.send_command(
        proto.Command.MANUAL_CONTROL,
        {"throttle_pct": 30.0, "steering_pct": 0.0},
    )
    assert ticket.wait(WAIT_S), "MANUAL_CONTROL was never acknowledged"
    assert not ticket.ok, "the boat accepted a setpoint without MANUAL"
    assert "manual" in ticket.detail.lower(), ticket.detail
