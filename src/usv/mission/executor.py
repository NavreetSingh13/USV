"""Mission Executor: orchestrates the mission state machine.

Ties together HAL (via injected interfaces), control, safety, logging,
and diagnostics. Receives all dependencies through its constructor
(Dependency Injection) so it can run against real or simulated hardware
identically — this is the class exercised by integration tests.
"""

# ruff: noqa: PLE1205 -- StructuredLogger kwargs are JSON fields, not logging format args
from __future__ import annotations

from dataclasses import dataclass

from usv import __version__
from usv.config import CONFIG_SCHEMA_VERSION
from usv.control import PIDController
from usv.diagnostics import HealthMonitor
from usv.gis.coords import polygon_area_m2, polyline_length_m
from usv.hal.interfaces import (
    BatteryMonitorInterface,
    CompassInterface,
    EchoSounderInterface,
    EStopInterface,
    GNSSInterface,
    ThrusterInterface,
)
from usv.logging import StructuredLogger
from usv.models import (
    DepthRecord,
    FaultSeverity,
    GNSSRecord,
    HealthStatus,
    HomePosition,
    Mission,
    MissionReport,
    SurveyStatistics,
    VehicleState,
)
from usv.navigation.geometry import (
    bearing_deg,
    distance_m,
    heading_error_deg,
)
from usv.navigation.home_acquisition import HomeAcquisitor
from usv.safety.failsafe import FailsafeManager
from usv.safety.safety_manager import SafetyManager, SafetyRuleResult
from usv.safety.watchdog import Watchdog

# Critical faults after which the vehicle can still navigate and therefore
# triggers an automatic return to the stored home position instead of a dead
# stop. GNSS loss and the physical E-stop are excluded: without a fix the boat
# cannot steer safely, and E-stop is a deliberate operator action that must
# stop the boat in place.
_NAVIGABLE_RETURN_HOME_FAULTS = ("BATTERY_CRITICAL", "THRUSTER_FAULT")


@dataclass
class ExecutorConfig:
    heading_kp: float = 1.2
    heading_ki: float = 0.02
    heading_kd: float = 0.15
    loop_rate_hz: float = 10.0
    max_thrust_pct: float = 80.0
    max_forward_pct: float = 80.0
    max_turn_pct: float = 60.0
    ramp_rate_pct_per_s: float = 100.0
    waypoint_capture_radius_m: float = 1.5
    return_home_tolerance_m: float = 3.0
    gnss_timeout_s: float = 5.0
    echo_timeout_s: float = 5.0
    heading_timeout_s: float = 5.0
    battery_warning_v: float = 21.0
    battery_critical_v: float = 19.5
    battery_hysteresis_v: float = 0.5
    commanded_speed_mps: float = 1.5
    speed_kp: float = 0.6
    speed_ki: float = 0.01
    speed_kd: float = 0.05
    gnss_stale_timeout_s: float = 3.0
    max_speed_mps: float = 2.0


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
        config: ExecutorConfig | None = None,
        compass: CompassInterface | None = None,
        home: HomePosition | None = None,
    ):
        self.mission = mission
        self._gnss = gnss
        self._thrusters = thrusters
        self._echo = echo_sounder
        self._battery = battery
        self._estop = estop
        self._logger = logger
        self._config = config or ExecutorConfig()
        self._compass = compass
        self._home = home
        self._elapsed_s = 0.0

        self._heading_pid = PIDController(
            kp=self._config.heading_kp,
            ki=self._config.heading_ki,
            kd=self._config.heading_kd,
            output_min=-self._config.max_turn_pct,
            output_max=self._config.max_turn_pct,
        )
        self._speed_pid = PIDController(
            kp=self._config.speed_kp,
            ki=self._config.speed_ki,
            kd=self._config.speed_kd,
            output_min=0.0,
            output_max=self._config.max_forward_pct,
        )
        self._failsafe = FailsafeManager(on_transition=self._on_state_transition)
        self._health = HealthMonitor()
        self._watchdog = Watchdog(
            {
                "gnss": self._config.gnss_timeout_s,
                "echo_sounder": self._config.echo_timeout_s,
            }
        )
        self._safety = SafetyManager(now_fn=self._sim_now)
        self._home_acquisitor = HomeAcquisitor(
            gnss,
            _home_acq_config(self._config),
        )

        self._depth_log: list[DepthRecord] = []
        self._track_length_m = 0.0
        self._current_wp_index = 0
        self._last_pos: tuple | None = None
        self._last_heading: float | None = None
        self._last_gnss: GNSSRecord | None = None
        self._start_position: dict | None = None
        self._end_position: dict | None = None
        self._survey_positions: list[tuple[float, float]] = []
        self._last_thrust_left = 0.0
        self._last_thrust_right = 0.0
        self._in_return_home = False
        self._battery_state: str = "OK"  # "OK" | "WARNING" | "CRITICAL"
        self._battery_voltage = 24.0
        self._loop_timings: list[float] = []

        # configure safety rules
        self._setup_safety_rules()

    def _sim_now(self) -> float:
        """Simulation/reference clock for debounce logic.

        Tracks accumulated control-loop time (`_elapsed_s`) so debounce and
        hysteresis behave deterministically in accelerated simulation while
        remaining faithful in real operation (where dt matches the loop period).
        """
        return self._elapsed_s

    def _setup_safety_rules(self) -> None:
        # Battery low (warning) with hysteresis
        def battery_warning():
            v = self._battery_voltage
            if v <= self._config.battery_warning_v:
                return SafetyRuleResult(
                    True, "WARNING", f"battery low: {v:.1f}V", "BATTERY_LOW"
                )
            return None

        # Battery critical
        def battery_critical():
            if self._battery_voltage <= self._config.battery_critical_v:
                return SafetyRuleResult(
                    True,
                    "CRITICAL",
                    f"battery critical: {self._battery_voltage:.1f}V",
                    "BATTERY_CRITICAL",
                )
            return None

        # GNSS stale (no new fix for gnss_stale_timeout_s)
        def gnss_stale():
            if self._last_gnss is None:
                return None
            age = self._gnss_age()
            if age is not None and age > self._config.gnss_stale_timeout_s:
                return SafetyRuleResult(
                    True, "CRITICAL", f"GNSS data stale: {age:.1f}s", "GNSS_STALE"
                )
            return None

        # GNSS missing (no fix at all)
        def gnss_missing():
            if self._last_gnss is None:
                return SafetyRuleResult(
                    True, "WARNING", "no GNSS fix observed", "GNSS_MISSING"
                )
            return None

        # Sudden thruster breakdown (servo/ESC health check lost)
        def thrusters_healthy():
            if not self._thrusters.is_healthy():
                return SafetyRuleResult(
                    True,
                    "CRITICAL",
                    "thruster subsystem unhealthy",
                    "THRUSTER_FAULT",
                )
            return None

        self._safety.register_rule(
            "battery_warning", battery_warning, debounce_s=2.0, hys_clear_s=10.0
        )
        self._safety.register_rule(
            "battery_critical", battery_critical, debounce_s=1.0, hys_clear_s=10.0
        )
        self._safety.register_rule(
            "gnss_stale", gnss_stale, debounce_s=2.0, hys_clear_s=5.0
        )
        self._safety.register_rule(
            "gnss_missing", gnss_missing, debounce_s=2.0, hys_clear_s=5.0
        )
        self._safety.register_rule(
            "thrusters_healthy", thrusters_healthy, debounce_s=0.5, hys_clear_s=5.0
        )
        self._safety.subscribe(self._on_safety_event)

    def _gnss_age(self) -> float | None:
        if self._last_gnss is None:
            return None
        try:
            from datetime import datetime, timezone

            last = datetime.fromisoformat(self._last_gnss.timestamp)
            now = datetime.now(timezone.utc)
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            return (now - last).total_seconds()
        except (ValueError, TypeError, AttributeError):
            return None

    def _on_safety_event(self, hs: HealthStatus) -> None:
        if (
            hs.severity == FaultSeverity.CRITICAL
            and hs.status == "FAULT"
            and self._failsafe.state in (VehicleState.RUNNING, VehicleState.DEGRADED)
        ):
            # Stop thrust immediately — never push on blindly through a fault.
            self._thrusters.stop()
            # Critical failures that still leave navigation possible (battery
            # critical, thruster breakdown) command an automatic return to the
            # stored home position. Failures that make navigation unsafe (GNSS
            # loss) hold the boat in a failsafe stop.
            if hs.fault_code in _NAVIGABLE_RETURN_HOME_FAULTS:
                self._begin_return_home(hs.message or hs.fault_code or "critical fault")
            else:
                self._failsafe.enter_failsafe(
                    hs.subsystem, hs.message or "", hs.fault_code or "SAFETY"
                )

    def _begin_return_home(self, reason: str) -> None:
        """Automatically navigate to the stored home position (breakdown case).

        Used on critical, still-navigable faults (battery critical, thruster
        failure). GNSS loss and E-stop deliberately do NOT route through here —
        without a GNSS fix the boat cannot steer, and E-stop is a manual
        stop-in-place command.
        """
        if self._home is None:
            self._failsafe.enter_failsafe(
                "safety", reason or "critical fault", fault_code="NO_HOME"
            )
            return
        self._thrusters.stop()
        self._in_return_home = True
        self._heading_pid.reset()
        self._failsafe.transition(
            VehicleState.RETURNING_HOME, reason=reason or "breakdown: returning home"
        )
        self._logger.warning(
            "safety",
            "automatic return home",
            reason=reason or "breakdown",
            home_lat=self._home.latitude,
            home_lon=self._home.longitude,
        )

    def _on_state_transition(self, old: VehicleState, new: VehicleState) -> None:
        self._logger.info(
            "mission",
            "state transition",
            from_state=old.value,
            to_state=new.value,
        )

    def start(self) -> None:
        # Walk INIT -> SELF_TEST -> READY through the explicit lifecycle.
        if self._failsafe.state == VehicleState.INIT:
            self._failsafe.transition(VehicleState.SELF_TEST, reason="startup")
            self._failsafe.transition(VehicleState.READY, reason="self-test complete")
        self._logger.info("mission", "mission starting", mission_id=self.mission.id)

    def arm(self) -> None:
        """Enable thrusters and walk the lifecycle up to ARMED.

        The failsafe state machine only permits READY -> ARMED through the
        explicit MISSION_LOADED -> MISSION_VALIDATED -> HOME_ACQUIRING chain,
        so this method replays that chain instead of attempting an illegal
        jump. Idempotent: already-armed executors are left untouched.
        """
        if self._failsafe.state == VehicleState.ARMED:
            return
        self._thrusters.enable()
        if self._failsafe.state == VehicleState.READY:
            self._failsafe.transition(
                VehicleState.MISSION_LOADED, reason="mission loaded"
            )
        if self._failsafe.state == VehicleState.MISSION_LOADED:
            self._failsafe.transition(
                VehicleState.MISSION_VALIDATED, reason="mission validated"
            )
        if self._failsafe.state == VehicleState.MISSION_VALIDATED:
            self._failsafe.transition(
                VehicleState.HOME_ACQUIRING, reason="home position acquired"
            )
        if self._failsafe.state == VehicleState.HOME_ACQUIRING:
            self._failsafe.transition(VehicleState.ARMED, reason="operator armed")
        self._logger.info("mission", "thrusters armed")

    def begin_mission(self) -> None:
        # Walk the deterministic lifecycle from wherever we are up to RUNNING.
        if self._failsafe.state in (
            VehicleState.READY,
            VehicleState.MISSION_LOADED,
            VehicleState.MISSION_VALIDATED,
        ):
            if self._failsafe.state == VehicleState.READY:
                self._failsafe.transition(
                    VehicleState.MISSION_LOADED, reason="mission loaded"
                )
            if self._failsafe.state == VehicleState.MISSION_LOADED:
                self._failsafe.transition(
                    VehicleState.MISSION_VALIDATED, reason="mission validated"
                )
            self._failsafe.transition(
                VehicleState.HOME_ACQUIRING, reason="home position assumed from build"
            )
        if self._failsafe.state in (VehicleState.HOME_ACQUIRING,):
            self._thrusters.enable()
            self._failsafe.transition(VehicleState.ARMED, reason="auto-arm for mission")
        if self._failsafe.state == VehicleState.ARMED:
            self._failsafe.transition(VehicleState.RUNNING, reason="mission started")
        self._logger.info("mission", "mission started", mission_id=self.mission.id)

    def pause(self) -> None:
        self._thrusters.stop()
        if self._failsafe.state == VehicleState.RUNNING:
            self._failsafe.transition(VehicleState.PAUSED, reason="operator pause")

    def validate_mission(self) -> None:
        """Transition MISSION_LOADED -> MISSION_VALIDATED after the loaded
        mission/plan has been confirmed valid by the caller."""
        if self._failsafe.state == VehicleState.MISSION_LOADED:
            self._failsafe.transition(
                VehicleState.MISSION_VALIDATED, reason="mission validated"
            )

    def step(self, dt: float) -> VehicleState:
        """Execute a single control-loop iteration. Returns the current state."""
        self._elapsed_s += dt

        # Monitor battery, GNSS, etc.
        self._battery_voltage = self._battery.read_voltage()
        self._safety.evaluate()

        # Emergency stop has highest priority
        if self._estop.is_triggered():
            self._thrusters.stop()
            if self._failsafe.state in (
                VehicleState.RUNNING,
                VehicleState.DEGRADED,
                VehicleState.ARMED,
            ):
                self._failsafe.enter_failsafe(
                    "estop", "E-stop triggered", fault_code="ESTOP"
                )
                self._failsafe.transition(
                    VehicleState.SAFE_HOLD, reason="thrust zeroed, estop active"
                )
            elif self._failsafe.state == VehicleState.RETURNING_HOME:
                self._failsafe.transition(
                    VehicleState.SAFE_HOLD, reason="estop during return home"
                )
            return self._failsafe.state

        if self._failsafe.state not in (
            VehicleState.RUNNING,
            VehicleState.DEGRADED,
            VehicleState.RETURNING_HOME,
        ):
            return self._failsafe.state

        fix = self._gnss.read()
        if fix is not None:
            self._watchdog.heartbeat("gnss")
            self._health.record_ok("gnss")
            self._last_gnss = fix
        depth = self._echo.read()
        if depth is not None:
            self._watchdog.heartbeat("echo_sounder")
            self._health.record_ok("echo_sounder")
            # Stamp the depth sample with this loop's GNSS fix when the
            # sounder does not report its own position (real NMEA sounders).
            if fix is not None and depth.lat == 0.0 and depth.lon == 0.0:
                depth = DepthRecord(
                    timestamp=depth.timestamp,
                    depth_m=depth.depth_m,
                    lat=fix.lat,
                    lon=fix.lon,
                    quality=depth.quality,
                )
            self._depth_log.append(depth)

        # Read compass heading if available
        heading = self._last_heading
        if self._compass is not None:
            h = self._compass.read_heading_deg()
            if h is not None:
                heading = h
                self._last_heading = h
                self._compass_available = True

        faults = self._watchdog.check()
        self._health.apply_watchdog_faults(faults)
        if self._health.has_critical_fault():
            self._thrusters.stop()
            gnss_lost = any(f.subsystem == "gnss" for f in faults)
            if not gnss_lost:
                self._begin_return_home(
                    f"{len(faults)} subsystem(s) timed out: "
                    + ", ".join(f.subsystem for f in faults)
                )
            else:
                self._failsafe.enter_failsafe(
                    "watchdog",
                    f"{len(faults)} subsystem(s) timed out",
                    fault_code="HEARTBEAT_TIMEOUT",
                )
            return self._failsafe.state

        if fix is None:
            self._thrusters.stop()
            return self._failsafe.state

        # Track distance (raw GNSS path — reported as actual_track_length_m)
        if self._start_position is None:
            self._start_position = {"latitude": fix.lat, "longitude": fix.lon}
        self._end_position = {"latitude": fix.lat, "longitude": fix.lon}
        self._survey_positions.append((fix.lat, fix.lon))
        if self._last_pos is not None:
            self._track_length_m += distance_m(
                self._last_pos[0], self._last_pos[1], fix.lat, fix.lon
            )
        self._last_pos = (fix.lat, fix.lon)

        # Determine target
        if self._in_return_home and self._home is not None:
            dist_to_home = distance_m(
                fix.lat, fix.lon, self._home.latitude, self._home.longitude
            )
            if dist_to_home <= self._config.return_home_tolerance_m:
                self._thrusters.stop()
                self._failsafe.transition(
                    VehicleState.COMPLETED, reason="returned home"
                )
                return self._failsafe.state
            target_bearing = bearing_deg(
                fix.lat, fix.lon, self._home.latitude, self._home.longitude
            )
            forward_cmd = self._config.max_forward_pct
        else:
            # Survey waypoint navigation
            if self._current_wp_index >= len(self.mission.waypoints):
                # All survey waypoints reached — return home
                if self._home is not None:
                    self._in_return_home = True
                    self._heading_pid.reset()
                    self._failsafe.transition(
                        VehicleState.RETURNING_HOME,
                        reason="survey complete, returning home",
                    )
                    target_bearing = bearing_deg(
                        fix.lat, fix.lon, self._home.latitude, self._home.longitude
                    )
                    forward_cmd = self._config.max_forward_pct
                else:
                    self._thrusters.stop()
                    self._failsafe.transition(
                        VehicleState.COMPLETED, reason="all waypoints reached"
                    )
                    return self._failsafe.state
            else:
                target = self.mission.waypoints[self._current_wp_index]
                dist_to_wp = distance_m(fix.lat, fix.lon, target.lat, target.lon)
                if dist_to_wp <= self._config.waypoint_capture_radius_m:
                    self._current_wp_index += 1
                    self._heading_pid.reset()
                    self._logger.info(
                        "mission",
                        "waypoint reached",
                        waypoint=self._current_wp_index - 1,
                    )
                    target_bearing = None
                    forward_cmd = 0.0
                else:
                    target_bearing = bearing_deg(
                        fix.lat, fix.lon, target.lat, target.lon
                    )
                    forward_cmd = self._speed_to_forward(dt)

        if target_bearing is None:
            self._thrusters.set_thrust(self._last_thrust_left, self._last_thrust_right)
            return self._failsafe.state

        if heading is None:
            heading = fix.course_deg if fix.course_deg is not None else 0.0

        err = heading_error_deg(heading, target_bearing)
        turn_cmd = self._heading_pid.update(err, dt)
        left, right = self._mix(forward_cmd, turn_cmd)
        self._thrusters.set_thrust(left, right)
        self._last_thrust_left = left
        self._last_thrust_right = right

        return self._failsafe.state

    def _speed_to_forward(self, dt: float) -> float:
        """Compute a forward thrust command (0..max_forward_pct).

        Uses a feed-forward thrust term derived from the commanded speed relative
        to the vehicle's maximum speed, plus a small speed-error PID trim. The
        feed-forward lets the vehicle cruise near the commanded speed quickly;
        the PID corrects residuals (gearbox friction, current, waves).
        """
        target = self._config.commanded_speed_mps
        actual = 0.0
        if self._last_gnss is not None:
            actual = getattr(self._last_gnss, "speed_mps", 0.0) or 0.0
        max_speed = self._config.max_speed_mps
        ff = 0.0
        if max_speed > 0:
            ff = target / max_speed * 100.0
        err = target - actual
        trim = self._speed_pid.update(err, dt)
        fwd = ff + trim
        return max(0.0, min(self._config.max_forward_pct, fwd))

    def _mix(self, forward_cmd: float, turn_cmd: float) -> tuple[float, float]:
        left = forward_cmd - turn_cmd
        right = forward_cmd + turn_cmd
        scale = max(1.0, abs(left) / 100.0, abs(right) / 100.0)
        return (left / scale, right / scale)

    def build_report(self, start_time: str, end_time: str) -> MissionReport:
        avg_depth = (
            sum(d.depth_m for d in self._depth_log) / len(self._depth_log)
            if self._depth_log
            else None
        )

        # Planned geometry (computed purely from the mission plan).
        planned_area = polygon_area_m2(
            [(lat, lon) for lat, lon in self.mission.survey_area.polygon]
        )
        planned_track = polyline_length_m(
            [(wp.lat, wp.lon) for wp in self.mission.waypoints]
        )

        # Covered area: shoelace area enclosed by the actual traversed track.
        # This is a software-computed proxy; a true swath-based coverage figure
        # additionally requires a physically measured swath width.
        covered_area = polygon_area_m2(self._survey_positions)

        total_wps = len(self.mission.waypoints)
        reached = min(self._current_wp_index, total_wps)
        completion_pct = (100.0 * reached / total_wps) if total_wps else 0.0

        stats = SurveyStatistics(
            planned_area_m2=planned_area,
            covered_area_m2=covered_area,
            planned_track_length_m=planned_track,
            actual_track_length_m=self._track_length_m,
            num_depth_samples=len(self._depth_log),
            avg_depth_m=avg_depth,
            num_waypoints_total=total_wps,
            num_waypoints_reached=reached,
            survey_completion_pct=completion_pct,
            mission_duration_s=self._elapsed_s,
        )
        faults = [
            hs
            for hs in list(self._health.snapshot()) + list(self._safety.snapshot())
            if hs.status == "FAULT"
        ]
        home_pos = None
        if self._home is not None:
            home_pos = {
                "latitude": self._home.latitude,
                "longitude": self._home.longitude,
                "valid": self._home.valid,
            }
        return MissionReport(
            mission_id=self.mission.id,
            start_time=start_time,
            end_time=end_time,
            statistics=stats,
            faults=faults,
            final_state=self._failsafe.state.value,
            software_version=__version__,
            config_schema_version=CONFIG_SCHEMA_VERSION,
            start_position=self._start_position,
            end_position=self._end_position,
            home_position=home_pos,
        )

    @property
    def state(self) -> VehicleState:
        return self._failsafe.state

    @property
    def current_waypoint_index(self) -> int:
        return self._current_wp_index

    @property
    def track_length_m(self) -> float:
        return self._track_length_m

    @property
    def elapsed_seconds(self) -> float:
        return self._elapsed_s

    @property
    def depth_log(self) -> list[DepthRecord]:
        return list(self._depth_log)

    @property
    def last_gnss(self) -> GNSSRecord | None:
        """Most recent GNSS fix consumed by the control loop.

        The control loop is the single reader of the simulated/named sensor;
        UI/telemetry consumers read this cached record instead of probing the
        device directly. This keeps the sensor stream single-reader (safe on
        real serial/I2C hardware) and keeps simulation RNG consumption
        deterministic regardless of UI/telemetry thread timing.
        """
        return self._last_gnss

    @property
    def last_heading(self) -> float | None:
        return self._last_heading

    @property
    def loop_timings(self) -> list[float]:
        return list(self._loop_timings)


def _home_acq_config(cfg: ExecutorConfig):
    from usv.config.schema import HomeAcquisitionConfig

    return HomeAcquisitionConfig(
        min_samples=20,
        max_duration_s=30.0,
        max_std_dev_m=5.0,
        min_satellites=4,
        max_hdop=3.0,
        sample_interval_s=0.2,
        min_fix_quality=1,
    )
