"""Pure register-level math for the TI INA226 power/current monitor.

The INA226 (and its INA230/INA226-style siblings) exposes a standard register
map over I2C. This module implements only the *arithmetic* — scaling factors,
calibration word, config word, and raw-to-SI conversions — so it is fully
unit-testable on any platform. The I2C transport lives in
``usv.hal.real.ina226_battery``.

Reference scaling per the INA226 datasheet:
- BUS_VOLTAGE lsb  = 1.25 mV
- SHUNT_VOLTAGE lsb = 2.5 uV
- POWER lsb = 25 x CURRENT_LSB
- CURRENT_LSB = 0.00512 / (CALIBRATION x SHUNT_OHMS)
"""

from __future__ import annotations

# Register map
REG_CONFIG = 0x00
REG_SHUNT_VOLTAGE = 0x01
REG_BUS_VOLTAGE = 0x02
REG_POWER = 0x03
REG_CURRENT = 0x04
REG_CALIBRATION = 0x05
REG_MASK_ENABLE = 0x06
REG_ALERT_LIMIT = 0x07
REG_MANUFACTURER_ID = 0xFE
REG_DEVICE_ID = 0xFF

BUS_VOLTAGE_LSB_V = 0.00125
SHUNT_VOLTAGE_LSB_V = 0.0000025

# Device ID reported by the INA226 (lower byte of DEVICE_ID_REGISTER).
# 0x8927 -> bytes 0x27 low. Verifying this is a good pre-flight sanity check.
INA226_DEVICE_ID = 0x27

# Default (continuous) operating configuration embedded in the config word.
AVERAGING_1 = 0x0000
VBUS_CONV_140US = 0x0000

_MODE_CONTINUOUS_SHUNT_BUS = 0x0007  # mode bits: continuous, shunt+bus


def config_word(
    averaging: int = AVERAGING_1,
    vbus_conv: int = VBUS_CONV_140US,
    mode: int = _MODE_CONTINUOUS_SHUNT_BUS,
) -> int:
    """Build the CONFIG register word (16-bit)."""
    return (averaging & 0x0E00) | (vbus_conv & 0x01C0) | (mode & 0x0007)


def current_lsb_a(max_expected_a: float) -> float:
    """Smallest current LSB that resolves ``max_expected_a`` in 15 bits.

    The INA226 represents current as a signed 16-bit value; selecting the
    LSB from the maximum expected current maximizes resolution while avoiding
    overflow.
    """
    if max_expected_a <= 0:
        return 0.001
    lsb = max_expected_a / 32767.0
    return max(0.0000001, round(lsb, 6))


def calibration_word(current_lsb: float, shunt_ohms: float) -> int:
    """Compute the CALIBRATION register value for a given current LSB + shunt."""
    if current_lsb <= 0 or shunt_ohms <= 0:
        return 0
    cal = 0.00512 / (current_lsb * shunt_ohms)
    return round(cal)


def _to_signed(raw: int) -> int:
    if raw >= 0x8000:
        return raw - 0x10000
    return raw


def raw_bus_voltage(raw: int) -> float:
    """BUS_VOLTAGE register word -> volts."""
    # The bus register is effectively unsigned in normal use; guard negative.
    return max(0.0, raw) * BUS_VOLTAGE_LSB_V


def raw_shunt_voltage(raw: int) -> float:
    """SHUNT_VOLTAGE register word -> volts (signed)."""
    return _to_signed(raw) * SHUNT_VOLTAGE_LSB_V


def raw_current(raw: int, current_lsb: float) -> float:
    """CURRENT register word (signed) -> amps."""
    return _to_signed(raw) * current_lsb


def raw_power(raw: int, current_lsb: float) -> float:
    """POWER register word -> watts.``"""
    return max(0, raw) * (25.0 * current_lsb)


def shunt_ohms_from_calibration(cal: int, current_lsb: float) -> float:
    """Inverse of :func:`calibration_word` (used by tests / validation)."""
    if cal <= 0 or current_lsb <= 0:
        return 0.0
    return 0.00512 / (cal * current_lsb)


def state_of_charge(voltage: float, v_min: float, v_max: float) -> float | None:
    """Linear state-of-charge estimate from cell stack voltage.

    This is an approximation (load-current compensation is absent). Returns
    None when the range is degenerate.
    """
    if v_max <= v_min:
        return None
    pct = (voltage - v_min) / (v_max - v_min) * 100.0
    return max(0.0, min(100.0, pct))
