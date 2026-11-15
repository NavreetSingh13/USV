"""Tests for the ground-station config, with an emphasis on discovery.

``boat_host: auto`` is what lets an operator connect without reading a DHCP
lease off a monitor. The validation rules therefore have two jobs: accept
every legitimate way of naming a peer, and reject a typo at startup rather
than turning it into a silent DNS timeout at sea.
"""

from __future__ import annotations

import pytest
from gs.config import GSConfig, GSConfigError


def _cfg(**over) -> GSConfig:
    values = {
        "boat_host": "auto",
        "bind_ip": "0.0.0.0",
        "telemetry_port": 14550,
        "command_port": 14551,
        "file_port": 14552,
        "video_port": 14560,
    }
    values.update(over)
    return GSConfig(**values)


# --------------------------------------------------------------------------- #
# Peer addressing
# --------------------------------------------------------------------------- #


def test_auto_is_the_default_and_valid():
    cfg = GSConfig()
    assert cfg.boat_host == "auto"
    cfg.validate()


@pytest.mark.parametrize(
    "host",
    [
        "auto",
        "AUTO",
        "broadcast",
        "127.0.0.1",
        "192.168.1.42",
        "usv-boat.local",
        "boat-pi",
        "boat.example.org",
    ],
)
def test_legitimate_peer_names_are_accepted(host):
    _cfg(boat_host=host).validate()


@pytest.mark.parametrize(
    "host",
    [
        "",
        "   ",
        "0.0.0.0",
        "not a host!",
        "usv_boat.local",
        "-leading-hyphen.local",
        "::1",
        "2001:db8::1",
    ],
)
def test_bad_peer_names_are_rejected_with_a_useful_message(host):
    with pytest.raises(GSConfigError) as excinfo:
        _cfg(boat_host=host).validate()
    assert "boat_host" in str(excinfo.value)


def test_unspecified_address_points_the_operator_at_auto():
    """A bare 0.0.0.0 is the most likely confusion with bind_ip, so the error
    has to name the alternative rather than merely reject the value."""
    with pytest.raises(GSConfigError) as excinfo:
        _cfg(boat_host="0.0.0.0").validate()
    assert "auto" in str(excinfo.value)


def test_halow_mode_validates_the_halow_peer_instead():
    cfg = _cfg(halow_mode=True, boat_host_halow="usv-boat.local")
    cfg.validate()

    with pytest.raises(GSConfigError) as excinfo:
        _cfg(halow_mode=True, boat_host_halow="not a host!").validate()
    assert "boat_host_halow" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# Manual-control limits
# --------------------------------------------------------------------------- #


def test_manual_defaults_are_bounded():
    cfg = GSConfig()
    assert 0 < cfg.manual_max_throttle_pct <= 100
    assert 0 < cfg.manual_max_steering_pct <= 100
    assert 1 <= cfg.manual_send_hz <= 50


@pytest.mark.parametrize(
    "field,value",
    [
        ("manual_max_throttle_pct", 0.0),
        ("manual_max_throttle_pct", 100.1),
        ("manual_max_steering_pct", 0.0),
        ("manual_max_steering_pct", 101.0),
        ("manual_send_hz", 0.5),
        ("manual_send_hz", 51.0),
    ],
)
def test_invalid_manual_limits_are_rejected(field, value):
    with pytest.raises(GSConfigError) as excinfo:
        _cfg(**{field: value}).validate()
    assert field in str(excinfo.value)


def test_manual_control_is_never_on_the_critical_retry_list():
    """A stale throttle setpoint must not be replayed because its ACK was
    lost. MANUAL/AUTO are fine; MANUAL_CONTROL is not."""
    critical = GSConfig().critical_commands
    assert "MANUAL" in critical
    assert "AUTO" in critical
    assert "MANUAL_CONTROL" not in critical
