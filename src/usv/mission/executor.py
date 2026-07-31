"""Mission Executor: orchestrates the mission state machine.

Ties together HAL (via injected interfaces), control, safety, logging,
and diagnostics. Receives all dependencies through its constructor
(Dependency Injection) so it can run against real or simulated hardware
identically — this is the class exercised by integration tests.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional

from usv.control import PIDController, StateEstimator, differential_mix
from usv.diagnostics import HealthMonitor
from usv.hal.interfaces import (
    BatteryMonitorInterface,
    EchoSounderInterface,
    EStopInterface,
    GNSSInterface,
    ThrusterInterface,
)
from usv.gis.coords import haversine_m
from usv.logging import StructuredLogger
from usv.models import (
    DepthRecord,
    FaultSeverity,
    HealthStatus,
    Mission,
    MissionReport,
    SurveyStatistics,
    VehicleState,
)
from usv.safety.failsafe import FailsafeManager
from usv.safety.watchdog import Watchdog


@dataclass
class ExecutorConfig:
    heading_kp: float = 1.2
    heading_ki: float = 0.02
    heading_kd: float = 0.15
    loop_rate_hz: float = 10.0
    max_thrust_pct: float = 80.0
    waypoint_capture_radius_m: float = 1.5
    gnss_timeout_s: float = 5.0
    echo_timeout_s: float = 5.0


class MissionExecutor:
    def __init__(
        self,
        mission: Mission,
        gnss: GNSSInterface,
        thrusters: ThrusterInterface,
        echo_sounder: EchoSounderInterface,
        battery: BatteryMonitorInterface,
        estop: EStopInterface,
        logger: StructuredLogger,
        config: Optional[ExecutorConfig] = None,
    ):
        self.mission = mission
        self._gnss = gnss
        self._thrusters = thrusters
        self._echo = echo_sounder
        self._battery = battery
        self._estop = estop
        self._logger = logger
        self._config = config or ExecutorConfig()

        self._heading_pid = PIDController(
            kp=self._config.heading_kp,
            ki=self._config.heading_ki,
            kd=self._config.heading_kd,
        )
        self._estimator = StateEstimator()
        self._health = HealthMonitor()
        self._watchdog = Watchdog(
            {"gnss": self._config.gnss_timeout_s, "echo_sounder": self._config.echo_timeout_s}
        )
        self._failsafe = FailsafeManager(on_transition=self._on_state_transition)
        self._depth_log: List[DepthRecord] = []
        self._track_length_m = 0.0
        self._current_wp_index = 0
        self._last_pos: Optional[tuple] = None

    def _on_state_transition(self, old: VehicleState, new: VehicleState) -> None:
        self._logger.info(
            "mission", f"state transition {old.value} -> {new.value}", from_state=old.value, to_state=new.value
        )

    def _bearing_to(self, lat: float, lon: float, target_lat: float, target_lon: float) -> float:
        import math

        y = math.sin(math.radians(target_lon - lon)) * math.cos(math.radians(target_lat))
        x = math.cos(math.radians(lat)) * math.sin(math.radians(target_lat)) - math.sin(
            math.radians(lat)
        ) * math.cos(math.radians(target_lat)) * math.cos(math.radians(target_lon - lon))
        return math.degrees(math.atan2(y, x)) % 360.0

    def start(self) -> None:
        self._failsafe.transition(VehicleState.READY, reason="init complete")
        self._failsafe.transition(VehicleState.RUNNING, reason="mission start")
        self._logger.info("mission", "mission started", mission_id=self.mission.id)

    def step(self, dt: float) -> VehicleState:
        """Execute a single control-loop iteration. Returns the current state."""
        if self._estop.is_triggered():
            self._thrusters.stop()
            if self._failsafe.state in (VehicleState.RUNNING, VehicleState.DEGRADED):
                self._failsafe.enter_failsafe("estop", "E-stop triggered", fault_code="ESTOP")
            if self._failsafe.state == VehicleState.FAILSAFE:
                self._failsafe.transition(VehicleState.SAFE_HOLD, reason="thrust zeroed, estop active")
            return self._failsafe.state

        if self._failsafe.state not in (VehicleState.RUNNING, VehicleState.DEGRADED):
            return self._failsafe.state

        fix = self._gnss.read()
        if fix is not None:
            self._watchdog.heartbeat("gnss")
            self._health.record_ok("gnss")
        depth = self._echo.read()
        if depth is not None:
            self._watchdog.heartbeat("echo_sounder")
            self._health.record_ok("echo_sounder")
            self._depth_log.append(depth)

        faults = self._watchdog.check()
        self._health.apply_watchdog_faults(faults)
        if self._health.has_critical_fault():
            self._thrusters.stop()
            self._failsafe.enter_failsafe(
                "watchdog", f"{len(faults)} subsystem(s) timed out", fault_code="HEARTBEAT_TIMEOUT"
            )
            return self._failsafe.state

        if fix is None:
            # No fresh fix this tick but not yet timed out — hold last commands
            # is out of scope for v0.1; conservatively hold station.
            self._thrusters.stop()
            return self._failsafe.state

        pose = self._estimator.update(fix)

        if self._last_pos is not None:
            self._track_length_m += haversine_m(
                self._last_pos[0], self._last_pos[1], pose.lat, pose.lon
            )
        self._last_pos = (pose.lat, pose.lon)

        if self._current_wp_index >= len(self.mission.waypoints):
            self._thrusters.stop()
            self._failsafe.transition(VehicleState.COMPLETE, reason="all waypoints reached")
            return self._failsafe.state

        target = self.mission.waypoints[self._current_wp_index]
        dist_to_wp = haversine_m(pose.lat, pose.lon, target.lat, target.lon)
        if dist_to_wp <= self._config.waypoint_capture_radius_m:
            self._current_wp_index += 1
            self._heading_pid.reset()
            return self._failsafe.state

        target_bearing = self._bearing_to(pose.lat, pose.lon, target.lat, target.lon)
        heading_error = ((target_bearing - pose.heading_deg + 180) % 360) - 180
        turn_cmd = self._heading_pid.update(heading_error, dt)
        forward_cmd = self._config.max_thrust_pct
        left, right = differential_mix(forward_cmd, turn_cmd)
        self._thrusters.set_thrust(left, right)

        return self._failsafe.state

    def build_report(self, start_time: str, end_time: str) -> MissionReport:
        avg_depth = (
            sum(d.depth_m for d in self._depth_log) / len(self._depth_log)
            if self._depth_log
            else None
        )
        stats = SurveyStatistics(
            planned_area_m2=0.0,  # populated by GIS layer from survey_area polygon
            covered_area_m2=0.0,
            planned_track_length_m=0.0,
            actual_track_length_m=self._track_length_m,
            num_depth_samples=len(self._depth_log),
            avg_depth_m=avg_depth,
        )
        return MissionReport(
            mission_id=self.mission.id,
            start_time=start_time,
            end_time=end_time,
            statistics=stats,
            faults=[hs for hs in self._health.snapshot() if hs.status == "FAULT"],
            final_state=self._failsafe.state.value,
        )
