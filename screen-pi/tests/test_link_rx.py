"""The console receive loop must survive transient socket errors.

Regression test for a real two-process failure: the ground station pings the
boat before it is powered up, Windows turns the resulting ICMP
port-unreachable into ``WSAECONNRESET`` on the next ``recvfrom``, and the old
loop treated that as fatal. It exited once at startup and the console showed
NO LINK forever, even after the boat came online.
"""

from __future__ import annotations

from typing import Any

from gs.link import GroundLink
from gslink import protocol as proto


class _FlakySocket:
    """Raise the two transient errors, then deliver one real datagram."""

    def __init__(self, link: GroundLink, packets: list[bytes]) -> None:
        self.link = link
        self.packets = packets
        self.calls = 0

    def recvfrom(self, _size: int) -> tuple[bytes, tuple[str, int]]:
        self.calls += 1
        if self.calls == 1:
            raise ConnectionResetError("stale ICMP port-unreachable")
        if self.calls == 2:
            raise OSError("transient receive error")
        if self.packets:
            return self.packets.pop(0), ("127.0.0.1", 14551)
        self.link._stop.set()
        raise TimeoutError


def test_receive_loop_survives_transient_errors(gs_config, events) -> None:
    link = GroundLink(gs_config, events)
    received: list[dict[str, Any]] = []
    link.on_telemetry(received.append)
    envelope = proto.make_telemetry({"mission_id": "m-after-errors"}, seq=1)
    link._sock = _FlakySocket(link, [proto.encode(envelope)])  # type: ignore[assignment]
    link._stop.clear()

    link._rx_loop()

    assert len(received) == 1
    assert received[0]["mission_id"] == "m-after-errors"
    assert link.stats()["packets_rx"] == 1
