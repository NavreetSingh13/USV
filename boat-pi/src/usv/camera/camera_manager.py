"""Camera subsystem: manages the camera lifecycle behind the HAL.

Provides initialization, preview, health monitoring, optional recording,
and clean shutdown. Camera processing runs in a separate thread so it
never blocks navigation.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from usv.config.schema import CameraConfig
from usv.hal.interfaces import CameraInterface


@dataclass
class CameraFrame:
    data: bytes
    width: int
    height: int
    timestamp: float


class CameraManager:
    """Owns the camera HAL device and a background capture thread.

    If no camera interface is provided (e.g., headless/simulation without a
    camera), the manager stays idle and is_healthy() reports accordingly.
    """

    def __init__(self, camera: CameraInterface | None, config: CameraConfig):
        self._camera = camera
        self._config = config
        self._running = False
        self._thread: threading.Thread | None = None
        self._latest_frame: CameraFrame | None = None
        self._last_frame_time = 0.0
        self._healthy = True
        self._lock = threading.Lock()
        self._frames_captured = 0
        self.last_error: str | None = None

    def start(self) -> None:
        if not self._config.enabled or self._camera is None:
            self._running = False
            return
        try:
            self._camera.start()
        except Exception:  # noqa: BLE001 — camera hardware may be unplugged
            self._healthy = False
            self._running = False
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._capture_loop, name="usv-camera", daemon=True
        )
        self._thread.start()

    def _capture_loop(self) -> None:
        """Continuously attempt frame capture; never blocks forever."""
        while self._running:
            try:
                if self._camera is None:
                    self._healthy = False
                    self.last_error = "no camera backend"
                    return
                frame = self._camera.capture_frame()
                if frame is not None:
                    with self._lock:
                        self._latest_frame = CameraFrame(
                            data=frame,
                            width=self._config.resolution_width,
                            height=self._config.resolution_height,
                            timestamp=time.monotonic(),
                        )
                        self._frames_captured += 1
                        self._last_frame_time = time.monotonic()
                        self._healthy = True
                        self.last_error = None
                time.sleep(max(0.0, 1.0 / self._config.fps))
            except Exception as exc:  # noqa: BLE001 — keep the capture loop alive
                # Record the failure for diagnostics but don't latch it: a
                # transient bad frame must not permanently kill health.
                self._healthy = False
                detail = str(exc) or exc.__class__.__name__
                dev_err = (
                    getattr(self._camera, "last_error", None)
                    if self._camera is not None
                    else None
                )
                self.last_error = f"{detail} ({dev_err})" if dev_err else detail
                time.sleep(0.1)

    def get_frame(self) -> CameraFrame | None:
        with self._lock:
            return self._latest_frame

    def is_healthy(self) -> bool:
        if not self._config.enabled or self._camera is None:
            return True
        if not self._running:
            return False
        if not self._healthy:
            return False
        age = time.monotonic() - self._last_frame_time
        return age < self._config.health_timeout_s

    @property
    def frames_captured(self) -> int:
        return self._frames_captured

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._camera is not None and self._config.enabled:
            try:
                self._camera.stop()
            except Exception:  # noqa: BLE001 — nothing else to do at shutdown
                pass
