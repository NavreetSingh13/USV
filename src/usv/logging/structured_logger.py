"""Structured JSON-lines logger with size-based rotation.

Every log line is a single JSON object tagged with a subsystem name and
severity, so operator tooling / log analysis can filter and parse reliably
instead of scraping free-text messages.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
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
    def __init__(
        self,
        directory: str | Path,
        max_file_mb: int = 20,
        backup_count: int = 10,
        level: str = "INFO",
    ):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)

        self._logger = logging.getLogger("usv")
        self._logger.setLevel(getattr(logging, level.upper(), logging.INFO))
        self._logger.propagate = False

        if not self._logger.handlers:
            handler = logging.handlers.RotatingFileHandler(
                directory / "usv.log",
                maxBytes=max_file_mb * 1024 * 1024,
                backupCount=backup_count,
            )
            handler.setFormatter(_JsonFormatter())
            self._logger.addHandler(handler)

    def log(
        self,
        level: str,
        subsystem: str,
        message: str,
        **extra_fields: Any,
    ) -> None:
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
