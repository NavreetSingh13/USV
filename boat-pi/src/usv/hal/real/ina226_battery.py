"""Real battery monitor driver: TI INA226 over I2C.

Implements ``BatteryMonitorInterface`` on top of an INA226 (or INA226-style
power monitor). The I2C transport is injected, so all scaling/calibration
logic is unit-testable without hardware.

Assumptions that MUST be bench-validated (``TODO(HARDWARE_VALIDATION)``):

- the fitted part is register- and scaling-compatible with the INA226;
- ``config.battery.i2c_address`` is the part's address on ``i2c_bus``;
- ``config.battery.shunt_resistance_ohm`` matches the physical shunt used
  (voltage/current/power readings scale linearly with this value);
- ``config.battery`` min/max voltages match the actual battery chemistry.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timezone

from usv.config.schema import BatteryConfig
from usv.hal import ina226
from usv.hal.interfaces import BatteryMonitorInterface
from usv.hal.ports import I2CBus


def _default_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class INA226Battery(BatteryMonitorInterface):
    """INA226 power monitor implementing BatteryMonitorInterface."""

    def __init__(
        self,
        config: BatteryConfig,
        bus: I2CBus,
        now_fn: Callable[[], str] = _default_now,
    ):
        self._config = config
        self._bus = bus
        self._now_fn = now_fn
        self._addr = config.i2c_address
        self._current_lsb_a = ina226.current_lsb_a(config.max_expected_current_a)
        self._cal = ina226.calibration_word(
            self._current_lsb_a, config.shunt_resistance_ohm
        )
        self._calibrated = False
        self._device_id_ok: bool | None = None
        self._healthy = True
        self._last_ts = self._now_fn()
        # I2C transactions are not thread-safe on the underlying bus; the
        # mission loop, UI and CSV/telemetry readers can all query the battery,
        # so serialize every register access (RLock: read_percent() nests
        # read_voltage()).
        self._lock = threading.RLock()

    # -- I2C helpers ----------------------------------------------------------
    def _configure(self) -> None:
        """Write CONFIG + CALIBRATION once; then verify the device ID."""
        with self._lock:
            self._bus.write_u16(self._addr, ina226.REG_CONFIG, ina226.config_word())
            self._bus.write_u16(self._addr, ina226.REG_CALIBRATION, self._cal)
            self._calibrated = True
            try:
                device = self._bus.read_u16(self._addr, ina226.REG_DEVICE_ID)
                self._device_id_ok = (device & 0xFF) == ina226.INA226_DEVICE_ID
            except Exception:  # noqa: BLE001 — device id is advisory
                self._device_id_ok = False

    def _read(self, register: int) -> int:
        with self._lock:
            if not self._calibrated:
                self._configure()
            return self._bus.read_u16(self._addr, register)

    def _snap(self) -> None:
        self._last_ts = self._now_fn()

    # -- BatteryMonitorInterface ---------------------------------------------
    def read_voltage(self) -> float:
        try:
            raw = self._read(ina226.REG_BUS_VOLTAGE)
            self._healthy = True
        except Exception:  # noqa: BLE001 — mark unhealthy, keep vehicle safe
            self._healthy = False
            return 0.0
        self._snap()
        return ina226.raw_bus_voltage(raw)

    def read_current(self) -> float:
        try:
            raw = self._read(ina226.REG_CURRENT)
            self._healthy = True
        except Exception:  # noqa: BLE001 — mark unhealthy, keep vehicle safe
            self._healthy = False
            return 0.0
        self._snap()
        return ina226.raw_current(raw, self._current_lsb_a)

    def read_power(self) -> float:
        try:
            raw = self._read(ina226.REG_POWER)
            self._healthy = True
        except Exception:  # noqa: BLE001 — mark unhealthy, keep vehicle safe
            self._healthy = False
            return 0.0
        self._snap()
        return ina226.raw_power(raw, self._current_lsb_a)

    def read_percent(self) -> float | None:
        return ina226.state_of_charge(
            self.read_voltage(),
            self._config.voltage_min_v,
            self._config.voltage_max_v,
        )

    def read_temperature(self) -> float | None:
        # INA226 has no on-chip temperature sensor.
        return None

    def is_healthy(self) -> bool:
        return self._healthy and not (self._device_id_ok is False)

    def timestamp(self) -> str:
        return self._last_ts
