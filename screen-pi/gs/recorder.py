"""Telemetry recording to CSV.

The console is the only place with a continuous view of the boat, so it is
also the only place a survey log can be written. One row per sample at
``record_rate_hz``, in a flat header that is appended to as fields are
discovered — because the boat's telemetry payload is a snapshot of an
evolving application state and a new field can appear mid-survey.

Appending columns mid-file is unusual for a strict CSV reader, so the
writer keeps a *stable* header per file by starting a new segment when the
field set changes, and names segments ``..._v1.csv``, ``..._v2.csv``. A
post-processing script that wants one table can ``pandas.concat`` them; a
spreadsheet user gets a prompt but no silent column misalignment.
"""

from __future__ import annotations

import csv
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from gs.config import GSConfig
from gs.events import EventLog

#: Sample history kept in RAM for the live charts. ~8 minutes at 1 Hz.
_HISTORY = 480

#: How the recorder flattens nested telemetry (the boat sends a ``comms``
#: sub-object). Flattened to ``comms_rtt_ms`` etc. so one table works.
_PREFIX = "comms_"


def flatten(payload: dict[str, Any]) -> dict[str, Any]:
    """Flatten a telemetry payload into a single-level row.

    Lists are joined rather than expanded: a growing list (waypoint ids) would
    otherwise force a new CSV segment every time it changed length, and its
    length is not a useful per-sample measurement.
    """
    row: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(value, dict):
            for sub, sub_value in value.items():
                row[f"{key}_{sub}"] = sub_value
        elif isinstance(value, (list, tuple)):
            row[key] = "|".join(str(v) for v in value[:16])
        else:
            row[key] = value
    return row


class TelemetryRecorder:
    """Rate-limited CSV writer fed from the link's telemetry callback."""

    def __init__(
        self,
        config: GSConfig,
        events: EventLog | None = None,
        clock: Any = None,
    ):
        self._cfg = config
        self._events = events or EventLog()
        self._clock = clock or time.time
        self._mono = time.monotonic

        self._lock = threading.Lock()
        self._file: Any = None
        self._writer: Any = None
        self._path: Path | None = None
        self._segment = 0
        self._header: list[str] | None = None
        self._last_write: float | None = None
        self._interval = 1.0 / max(0.05, config.record_rate_hz)
        self._rows = 0
        self._dropped = 0
        self._history: deque[dict[str, Any]] = deque(maxlen=_HISTORY)
        self._error_logged = False

    # ------------------------------------------------------------------ #
    def start_session(self) -> Path | None:
        """Open a new CSV named for the wall-clock start time."""
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self._clock()))
        out_dir = Path(self._cfg.output_dir)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._events.fail("log", f"cannot create {out_dir}: {exc}")
            return None
        path = out_dir / f"telemetry-{stamp}.csv"
        self.close()
        with self._lock:
            self._path = path
            self._segment = 0
            self._file = None
            self._writer = None
            self._header = None
            self._rows = 0
            self._dropped = 0
            self._last_write = None
            self._error_logged = False
        self._events.info("log", f"recording telemetry to {path}")
        return path

    def stop_session(self) -> None:
        path = self._path
        self.close()
        if path is not None:
            self._events.info(
                "log", f"stopped recording after {self._rows} rows -> {path.name}"
            )

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                try:
                    self._file.flush()
                    self._file.close()
                except OSError:
                    pass
            self._file = None
            self._writer = None

    # ------------------------------------------------------------------ #
    def on_telemetry(self, payload: dict[str, Any]) -> None:
        """Telemetry callback. Runs on the link's RX thread."""
        row = flatten(payload)
        with self._lock:
            self._history.append(row)
        if not self._cfg.record_telemetry_csv:
            return
        now = self._mono()
        with self._lock:
            # ``_last_write`` of None means "nothing written yet": the first
            # sample of a session must always land, whatever the clock
            # happens to read.
            if self._last_write is not None and now - self._last_write < self._interval:
                self._dropped += 1
                return
            self._last_write = now
        self._write_row(row)

    def _write_row(self, row: dict[str, Any]) -> None:
        keys = sorted(row)
        with self._lock:
            if self._header is None:
                self._header = keys
                if not self._open_segment():
                    return
            elif keys != self._header:
                # New or removed telemetry fields: start a new segment
                # rather than write a row whose columns do not line up.
                self._segment += 1
                self._close_file_locked()
                self._header = keys
                self._open_segment()
                if self._writer is None:
                    return
            writer = self._writer
            if writer is None:
                return
            try:
                writer.writerow({k: row.get(k, "") for k in self._header})
                # Flushed per row on purpose: a Pi losing power mid-survey
                # must not lose the samples it already had. The rows are
                # small and the rate is ~1 Hz.
                self._file.flush()
                self._rows += 1
            except (OSError, ValueError) as exc:
                if not self._error_logged:
                    self._error_logged = True
                    self._events.fail(
                        "log",
                        f"telemetry logging failed and has been disabled for "
                        f"this session: {exc}",
                    )
                self._close_file_locked()

    def _open_segment(self) -> bool:
        if self._path is None:
            return False
        suffix = "" if self._segment == 0 else f"_v{self._segment + 1}"
        target = self._path.with_name(f"{self._path.stem}{suffix}.csv")
        try:
            self._file = target.open("w", newline="", encoding="utf-8")
        except OSError as exc:
            self._events.fail("log", f"cannot open {target}: {exc}")
            self._file = None
            return False
        self._writer = csv.DictWriter(self._file, fieldnames=self._header or [])
        self._writer.writeheader()
        self._events.info("log", f"telemetry segment {target.name} started")
        return True

    def _close_file_locked(self) -> None:
        if self._file is not None:
            try:
                self._file.flush()
                self._file.close()
            except OSError:
                pass
        self._file = None
        self._writer = None

    # ------------------------------------------------------------------ #
    def history(self, limit: int = 120) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._history)
        return items[-limit:] if limit > 0 else items

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "rows": self._rows,
                "dropped_over_rate": self._dropped,
                "file": self._path.name if self._path else "-",
                "segment": self._segment + 1,
                "columns": len(self._header or []),
                "buffered": len(self._history),
            }


__all__ = ["TelemetryRecorder", "flatten"]
