import pytest

from usv.models import VehicleState
from usv.safety.failsafe import FailsafeManager


def test_normal_startup_sequence():
    fm = FailsafeManager()
    fm.transition(VehicleState.SELF_TEST)
    fm.transition(VehicleState.READY)
    fm.transition(VehicleState.MISSION_LOADED)
    fm.transition(VehicleState.MISSION_VALIDATED)
    fm.transition(VehicleState.HOME_ACQUIRING)
    fm.transition(VehicleState.ARMED)
    fm.transition(VehicleState.RUNNING)
    assert fm.state == VehicleState.RUNNING


def test_mission_loaded_to_validated():
    fm = FailsafeManager()
    fm.transition(VehicleState.SELF_TEST)
    fm.transition(VehicleState.READY)
    fm.transition(VehicleState.MISSION_LOADED)
    fm.transition(VehicleState.MISSION_VALIDATED)
    assert fm.state == VehicleState.MISSION_VALIDATED


def test_cannot_jump_mission_loaded_to_home_without_validated():
    fm = FailsafeManager()
    fm.transition(VehicleState.SELF_TEST)
    fm.transition(VehicleState.READY)
    fm.transition(VehicleState.MISSION_LOADED)
    with pytest.raises(ValueError):
        fm.transition(VehicleState.ARMED)


def test_illegal_transition_raises():
    fm = FailsafeManager()
    # can't jump INIT -> RUNNING (must walk the lifecycle)
    with pytest.raises(ValueError):
        fm.transition(VehicleState.RUNNING)


def test_enter_failsafe_from_running():
    fm = FailsafeManager()
    fm.transition(VehicleState.SELF_TEST)
    fm.transition(VehicleState.READY)
    fm.transition(VehicleState.MISSION_LOADED)
    fm.transition(VehicleState.HOME_ACQUIRING)
    fm.transition(VehicleState.ARMED)
    fm.transition(VehicleState.RUNNING)
    fm.enter_failsafe("gnss", "fix lost")
    assert fm.state == VehicleState.FAILSAFE


def test_return_to_home_cycle():
    fm = FailsafeManager()
    for s in (
        VehicleState.SELF_TEST,
        VehicleState.READY,
        VehicleState.MISSION_LOADED,
        VehicleState.HOME_ACQUIRING,
        VehicleState.ARMED,
        VehicleState.RUNNING,
    ):
        fm.transition(s)
    fm.transition(VehicleState.RETURNING_HOME)
    fm.transition(VehicleState.SAFE_HOLD)
    fm.transition(VehicleState.RECOVERED)
    fm.transition(VehicleState.RUNNING)
    assert fm.state == VehicleState.RUNNING
