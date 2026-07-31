import pytest
from usv.safety.failsafe import FailsafeManager
from usv.models import VehicleState


def test_normal_startup_sequence():
    fm = FailsafeManager()
    fm.transition(VehicleState.READY)
    fm.transition(VehicleState.RUNNING)
    assert fm.state == VehicleState.RUNNING


def test_illegal_transition_raises():
    fm = FailsafeManager()
    with pytest.raises(ValueError):
        fm.transition(VehicleState.RUNNING)  # can't skip READY


def test_enter_failsafe_from_running():
    fm = FailsafeManager()
    fm.transition(VehicleState.READY)
    fm.transition(VehicleState.RUNNING)
    fm.enter_failsafe("gnss", "fix lost")
    assert fm.state == VehicleState.FAILSAFE
