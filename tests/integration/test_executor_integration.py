from usv.hal.simulated import (
    SimulatedHardware, SimGNSS, SimThrusters, SimEchoSounder, SimBattery, SimEStop,
)
from usv.mission.planner import plan_lawnmower_path
from usv.mission.executor import MissionExecutor, ExecutorConfig
from usv.models import VehicleState
from usv.logging import StructuredLogger


def _make_executor(tmp_path, hw=None):
    hw = hw or SimulatedHardware()
    boundary = [
        (37.8195, -122.4790), (37.8195, -122.4770),
        (37.8210, -122.4770), (37.8210, -122.4790),
    ]
    mission = plan_lawnmower_path(boundary, line_spacing_m=20.0)
    logger = StructuredLogger(tmp_path / "logs")
    executor = MissionExecutor(
        mission, SimGNSS(hw), SimThrusters(hw), SimEchoSounder(hw),
        SimBattery(hw), SimEStop(hw), logger,
        config=ExecutorConfig(gnss_timeout_s=1.0, echo_timeout_s=1.0),
    )
    return executor, hw


def test_mission_runs_and_progresses(tmp_path):
    executor, hw = _make_executor(tmp_path)
    executor.start()
    assert executor._failsafe.state == VehicleState.RUNNING

    dt = 0.1
    for _ in range(400):
        state = executor.step(dt=dt)
        # SimulatedHardware only moves when explicitly stepped with the last
        # commanded thrust — driving that is the simulation loop's job, just
        # like a real vehicle's physics respond to PWM independently of the
        # control software's own tick.
        thrusters = executor._thrusters
        hw.step(thrusters.last_left, thrusters.last_right, dt)
        if state in (VehicleState.COMPLETE, VehicleState.SAFE_HOLD, VehicleState.ABORTED):
            break

    assert state in (VehicleState.RUNNING, VehicleState.COMPLETE, VehicleState.DEGRADED)
    assert executor._current_wp_index > 0 or state == VehicleState.COMPLETE


def test_estop_forces_safe_hold(tmp_path):
    executor, hw = _make_executor(tmp_path)
    executor.start()
    hw.inject_estop = True
    state = executor.step(dt=0.1)
    assert state in (VehicleState.FAILSAFE, VehicleState.SAFE_HOLD)


def test_gnss_fault_triggers_failsafe(tmp_path):
    executor, hw = _make_executor(tmp_path)
    executor.start()
    hw.inject_gnss_fault = True
    state = None
    for _ in range(30):
        state = executor.step(dt=0.1)
        if state == VehicleState.FAILSAFE:
            break
    assert state == VehicleState.FAILSAFE
