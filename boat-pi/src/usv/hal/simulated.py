"""Software-in-the-loop simulated hardware implementations.

Used for unit/integration testing, CI, and desktop development without
physical hardware attached. Implements the same Protocols as the real
drivers so `MissionExecutor` cannot tell the difference.
"""

from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from usv.config.schema import SimulationConfig
from usv.hal.interfaces import (
    BatteryMonitorInterface,
    CameraInterface,
    CompassInterface,
    DGPSInterface,
    GNSSInterface,
    ThrusterInterface,
    WiFiHaLowInterface,
)
from usv.models import GNSSRecord


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class SimulatedHardware:
    """Bundles all simulated devices and a simple kinematic vehicle model.

    A single object drives GNSS/compass readback so tests can move
    the vehicle and immediately see consistent sensor data.
    """

    lat: float = 37.8199
    lon: float = -122.4783
    heading_deg: float = 0.0
    speed_mps: float = 0.0
    battery_voltage: float = 24.0
    battery_current_a: float = 2.5
    inject_gnss_fault: bool = False
    inject_battery_low: bool = False
    inject_camera_fault: bool = False
    inject_heading_fault: bool = False
    inject_thruster_fault: bool = False
    seed: int | None = None
    config: SimulationConfig | None = None
    sim_config: SimulationConfig | None = None
    _last_update: float = 0.0

    def __post_init__(self) -> None:
        # Per-subsystem RNG streams, each derived deterministically from the
        # master seed. This keeps the motion/noise sequences reproducible even
        # when the UI/telemetry threads read sensors on their own wall-clock
        # cadence (a shared single RNG would be perturbed by thread timing).
        if self.seed is not None:
            self._noise_rng = random.Random(self.seed + 1)
            self._compass_rng = random.Random(self.seed + 2)
            self._hdop_rng = random.Random(self.seed + 3)
        else:
            self._noise_rng = random.Random()
            self._compass_rng = random.Random()
            self._hdop_rng = random.Random()
        if self.config is not None:
            self.battery_voltage = self.config.battery_voltage_start_v
            self.sim_config = self.config
        else:
            self.sim_config = None

    # --- internal kinematics -------------------------------------------------
    def step(self, left_pct: float, right_pct: float, dt: float) -> None:
        avg = (left_pct + right_pct) / 2.0
        diff = (right_pct - left_pct) / 2.0
        max_speed = self.sim_config.max_speed_mps if self.sim_config else 2.0
        turn_rate = self.sim_config.turn_rate_dps_per_pct if self.sim_config else 3.0
        self.speed_mps = max(0.0, avg / 100.0 * max_speed)  # up to max_speed at 100%
        turn_rate_dps = diff * turn_rate  # deg/s per % differential
        self.heading_deg = (self.heading_deg + turn_rate_dps * dt) % 360.0

        d_m = self.speed_mps * dt
        d_lat = (d_m * math.cos(math.radians(self.heading_deg))) / 111_320.0
        d_lon = (
            d_m
            * math.sin(math.radians(self.heading_deg))
            / (111_320.0 * math.cos(math.radians(self.lat)) + 1e-9)
        )
        self.lat += d_lat
        self.lon += d_lon
        drain = self.sim_config.battery_drain_rate_vs if self.sim_config else 0.00002
        self.battery_voltage = max(10.0, self.battery_voltage - drain * dt)
        self._last_update = time.monotonic()

    def _gnss_noise(self) -> tuple[float, float]:
        if self.sim_config is None or self.sim_config.position_noise_m == 0:
            return 0.0, 0.0
        # Add approximate GNSS noise in meters (1% of m_per_deg -> lat/lon delta)
        n = self.sim_config.position_noise_m
        lat_noise = self._noise_rng.gauss(0.0, n) / 111_320.0
        lon_noise = self._noise_rng.gauss(0.0, n) / (
            111_320.0 * math.cos(math.radians(self.lat)) + 1e-9
        )
        return lat_noise, lon_noise

    # --- GNSSInterface ---------------------------------------------------
    def gnss_read(self) -> GNSSRecord | None:
        if self.inject_gnss_fault:
            return None
        lat_noise, lon_noise = self._gnss_noise()
        return GNSSRecord(
            timestamp=_now_iso(),
            lat=self.lat + lat_noise,
            lon=self.lon + lon_noise,
            alt_m=0.0,
            fix_quality=1,
            hdop=1.0 + self._hdop_rng.random() * 0.3,
            num_sats=10,
            speed_mps=self.speed_mps,
            course_deg=self.heading_deg,
        )

    def gnss_healthy(self) -> bool:
        return not self.inject_gnss_fault

    # --- CompassInterface ----------------------------------------------------
    def compass_read(self) -> float | None:
        if self.inject_heading_fault:
            return None
        noise = self.sim_config.heading_noise_deg if self.sim_config else 1.0
        return (self.heading_deg + self._compass_rng.gauss(0.0, noise)) % 360.0

    def compass_healthy(self) -> bool:
        return not self.inject_heading_fault

    # --- BatteryMonitorInterface ------------------------------------------
    def battery_voltage_read(self) -> float:
        if self.inject_battery_low:
            return 19.0
        return self.battery_voltage

    def battery_current_read(self) -> float:
        return self.battery_current_a * (1.0 + abs(self.speed_mps) / 2.0)

    def battery_power_read(self) -> float:
        return self.battery_voltage_read() * self.battery_current_read()

    def battery_percent_read(self) -> float | None:
        # If config gives us a real range use it; otherwise estimate from nominal
        if self.sim_config is not None:
            v_high = self.sim_config.battery_voltage_start_v
            v_low = v_high * 0.714  # ~3.0V per cell of a 6S pack
        else:
            v_low = 18.0
            v_high = 25.2
        return max(
            0.0, min(100.0, (self.battery_voltage - v_low) / (v_high - v_low) * 100.0)
        )

    def battery_healthy(self) -> bool:
        return True

    # --- CameraInterface ------------------------------------------------------
    def camera_capture(self) -> bytes | None:
        if self.inject_camera_fault:
            return None
        # Return a minimal synthetic image (not a real photograph)
        return b"\xff\xd8\xff\xe0" + b"\x00\x00" * 32  # tiny fake JPEG header

    def camera_healthy(self) -> bool:
        return not self.inject_camera_fault


class SimGNSS(GNSSInterface):
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw

    def read(self) -> GNSSRecord | None:
        return self._hw.gnss_read()

    def is_healthy(self) -> bool:
        return self._hw.gnss_healthy()


class SimCompass(CompassInterface):
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw

    def read_heading_deg(self) -> float | None:
        return self._hw.compass_read()

    def is_healthy(self) -> bool:
        return self._hw.compass_healthy()


class SimThrusters(ThrusterInterface):
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw
        self._last_left = 0.0
        self._last_right = 0.0
        self._healthy = True
        self._enabled = False

    def set_thrust(self, left_pct: float, right_pct: float) -> None:
        if not self._enabled:
            self._last_left = 0.0
            self._last_right = 0.0
            return
        self._last_left = max(-100.0, min(100.0, left_pct))
        self._last_right = max(-100.0, min(100.0, right_pct))

    def stop(self) -> None:
        self._last_left = 0.0
        self._last_right = 0.0

    def enable(self) -> None:
        self._enabled = True

    def disable(self) -> None:
        self._enabled = False
        self._last_left = 0.0
        self._last_right = 0.0

    def is_healthy(self) -> bool:
        return self._healthy and not getattr(self._hw, "inject_thruster_fault", False)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def last_left(self) -> float:
        return self._last_left

    @property
    def last_right(self) -> float:
        return self._last_right


class SimBattery(BatteryMonitorInterface):
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw
        self._last_ts = _now_iso()

    def read_voltage(self) -> float:
        self._last_ts = _now_iso()
        return self._hw.battery_voltage_read()

    def read_current(self) -> float:
        self._last_ts = _now_iso()
        return self._hw.battery_current_read()

    def read_power(self) -> float:
        self._last_ts = _now_iso()
        return self._hw.battery_power_read()

    def read_percent(self) -> float | None:
        self._last_ts = _now_iso()
        return self._hw.battery_percent_read()

    def read_temperature(self) -> float | None:
        self._last_ts = _now_iso()
        return 25.0

    def is_healthy(self) -> bool:
        return self._hw.battery_healthy()

    def timestamp(self) -> str:
        return self._last_ts


class SimCamera(CameraInterface):
    def __init__(self, hw: SimulatedHardware):
        self._hw = hw
        self._running = False

    def start(self) -> None:
        self._running = True

    def stop(self) -> None:
        self._running = False

    def capture_frame(self) -> bytes | None:
        if not self._running:
            return None
        return self._hw.camera_capture()

    def is_healthy(self) -> bool:
        return self._hw.camera_healthy()


class SimDGPS(SimGNSS, DGPSInterface):
    """Simulated DGPS receiver with correction support."""

    def __init__(self, hw: SimulatedHardware):
        super().__init__(hw)
        self._dgps_active = True
        self._correction_age = 0.5
        self._station_id = 1234

    def start(self) -> None:
        """Start the simulated DGPS (no-op for simulation)."""

    def read(self):
        fix = super().read()
        if fix:
            # DGPS fix quality: 2=DGPS, 4=RTK fixed, 5=RTK float
            fix.fix_quality = 2
            fix.hdop = max(0.5, fix.hdop * 0.3)
            fix.num_sats = min(12, fix.num_sats + 2)
        return fix

    def is_healthy(self) -> bool:
        return super().is_healthy() and self._dgps_active

    def get_correction_age(self) -> float | None:
        return self._correction_age

    def get_station_id(self) -> int | None:
        return self._station_id

    def is_dgps_active(self) -> bool:
        return self._dgps_active

    def set_dgps_active(self, active: bool) -> None:
        self._dgps_active = active


class SimWiFiHaLow(WiFiHaLowInterface):
    """Simulated WiFi HaLow radio for testing."""

    def __init__(self):
        self._connected = False
        self._ssid = ""
        self._password = ""
        self._signal = -45
        self._rate = 2.0
        self._channel = 1
        self._healthy = True
        self._stop = threading.Event()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop, name="sim-halow-monitor", daemon=True
        )

    def start(self) -> None:
        """Start the simulated WiFi HaLow (no-op for simulation)."""

    def connect(self, ssid: str, password: str) -> bool:
        self._ssid = ssid
        self._password = password
        self._connected = True
        self._monitor_thread.start()
        return True

    def disconnect(self) -> None:
        self._connected = False
        self._stop.set()
        if self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=1.0)

    def is_connected(self) -> bool:
        return self._connected

    def get_signal_strength(self) -> int | None:
        if self._connected:
            import random
            self._signal += random.uniform(-2, 2)
            self._signal = max(-90, min(-30, self._signal))
            return int(self._signal)
        return None

    def get_channel(self) -> int | None:
        return self._channel if self._connected else None

    def get_data_rate(self) -> float | None:
        if self._connected:
            import random
            if self._signal > -60:
                self._rate = min(10.0, self._rate + random.uniform(-0.5, 0.5))
            else:
                self._rate = max(0.1, self._rate + random.uniform(-1.0, 0.2))
            return round(self._rate, 1)
        return None

    def is_healthy(self) -> bool:
        return self._healthy

    def _monitor_loop(self) -> None:
        import random
        while not self._stop.wait(1.0):
            if self._connected:
                if random.random() < 0.001:
                    self._connected = False
                    break
