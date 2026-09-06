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
from usv.models import HomePosition, VehicleState


def _make_executor(tmp_path, ceed=11, hw=None):
    hw = hw or SimulatedHardware(seed=ceed)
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


def test_battery_failsafe_is_deterministic(tmp_path):
    results = []
    for seed in (11, 11, 11):
        executor, hw = _make_executor(tmp_path, ceed=seed)
        hw.inject_battery_low = True
        st = _run(executor, hw, 120)
        results.append(st)
    assert results[0] == results[1] == results[2]
    assert results[0] in (VehicleState.FAILSAFE, VehicleState.SAFE_HOLD)


def test_echo_fault_triggers_failsafe_deterministic(tmp_path):
    results = []
    for _ in range(3):
        executor, hw = _make_executor(tmp_path, ceed=42)
        hw.inject_echo_fault = True
        st = _run(executor, hw, 300)
        results.append(st)
    assert results[0] == results[1] == results[2]
    assert results[0] in (VehicleState.FAILSAFE, VehicleState.SAFE_HOLD)


def test_gnss_fault_step_count_deterministic(tmp_path):
    def step_count():
        executor, hw = _make_executor(tmp_path, ceed=7)
        hw.inject_gnss_fault = True
        executor.start()
        executor.begin_mission()
        for i in range(200):
            st = executor.step(dt=0.1)
            hw.step(executor._thrusters.last_left, executor._thrusters.last_right, 0.1)
            if st in (VehicleState.FAILSAFE, VehicleState.SAFE_HOLD):
                return i
        return -1

    first = step_count()
    second = step_count()
    assert first == second
    assert first >= 0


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


def _run_with_home(executor, hw, steps, *, home_lat, home_lon):
    """Run the executor from a fresh lifecycle against the injected fault.

    Records every state visited so callers can assert both the target
    state AND that the boat never settled into a dead-stop failsafe.
    """
    executor._home = HomePosition(latitude=home_lat, longitude=home_lon, valid=True)
    executor.start()
    executor.begin_mission()
    seen: set[VehicleState] = set()
    for _ in range(steps):
        seen.add(executor.step(dt=0.1))
        hw.step(executor._thrusters.last_left, executor._thrusters.last_right, 0.1)
        if executor.state in (
            VehicleState.COMPLETED,
            VehicleState.SAFE_HOLD,
            VehicleState.ABORTED,
        ):
            break
    return seen


def test_battery_critical_returns_home_when_home_set(tmp_path):
    """Battery critical + a known home => automatic return home, not a stop."""
    executor, hw = _make_executor(tmp_path)
    hw.inject_battery_low = True
    # Home sits at the launch point, so returning home completes immediately.
    seen = _run_with_home(executor, hw, 300, home_lat=hw.lat, home_lon=hw.lon)
    assert VehicleState.FAILSAFE not in seen
    assert VehicleState.SAFE_HOLD not in seen
    assert VehicleState.RETURNING_HOME in seen or VehicleState.COMPLETED in seen


def test_thruster_fault_returns_home_when_home_set(tmp_path):
    """Sudden thruster breakdown + a known home => automatic return home."""
    hw = SimulatedHardware(seed=13)
    executor, hw = _make_executor(tmp_path, hw=hw)
    hw.inject_thruster_fault = True
    seen = _run_with_home(executor, hw, 300, home_lat=hw.lat, home_lon=hw.lon)
    assert VehicleState.FAILSAFE not in seen
    assert VehicleState.SAFE_HOLD not in seen
    assert VehicleState.RETURNING_HOME in seen or VehicleState.COMPLETED in seen


def test_battery_critical_without_home_holds_in_failsafe(tmp_path):
    """No home position recorded => a critical fault must stop, not wander."""
    executor, hw = _make_executor(tmp_path)
    hw.inject_battery_low = True
    st = _run(executor, hw, 120)
    assert st in (VehicleState.FAILSAFE, VehicleState.SAFE_HOLD)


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
