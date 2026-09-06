"""Navigation + PID control-chain integration tests (simulated HAL).

These prove the real-hardware control chain end to end on simulated sensors:

  1. The bearing error sign convention: positive = turn right (clockwise).
  2. A waypoint to the EAST of a north-heading boat commands a RIGHT
     differential thrust (right ESC > left), so the boat turns clockwise.
  3. A waypoint to the WEST commands a LEFT differential thrust.
  4. The full loop (bearing error -> heading PID -> differential mixer ->
     simulated kinematics -> GNSS readback) drives the boat to physically
     capture the waypoint within the configured radius — the exact software
     the real 50A bidirectional ESCs and T60 thrusters receive.
"""

import pytest

from usv.control import PIDController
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
from usv.models import Mission, SurveyArea, Waypoint
from usv.navigation.geometry import bearing_deg, heading_error_deg


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _make_executor(hw: SimulatedHardware, waypoints: list[Waypoint], tmp_path, **kw):
    mission = Mission(
        id="nav-test",
        name="navigation control test",
        survey_area=SurveyArea(
            polygon=[
                [hw.lat - 0.005, hw.lon - 0.005],
                [hw.lat - 0.005, hw.lon + 0.005],
                [hw.lat + 0.005, hw.lon + 0.005],
                [hw.lat + 0.005, hw.lon - 0.005],
            ]
        ),
        waypoints=waypoints,
    )
    config = ExecutorConfig(waypoint_capture_radius_m=1.5, **kw)
    executor = MissionExecutor(
        mission,
        SimGNSS(hw),
        SimThrusters(hw),
        SimEchoSounder(hw),
        SimBattery(hw),
        SimEStop(hw),
        StructuredLogger(tmp_path / "logs"),
        config=config,
    )
    return executor


def _east_waypoint(hw: SimulatedHardware) -> Waypoint:
    # ~9 m to the east at 37.8 N (0.0001 deg lon):
    return Waypoint(lat=hw.lat, lon=hw.lon + 0.0001, index=0)


def _west_waypoint(hw: SimulatedHardware) -> Waypoint:
    return Waypoint(lat=hw.lat, lon=hw.lon - 0.0001, index=0)


# --------------------------------------------------------------------------- #
# unit checks of the sign conventions feeding the real ESC outputs
# --------------------------------------------------------------------------- #
def test_heading_error_positive_means_turn_right():
    assert heading_error_deg(0.0, 90.0) == pytest.approx(90.0)
    assert heading_error_deg(90.0, 0.0) == pytest.approx(-90.0)
    assert heading_error_deg(270.0, 10.0) == pytest.approx(100.0)
    assert heading_error_deg(350.0, 5.0) == pytest.approx(15.0)


def test_heading_pid_proportional_core():
    pid = PIDController(kp=1.2, ki=0.02, kd=0.15, output_min=-60, output_max=60)
    # kd contribution is 0 on the very first update: output = kp*error + ki*(err*dt)
    expected = 45.0 * 1.2 + 45.0 * 0.1 * 0.02
    assert pid.update(45.0, dt=0.1) == pytest.approx(expected)


def test_heading_pid_saturates_at_max_turn_authority():
    pid = PIDController(kp=1.2, ki=0.02, kd=0.15, output_min=-60, output_max=60)
    assert pid.update(90.0, dt=0.1) == 60.0  # hard turn, clamped to max_turn_pct


# --------------------------------------------------------------------------- #
# end-to-end control chain on the simulated vehicle
# --------------------------------------------------------------------------- #
def test_east_waypoint_commands_right_differential_turn(tmp_path):
    hw = SimulatedHardware(seed=3)
    hw.heading_deg = 0.0
    executor = _make_executor(hw, [_east_waypoint(hw)], tmp_path)
    executor.start()
    executor.begin_mission()
    executor.step(dt=0.1)
    # Positive bearing error -> positive turn command -> right ESC stronger:
    assert executor._thrusters.last_right > executor._thrusters.last_left
    # And the simulated boat actually turns clockwise (toward the east):
    hw.step(executor._thrusters.last_left, executor._thrusters.last_right, 0.1)
    assert 0.0 < hw.heading_deg < 90.0


def test_west_waypoint_commands_left_differential_turn(tmp_path):
    hw = SimulatedHardware(seed=5)
    hw.heading_deg = 0.0
    executor = _make_executor(hw, [_west_waypoint(hw)], tmp_path)
    executor.start()
    executor.begin_mission()
    executor.step(dt=0.1)
    # Bearing 270 -> heading_error -90 -> left ESC stronger:
    assert executor._thrusters.last_left > executor._thrusters.last_right


def test_boat_navigates_to_and_captures_east_waypoint(tmp_path):
    hw = SimulatedHardware(seed=7)
    hw.heading_deg = 0.0
    waypoint = _east_waypoint(hw)
    executor = _make_executor(hw, [waypoint], tmp_path)
    executor.start()
    executor.begin_mission()
    reached = False
    for _ in range(400):
        executor.step(dt=0.1)
        hw.step(executor._thrusters.last_left, executor._thrusters.last_right, 0.1)
        if executor.current_waypoint_index >= 1:
            reached = True
            break

    assert reached, "the boat never captured the waypoint"
    # No watchdog faults tripped during navigation (GNSS/echo stayed fresh);
    # the capture is a real navigation result, not a safety hold.
    assert executor._watchdog.check() == []
    # The boat finished facing roughly the direction of the waypoint.
    final_bearing = bearing_deg(hw.lat, hw.lon, waypoint.lat, waypoint.lon)
    assert abs(heading_error_deg(hw.heading_deg, final_bearing)) < 45.0
