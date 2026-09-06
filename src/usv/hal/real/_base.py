"""Shared infrastructure for NMEA-over-serial devices (GNSS, echo, compass).

Each NMEA device runs one background thread that is the *single reader* of
its serial port. All other consumers (control loop, home acquisition, UI)
read the cached latest sentence state — never the port directly. This keeps
the serial stream single-reader, which is required for correctness on real
UART hardware and preserves the deterministic-single-reader discipline used
by the simulator.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from usv.hal.nmea import NmeaStreamParser, ParsedSentence, parse_sentence
from usv.hal.ports import SerialPort

NowFn = Callable[[], float]


class SerialNmeaBase:
    """Background-thread serial reader producing parsed NMEA sentences."""

    def __init__(
        self,
        port: SerialPort,
        now_fn: NowFn | None = None,
    ):
        self._port = port
        self._now = time.monotonic if now_fn is None else now_fn
        self._parser = NmeaStreamParser()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sentence_count = 0
        self._error_count = 0
        self._last_sentence_at: float | None = None

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        if not self._port.is_open:
            raise RuntimeError(
                f"serial device {self._port.name} is closed — cannot start reader"
            )
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._pump, name=f"usv-serial-{self._port.name}", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        try:
            self._port.close()
        except Exception:  # noqa: BLE001, S110 — best-effort at shutdown
            pass

    # -- serial pump ----------------------------------------------------------
    def _pump(self) -> None:
        while not self._stop.is_set():
            try:
                data = self._port.read(256)
                if data:
                    self.handle_bytes(data)
            except Exception:  # noqa: BLE001 — keep the reader alive
                self._error_count += 1
                time.sleep(0.05)

    def handle_bytes(self, data: bytes) -> None:
        """Feed raw bytes into the stream parser and dispatch complete lines."""
        for line in self._parser.feed(data):
            parsed = parse_sentence(line)
            if parsed is None:
                continue
            with self._lock:
                self._sentence_count += 1
                self._last_sentence_at = self._now()
            self.handle_sentence(parsed)

    def handle_sentence(self, parsed: ParsedSentence) -> None:
        """Override: consume a single validated NMEA sentence."""
        raise NotImplementedError

    # -- shared accessors ------------------------------------------------------
    @property
    def port_open(self) -> bool:
        return bool(self._port.is_open)

    def has_stream(self) -> bool:
        """True when the device has delivered at least one valid NMEA sentence.

        Used by the startup self-test to distinguish a healthy-but-fixless
        module (cold-start GNSS with no satellite lock yet) from a dead
        serial line — the mission layer's failsafes handle a fix that never
        qualifies, but a device that never speaks must refuse to start.
        """
        with self._lock:
            return self.port_open and self._sentence_count > 0

    def _age_s(self) -> float | None:
        if self._last_sentence_at is None:
            return None
        return self._now() - self._last_sentence_at
