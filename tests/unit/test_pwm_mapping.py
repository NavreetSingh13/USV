"""Unit tests for the servo-PWM thrust mapping math (hal/pwm.py)."""

import pytest

from usv.hal.pwm import thrust_pct_to_pulse_us, validate_endpoints

MIN, NEU, MAX = 1100, 1500, 1900


def test_neutral_maps_to_neutral_pulse():
    assert thrust_pct_to_pulse_us(0.0, MIN, NEU, MAX) == NEU


def test_full_forward_maps_to_max():
    assert thrust_pct_to_pulse_us(100.0, MIN, NEU, MAX) == MAX


def test_full_reverse_maps_to_min():
    assert thrust_pct_to_pulse_us(-100.0, MIN, NEU, MAX) == MIN


def test_half_forward_is_linear():
    assert thrust_pct_to_pulse_us(50.0, MIN, NEU, MAX) == 1700


def test_half_reverse_is_linear():
    assert thrust_pct_to_pulse_us(-50.0, MIN, NEU, MAX) == 1300


def test_invert_flips_endpoints():
    assert thrust_pct_to_pulse_us(100.0, MIN, NEU, MAX, invert=True) == MIN
    assert thrust_pct_to_pulse_us(-100.0, MIN, NEU, MAX, invert=True) == MAX
    assert thrust_pct_to_pulse_us(0.0, MIN, NEU, MAX, invert=True) == NEU


def test_pct_clamped_to_plus_minus_100():
    assert thrust_pct_to_pulse_us(150.0, MIN, NEU, MAX) == MAX
    assert thrust_pct_to_pulse_us(-150.0, MIN, NEU, MAX) == MIN


def test_endpoints_validation_requires_ordered_values():
    validate_endpoints(1100, 1500, 1900)  # valid -> no raise
    with pytest.raises(ValueError):
        validate_endpoints(1500, 1500, 1900)
    with pytest.raises(ValueError):
        validate_endpoints(2000, 1500, 1900)
    with pytest.raises(ValueError):
        validate_endpoints(1100, 1500, 900)


def test_neutral_not_centered_still_maps_neutral_pulse():
    # Asymmetric endpoints: pct 0 must always land exactly on neutral_pulse_us.
    assert thrust_pct_to_pulse_us(0.0, 950, 1450, 2000) == 1450
