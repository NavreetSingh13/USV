"""Telemetry subsystem: optionally streams mission state over UDP.

This is not required for autonomous operation — it's an observability
channel for ground stations. No data is sent unless explicitly enabled
and a receiver is present.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable
from typing import Any


class TelemetrySender:
    """Sends JSON telemetry packets to a UDP endpoint at a configured rate.

    Uses a background thread so missing/blocked receivers never stall the
    navigation loop. When disabled, sending is a no-op.
    """

    def __init__(
        self,
        host: str,
        port: int,
        send_rate_hz: float = 2.0,
        enabled: bool = False,
    ):
        self._enabled = enabled and (host or "").strip() != ""
        self._host = host
        self._port = port
        self._rate = send_rate_hz
        self._thread: threading.Thread | None = None
        self._running = False
        self._provider: Callable[[], dict[str, Any]] | None = None
        self._packets_sent = 0

    def set_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        """Set the callable that returns the telemery dict to send."""
        self._provider = provider

    def start(self) -> None:
        if not self._enabled or self._provider is None:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._loop, name="usv-telemetry", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        provider = self._provider
        try:
            interval = 1.0 / self._rate
            while self._running:
                try:
                    if provider is None:
                        break
                    data = provider()
                    if data:
                        payload = json.dumps(data).encode("utf-8")
                        sock.sendto(payload, (self._host, self._port))
                        self._packets_sent += 1
                except OSError:
                    pass
                time.sleep(interval)
        finally:
            sock.close()

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def packets_sent(self) -> int:
        return self._packets_sent
