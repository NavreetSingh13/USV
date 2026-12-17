"""Real camera driver for Raspberry Pi Camera via libcamera's picamera2.

Implements ``CameraInterface`` using ``picamera2`` (the official camera
library for Raspberry Pi OS). Imported lazily: the rest of the stack must
keep working when libcamera/picamera2 is absent (dev boxes, headless sim).

Requires (Raspberry Pi OS Bookworm or later):

    sudo apt install python3-picamera2
    sudo usermod -a -G video $USER   # reload session afterwards

Mirror/rotation options are intentionally left unconfigured — add only what
your lens mount requires, and verify on the bench.
"""

from __future__ import annotations

import time
from typing import Any

from usv.config.schema import CameraConfig
from usv.exceptions import USVError
from usv.hal.interfaces import CameraInterface


class Picamera2Camera(CameraInterface):
    """picamera2-backed camera implementing CameraInterface."""

    def __init__(self, config: CameraConfig):
        self._config = config
        self._running = False
        self._last_frame_at = 0.0
        self._init_error: str | None = None
        self._cam: Any | None = None
        self.last_error: str | None = None
        try:
            from picamera2 import Picamera2  # type: ignore[import-not-found]

            self._cam = Picamera2()
        except Exception as e:  # noqa: BLE001 — capture the import/config error
            self._init_error = str(e)

    def start(self) -> None:
        if self._cam is None:
            raise USVError(
                "picamera2 is not available ("
                + (self._init_error or "unknown error")
                + ") — install python3-picamera2 on Raspberry Pi OS"
            )
        try:
            config = self._cam.create_preview_configuration(
                main={
                    "size": (
                        self._config.resolution_width,
                        self._config.resolution_height,
                    ),
                },
            )
            self._cam.configure(config)
            self._cam.start()
            self._running = True
            self._last_frame_at = time.monotonic()
        except Exception as e:
            self._running = False
            raise USVError(f"camera start failed: {e}") from e

    def capture_frame(self) -> bytes | None:
        if not self._running or self._cam is None:
            return None
        try:
            buf = self._cam.capture_jpeg()
            if buf is None:
                self.last_error = "capture_jpeg returned None"
                return None
            data = bytes(buf)
            if data:
                self._last_frame_at = time.monotonic()
                self.last_error = None
                return data
            self.last_error = "capture_jpeg returned empty buffer"
        except Exception as exc:  # noqa: BLE001 — recorded, fall back below
            self.last_error = f"capture_jpeg: {exc}"
        try:
            import io

            img = self._cam.capture_image("main")
            if img is None:
                self.last_error = "capture_image returned None"
                return None
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=90)
            data = out.getvalue()
            self._last_frame_at = time.monotonic()
            self.last_error = None
            return data
        except Exception as exc:  # noqa: BLE001 — a failed capture is not a stop
            self.last_error = f"capture_image: {exc}"
            return None

    def stop(self) -> None:
        self._running = False
        if self._cam is not None:
            try:
                self._cam.stop()
            except Exception:  # noqa: BLE001 — shutdown best-effort
                pass

    def is_healthy(self) -> bool:
        if not self._running:
            return False
        return (time.monotonic() - self._last_frame_at) < self._config.health_timeout_s
