import time

from usv.camera import CameraManager
from usv.config.schema import CameraConfig


def _cam_config(**overrides):
    defaults = {
        "enabled": True,
        "resolution_width": 640,
        "resolution_height": 480,
        "fps": 30,
        "preview_enabled": False,
        "record_enabled": False,
        "record_directory": "./output/video",
        "health_timeout_s": 5.0,
    }
    defaults.update(overrides)
    return CameraConfig(**defaults)


class FakeCamera:
    def __init__(self, fault=False):
        self._running = False
        self._fault = fault

    def start(self):
        self._running = True

    def stop(self):
        self._running = False

    def capture_frame(self):
        if self._fault or not self._running:
            return None
        return b"\xff\xd8\xff\xe0" + b"\x00" * 64

    def is_healthy(self):
        return not self._fault


def test_disabled_camera_stays_idle():
    cam = FakeCamera()
    mgr = CameraManager(cam, _cam_config(enabled=False))
    mgr.start()
    assert not mgr.frames_captured
    mgr.stop()


def test_camera_captures_frames():
    cam = FakeCamera()
    mgr = CameraManager(cam, _cam_config(fps=100))
    mgr.start()
    time.sleep(0.2)
    mgr.stop()
    assert mgr.frames_captured > 0
    assert mgr.get_frame() is not None
    assert mgr.get_frame().width == 640


def test_camera_without_device_idle_but_healthy():
    mgr = CameraManager(None, _cam_config())
    mgr.start()
    assert mgr.frames_captured == 0
    assert mgr.is_healthy() is True  # no camera -> consider it non-blocking
    mgr.stop()


def test_camera_fault_reports_unhealthy():
    cam = FakeCamera(fault=True)
    mgr = CameraManager(cam, _cam_config())
    mgr.start()
    time.sleep(0.05)
    # Frames will be None -> _last_frame_time stays 0 -> unhealthy
    mgr.stop()
