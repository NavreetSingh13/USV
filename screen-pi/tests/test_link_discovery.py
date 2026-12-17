"""Tests for the console's half of peer discovery.

The boat's DHCP lease changes and nobody wants to read an IP off a monitor, so
the shipped configuration is ``boat_host: auto``. These tests pin down the two
halves of that promise:

* before the boat speaks, commands go to the broadcast address;
* once a *valid* packet arrives, its source becomes the command destination;
* a malformed datagram must not be allowed to redirect commands.
"""

from __future__ import annotations

from typing import Any

from gs.config import GSConfig
from gs.link import GroundLink
from gslink import protocol as proto


class _ScriptedSocket:
    """Deliver ``(raw, addr)`` pairs, then end the receive loop."""

    def __init__(self, link: GroundLink, packets: list[tuple[bytes, tuple[str, int]]]):
        self.link = link
        self.packets = list(packets)

    def recvfrom(self, _size: int) -> tuple[bytes, tuple[str, int]]:
        if self.packets:
            return self.packets.pop(0)
        self.link._stop.set()
        raise TimeoutError


def _auto_link(events) -> GroundLink:
    return GroundLink(GSConfig(boat_host="auto"), events)


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #


def test_auto_broadcasts_until_the_boat_speaks(events) -> None:
    link = _auto_link(events)
    assert link.boat_host == "255.255.255.255"
    assert link.discovered_boat_host is None


def test_a_valid_packet_teaches_the_command_destination(events) -> None:
    link = _auto_link(events)
    link._learn_boat_addr(("192.168.1.77", 54321))
    assert link.boat_host == "192.168.1.77"
    assert link.discovered_boat_host == "192.168.1.77"


def test_a_malformed_packet_cannot_redirect_commands(events) -> None:
    """Learning happens only after ``decode`` succeeds, so a stray UDP packet
    from anything on the LAN cannot take over the command address."""
    link = _auto_link(events)
    good = proto.encode(proto.make_telemetry({"mission_id": "m"}, seq=1))
    link._sock = _ScriptedSocket(  # type: ignore[assignment]
        link,
        [
            (b"this is not a protocol envelope", ("10.1.1.1", 14551)),
            (good, ("10.2.2.2", 14551)),
        ],
    )
    link._stop.clear()

    link._rx_loop()

    assert link.discovered_boat_host == "10.2.2.2"


def test_a_pinned_host_is_used_and_discovery_is_informational(events) -> None:
    link = GroundLink(GSConfig(boat_host="10.0.0.9"), events)
    assert link.boat_host == "10.0.0.9"
    assert link.discovered_boat_host == "10.0.0.9"

    link._learn_boat_addr(("192.168.1.77", 1234))
    assert link.boat_host == "10.0.0.9", "discovery overrode a pinned address"


# --------------------------------------------------------------------------- #
# Retransmission policy
# --------------------------------------------------------------------------- #


def test_a_manual_setpoint_is_never_queued_for_retry(events, monkeypatch) -> None:
    link = _auto_link(events)
    monkeypatch.setattr(link, "_transmit", lambda env: True)

    link.send_command(
        proto.Command.MANUAL_CONTROL,
        {"throttle_pct": 10.0, "steering_pct": 0.0},
        retransmit=False,
    )

    assert link._pending == {}


def test_an_ordinary_command_is_queued_for_retry(events, monkeypatch) -> None:
    link = _auto_link(events)
    monkeypatch.setattr(link, "_transmit", lambda env: True)

    link.send_command(proto.Command.HOLD)

    assert len(link._pending) == 1


def test_a_failed_non_retransmitted_send_resolves_as_an_error(events) -> None:
    """The caller still learns the setpoint never left, even though nothing is
    queued to try again."""
    link = _auto_link(events)
    link._sock = None  # ``_transmit`` returns False without a socket

    ticket = link.send_command(
        proto.Command.MANUAL_CONTROL,
        {"throttle_pct": 10.0, "steering_pct": 0.0},
        retransmit=False,
    )

    assert ticket.acked
    assert ticket.status is proto.AckStatus.ERROR
    assert link._pending == {}


def test_the_send_is_the_newest_value_not_a_backlog(events, monkeypatch) -> None:
    sent: list[dict[str, Any]] = []

    def capture(env: dict[str, Any]) -> bool:
        sent.append(dict(env))
        return True

    link = _auto_link(events)
    monkeypatch.setattr(link, "_transmit", capture)

    link.send_command(
        proto.Command.MANUAL_CONTROL,
        {"throttle_pct": 10.0, "steering_pct": 0.0},
        retransmit=False,
    )
    link.send_command(
        proto.Command.MANUAL_CONTROL,
        {"throttle_pct": 25.0, "steering_pct": 5.0},
        retransmit=False,
    )

    assert [env["args"] for env in sent] == [
        {"throttle_pct": 10.0, "steering_pct": 0.0},
        {"throttle_pct": 25.0, "steering_pct": 5.0},
    ]
