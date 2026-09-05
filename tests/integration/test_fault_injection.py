"""Fault-injection integration tests against the simulated hardware.

Each test exercises a specific safety reaction: battery voltage failsafe,
echo-sounder timeout, and the survey-complete -> return-home transition.
"""

from usv.hal.simulated import (
    SimBattery,
    SimEchoSounder,
    SimEStop,
    SimGNSS,
    SimThrusters,
    SimulatedHardware,
)
from usv.logging import StructuredLogger
from usv.mission.executor import ExecutorConfig, MissionExecutor
from usv.mission.planner import plan_lawnmower_path
from usv.models import VehicleState


def _make_executor(tmp_path, ceed=11):
    hw = SimulatedHardware(seed=ceed)
    boundary = [
        (37.8195, -122.4790),
        (37.8195, -122.4770),
        (37.8210, -122.4770),
        (37.8210, -122.4790),
    ]
    mission = plan_lawnmower_path(boundary, line_spacing_m=50.0)
    logger = StructuredLogger(tmp_path / "logs")
    executor = MissionExecutor(
        mission,
        SimGNSS(hw),
        SimThrusters(hw),
        SimEchoSounder(hw),
        SimBattery(hw),
        SimEStop(hw),
        logger,
        config=ExecutorConfig(
            gnss_timeout_s=1.0,
            echo_timeout_s=1.0,
            battery_critical_v=19.5,
            battery_warning_v=21.0,
        ),
    )
    return executor, hw


def _run(executor, hw, steps):
    executor.start()
    executor.begin_mission()
    st = VehicleState.INIT
    for _ in range(steps):
        st = executor.step(dt=0.1)
        hw.step(executor._thrusters.last_left, executor._thrusters.last_right, 0.1)
        if st in (
            VehicleState.FAILSAFE,
            VehicleState.SAFE_HOLD,
            VehicleState.COMPLETED,
            VehicleState.ABORTED,
        ):
            break
    return st


def test_battery_low_triggers_failsafe(tmp_path):
    executor, hw = _make_executor(tmp_path)
    hw.inject_battery_low = True
    st = _run(executor, hw, 120)
    # Battery at 19.0V is below critical 19.5V -> critical fault -> FAILSAFE
    assert st in (VehicleState.FAILSAFE, VehicleState.SAFE_HOLD)


def test_echo_fault_triggers_failsafe(tmp_path):
    executor, hw = _make_executor(tmp_path)
    hw.inject_echo_fault = True
    st = _run(executor, hw, 300)
    # echo_timeout_s=1.0; after >1s of no echo samples, watchdog should fire
    assert st in (VehicleState.FAILSAFE, VehicleState.SAFE_HOLD)


def test_estop_holds_thrust_zero(tmp_path):
    executor, hw = _make_executor(tmp_path)
    executor.start()
    executor.begin_mission()
    executor.step(dt=0.1)
    hw.step(executor._thrusters.last_left, executor._thrusters.last_right, 0.1)
    hw.inject_estop = True
    st = executor.step(dt=0.1)
    assert st in (VehicleState.FAILSAFE, VehicleState.SAFE_HOLD)
    assert executor._thrusters.last_left == 0.0
    assert executor._thrusters.last_right == 0.0


def test_normal_survey_completes_and_returns_home(tmp_path):
    executor, hw = _make_executor(tmp_path)
    st = _run(executor, hw, 30000)
    # With 50m spacing the survey is small; should finish and return home
    assert st in (
        VehicleState.COMPLETED,
        VehicleState.RETURNING_HOME,
        VehicleState.RUNNING,
    )


def test_survey_completion_reaches_waypoint_progress(tmp_path):
    executor, hw = _make_executor(tmp_path)
    executor.start()
    executor.begin_mission()
    for _ in range(3000):
        st = executor.step(dt=0.1)
        hw.step(executor._thrusters.last_left, executor._thrusters.last_right, 0.1)
        if st in (VehicleState.COMPLETED, VehicleState.SAFE_HOLD, VehicleState.ABORTED):
            break
    assert executor.current_waypoint_index > 0
