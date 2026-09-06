"""Unit tests for the INA226 register math (hal/ina226.py)."""

import pytest

from usv.hal.ina226 import (
    INA226_DEVICE_ID,
    REG_BUS_VOLTAGE,
    REG_CALIBRATION,
    REG_DEVICE_ID,
    calibration_word,
    config_word,
    current_lsb_a,
    raw_bus_voltage,
    raw_current,
    raw_power,
    raw_shunt_voltage,
    shunt_ohms_from_calibration,
    state_of_charge,
)


def test_config_word_masks_fields():
    word = config_word()
    assert 0x0000 <= word <= 0xFFFF
    # mode bits 2..0 must be continuous shunt+bus
    assert word & 0x0007 == 0x0007


def test_current_lsb_scales_with_max_expected():
    assert current_lsb_a(60.0) == pytest.approx(round(60.0 / 32767.0, 6))
    assert current_lsb_a(10000.0) > current_lsb_a(60.0)
    assert current_lsb_a(0) == 0.001


def test_calibration_word_roundtrips_shunt():
    lsb = current_lsb_a(60.0)
    cal = calibration_word(lsb, 0.002)
    assert cal > 0
    assert 0.0018 < shunt_ohms_from_calibration(cal, lsb) < 0.0022


def test_raw_bus_voltage_scaling():
    # 16.000 counts x 1.25 mV = 20.0 V
    assert raw_bus_voltage(16000) == pytest.approx(20.0)


def test_raw_shunt_voltage_is_signed():
    assert raw_shunt_voltage(0x0008) == pytest.approx(8 * 2.5e-6)
    assert raw_shunt_voltage(0xFFF8) == pytest.approx(-8 * 2.5e-6)


def test_raw_current_is_signed_signed_scaling():
    lsb = current_lsb_a(60.0)
    assert raw_current(0x8000, lsb) == pytest.approx(-32768 * lsb)
    assert raw_current(0x0001, lsb) == pytest.approx(lsb)


def test_raw_power_scales_by_25x_lsb():
    lsb = current_lsb_a(10.0)
    assert raw_power(100, lsb) == pytest.approx(100 * 25 * lsb)


def test_state_of_charge_linear_clamped():
    assert state_of_charge(21.0, 18.0, 25.2) == pytest.approx(
        (21.0 - 18.0) / (25.2 - 18.0) * 100.0
    )
    assert state_of_charge(10.0, 18.0, 25.2) == 0.0
    assert state_of_charge(40.0, 18.0, 25.2) == 100.0
    assert state_of_charge(20.0, 25.0, 25.0) is None


def test_device_id_constants_sane():
    assert INA226_DEVICE_ID == 0x27
    assert REG_BUS_VOLTAGE == 0x02
    assert REG_CALIBRATION == 0x05
    assert REG_DEVICE_ID == 0xFF
