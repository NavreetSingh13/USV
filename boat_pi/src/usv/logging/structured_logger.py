"""Structured JSON-lines logger with size-based rotation.

Every log line is a single JSON object tagged with a subsystem name and
severity, so operator tooling / log analysis can filter and parse reliably
instead of scraping free-text messages.

Each log directory gets its own underlying :mod:`logging` logger, so two
``StructuredLogger`` instances pointed at different directories (the boat,
the HaLow driver, a test) never share a file handle. ``close()`` flushes,
closes and detaches the handler so mission end / interpreter shutdown does
not leave ``usv.log`` open (which blocks directory cleanup on Windows and
can lose the final buffered lines on a Pi power cut).
"""

from __future__ import annotations

import hashlib
import json
import logging
import logging.handlers
import threading
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Self


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "subsystem": getattr(record, "subsystem", "general"),
            "message": record.getMessage(),
        }
        extra = getattr(record, "extra_fields", None)
        if extra:
            payload.update(extra)
        return json.dumps(payload)


class StructuredLogger:
    """Append-only JSON-lines logger bound to one directory.

    Instances are safe to use from multiple threads. Call :meth:`close` when
    the owning component shuts down; it is idempotent.
    """

    #: Weak registry of live instances, used by :meth:`close_all` so tests and
    #: abnormal shutdowns can release every file handle in one place.
    _instances: weakref.WeakSet[StructuredLogger] = weakref.WeakSet()
    _registry_lock = threading.Lock()

    def __init__(
        self,
        directory: str | Path,
        max_file_mb: int = 20,
        backup_count: int = 10,
        level: str = "INFO",
    ):
        self.directory = Path(directory).expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True)

        # One logger per log directory. The name is stable for a directory so
        # re-creating a logger for the same folder reuses the open handler
        # instead of duplicating every line.
        digest = hashlib.sha1(
            str(self.directory).encode("utf-8"), usedforsecurity=False
        ).hexdigest()[:16]
        self._logger = logging.getLogger(f"usv.{digest}")
        self._logger.setLevel(getattr(logging, level.upper(), logging.INFO))
        self._logger.propagate = False

        self._lock = threading.Lock()
        self._handler: logging.Handler | None = None
        self._owns_handler = False
        self._closed = False

        if not self._logger.handlers:
            handler = logging.handlers.RotatingFileHandler(
                self.directory / "usv.log",
                maxBytes=max_file_mb * 1024 * 1024,
                backupCount=backup_count,
            )
            handler.setFormatter(_JsonFormatter())
            self._logger.addHandler(handler)
            self._handler = handler
            self._owns_handler = True
        else:
            self._handler = self._logger.handlers[0]

        with StructuredLogger._registry_lock:
            StructuredLogger._instances.add(self)

    # -- emission ---------------------------------------------------------- #
    def log(
        self,
        level: str,
        subsystem: str,
        message: str,
        **extra_fields: Any,
    ) -> None:
        if self._closed:
            return
        self._logger.log(
            getattr(logging, level.upper(), logging.INFO),
            message,
            extra={"subsystem": subsystem, "extra_fields": extra_fields},
        )

    def info(self, subsystem: str, message: str, **kw: Any) -> None:
        self.log("INFO", subsystem, message, **kw)

    def warning(self, subsystem: str, message: str, **kw: Any) -> None:
        self.log("WARNING", subsystem, message, **kw)

    def error(self, subsystem: str, message: str, **kw: Any) -> None:
        self.log("ERROR", subsystem, message, **kw)

    # -- lifecycle --------------------------------------------------------- #
    def flush(self) -> None:
        """Force buffered lines to disk (used before a safety transition)."""
        with self._lock:
            handler = self._handler
        if handler is not None:
            try:
                handler.flush()
            except Exception:  # noqa: BLE001 — flushing must never raise
                pass

    def close(self) -> None:
        """Flush, close and detach this logger's file handler (idempotent)."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            handler = self._handler
            owns = self._owns_handler
            self._handler = None
            self._owns_handler = False
        if handler is None:
            return
        try:
            handler.flush()
        except Exception:  # noqa: BLE001 — close must never raise
            pass
        if owns:
            try:
                self._logger.removeHandler(handler)
            except Exception:  # noqa: BLE001
                pass
            try:
                handler.close()
            except Exception:  # noqa: BLE001
                pass
        with StructuredLogger._registry_lock:
            StructuredLogger._instances.discard(self)

    @classmethod
    def close_all(cls) -> None:
        """Close every live ``StructuredLogger`` (test / emergency shutdown)."""
        with cls._registry_lock:
            instances = list(cls._instances)
        for instance in instances:
            instance.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
