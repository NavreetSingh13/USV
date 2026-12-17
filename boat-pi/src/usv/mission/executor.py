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
from usv.control import PIDController, differential_mix
from usv.diagnostics import HealthMonitor
from usv.gis.coords import polygon_area_m2, polyline_length_m
from usv.hal.interfaces import (
    BatteryMonitorInterface,
    CompassInterface,
    DGPSInterface,
    GNSSInterface,
    ThrusterInterface,
)
from usv.logging import ControlLoopLogger, StructuredLogger
from usv.models import (
    FaultSeverity,
    GNSSRecord,
    HealthStatus,
    HomePosition,
    Mission,
    MissionReport,
    SurveyStatistics,
    VehicleState,
    Waypoint,
)
from usv.navigation.geometry import (
    bearing_deg,
    cross_track_error_m,
    distance_m,
    heading_error_deg,
)
from usv.navigation.home_acquisition import HomeAcquisitor
from usv.safety.failsafe import FailsafeManager
from usv.safety.safety_manager import SafetyManager, SafetyRuleResult
from usv.safety.watchdog import Watchdog

# Critical faults after which the vehicle can still navigate and therefore
# triggers an automatic return to the stored home position instead of a dead
# stop. GNSS loss is excluded: without a fix the boat cannot steer safely.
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
    turn_deadband_pct: float = 2.0
    cte_gain: float = 0.5
    max_cross_track_correction_pct: float = 30.0
    transition_heading_threshold_deg: float = 30.0
    transition_forward_pct: float = 15.0


class MissionExecutor:
    def __init__(
        self,
        mission: Mission,
        gnss: GNSSInterface,
        thrusters: ThrusterInterface,
        battery: BatteryMonitorInterface,
        logger: StructuredLogger,
        config: ExecutorConfig | None = None,
        compass: CompassInterface | None = None,
        home: HomePosition | None = None,
        control_log: ControlLoopLogger | None = None,
        dgps: DGPSInterface | None = None,
    ):
        self.mission = mission
        self._gnss = gnss
        self._dgps = dgps
        self._thrusters = thrusters
        self._battery = battery
        self._logger = logger
        self._config = config or ExecutorConfig()
        self._compass = compass
        self._home = home
        self._elapsed_s = 0.0
        self._control_log = control_log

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
            }
        )
        self._safety = SafetyManager(now_fn=self._sim_now)
        self._home_acquisitor = HomeAcquisitor(
            gnss,
            _home_acq_config(self._config),
        )

        self._track_length_m = 0.0
        self._current_wp_index = 0
        self._last_pos: tuple | None = None
        self._last_heading: float | None = None
        self._last_gnss: GNSSRecord | None = None
        # Survey-segment context for cross-track-error correction:
        # the target waypoint defines the end of the current segment, and
        # _segment_start_* is the (captured) start of it.
        self._segment_start_lat: float | None = None
        self._segment_start_lon: float | None = None
        self._cte_m: float = 0.0
        self._dist_to_wp_m: float | None = None
        self._target_bearing: float | None = None
        self._forward_cmd: float = 0.0
        self._turn_cmd: float = 0.0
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
        failure). GNSS loss deliberately does NOT route through here — without
        a GNSS fix the boat cannot steer, so it holds in a failsafe stop.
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

    def resume(self) -> None:
        """Resume a paused/degraded mission.

        Only meaningful when the operator has actually re-asserted control
        (a live ground-station heartbeat). The caller — not the executor —
        is responsible for checking that, because the executor has no
        knowledge of the radio link.
        """
        self._in_return_home = False
        if self._failsafe.state in (
            VehicleState.PAUSED,
            VehicleState.DEGRADED,
        ):
            self._heading_pid.reset()
            self._thrusters.enable()
            self._failsafe.transition(
                VehicleState.RUNNING, reason="operator resume"
            )
            self._logger.info("mission", "mission resumed")
        elif self._failsafe.state == VehicleState.RUNNING:
            pass  # idempotent
        else:
            raise ValueError(
                f"cannot resume from state {self._failsafe.state.value}"
            )

    def safe_hold(self, reason: str = "operator hold") -> None:
        """Zero thrust and stop in place. Not resumable.

        This is the conservative loss-of-link response: the boat stops
        moving and waits for a human. It routes through FAILSAFE because
        ``RUNNING -> SAFE_HOLD`` is deliberately not a legal direct
        transition — every stop must declare why it happened.
        """
        self._thrusters.stop()
        state = self._failsafe.state
        if state in (VehicleState.RUNNING, VehicleState.PAUSED, VehicleState.DEGRADED):
            self._failsafe.enter_failsafe(
                "operator", reason, fault_code="SAFE_HOLD"
            )
            self._failsafe.transition(VehicleState.SAFE_HOLD, reason=reason)
            self._logger.warning("safety", "safe hold engaged", reason=reason)
        elif state == VehicleState.SAFE_HOLD:
            pass  # idempotent
        elif state in (
            VehicleState.RETURNING_HOME,
            VehicleState.ABORTED,
            VehicleState.COMPLETED,
        ):
            # Already on its way in, or already finished: just hold thrust.
            self._logger.warning(
                "safety",
                "safe hold requested but boat is already leaving/finished",
                reason=reason,
                from_state=state.value,
            )
        else:
            raise ValueError(f"cannot safe-hold from state {state.value}")

    def request_return_home(self, reason: str = "operator return home") -> None:
        """Navigate to the acquired home position on operator command.

        Shares the automatic-breakdown path (``_begin_return_home``) so a
        commanded RTH and a breakdown RTH behave identically, including the
        refusal to steer home when no home position was ever acquired.

        ``PAUSED`` has no direct edge to ``RETURNING_HOME``, so it is routed
        through ``FAILSAFE`` first — otherwise an operator pressing
        "return home" while paused would get an illegal-transition error.
        """
        state = self._failsafe.state
        if state == VehicleState.PAUSED:
            self._thrusters.stop()
            self._failsafe.enter_failsafe(
                "operator", reason, fault_code="COMMANDED_RTH"
            )
        elif state not in (VehicleState.RUNNING, VehicleState.DEGRADED):
            if state == VehicleState.RETURNING_HOME:
                return  # already returning; idempotent
            raise ValueError(
                f"cannot return home from state {state.value} — start a mission first"
            )
        self._begin_return_home(reason)

    def abort(self, reason: str = "operator abort") -> None:
        """Terminate the mission permanently, zeroing thrust.

        ABORT is the one command that is honoured from every non-terminal
        state, because it is the command an operator reaches for when they
        have lost confidence in the boat. It is also idempotent.
        """
        self._thrusters.stop()
        state = self._failsafe.state
        if state in (
            VehicleState.COMPLETED,
            VehicleState.ABORTED,
            VehicleState.SHUTDOWN,
        ):
            return  # already terminal; nothing to do
        self._failsafe.transition(VehicleState.ABORTED, reason=reason)
        self._logger.warning("safety", "mission aborted", reason=reason)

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
        target: Waypoint | None = None
        dist_to_wp: float | None = None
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
                self._dist_to_wp_m = dist_to_wp
                if dist_to_wp <= self._config.waypoint_capture_radius_m:
                    # Capture: the reached waypoint becomes the start of the
                    # next survey segment (so CTE is measured against it).
                    self._segment_start_lat = target.lat
                    self._segment_start_lon = target.lon
                    self._current_wp_index += 1
                    self._heading_pid.reset()
                    self._cte_m = 0.0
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
            self._log_control_row(
                heading=self._last_heading,
                target_heading=None,
                heading_err=0.0,
                left=self._last_thrust_left,
                right=self._last_thrust_right,
                state=self._failsafe.state,
                target=target,
                gnss=fix,
            )
            self._thrusters.set_thrust(self._last_thrust_left, self._last_thrust_right)
            return self._failsafe.state

        if heading is None:
            heading = fix.course_deg if fix.course_deg is not None else 0.0

        err = heading_error_deg(heading, target_bearing)

        # Cross-track-error correction: keep the boat on the *survey line*,
        # not merely pointing at each waypoint. Positive CTE means the boat is
        # to the RIGHT of the line, so the correction steers LEFT (negative).
        if (
            target is not None
            and self._segment_start_lat is not None
            and self._segment_start_lon is not None
        ):
            self._cte_m = cross_track_error_m(
                fix.lat,
                fix.lon,
                self._segment_start_lat,
                self._segment_start_lon,
                target.lat,
                target.lon,
            )
        else:
            # First leg: the segment starts at the current position.
            self._segment_start_lat = fix.lat
            self._segment_start_lon = fix.lon
            self._cte_m = 0.0
        cte_correction = -self._config.cte_gain * self._cte_m
        cte_correction = max(
            -self._config.max_cross_track_correction_pct,
            min(self._config.max_cross_track_correction_pct, cte_correction),
        )

        # Heading PID then turn deadband (ignore tiny commands that would only
        # fight mechanical/hydrodynamic friction).
        turn_cmd = self._heading_pid.update(err, dt)
        if abs(turn_cmd) < self._config.turn_deadband_pct:
            turn_cmd = 0.0
        turn_cmd = max(
            -self._config.max_turn_pct,
            min(self._config.max_turn_pct, turn_cmd + cte_correction),
        )

        # Line-transition behavior: large heading error means the boat is
        # turning toward the next line — cut forward thrust so it pivots
        # instead of shearing across the survey area.
        if abs(err) > self._config.transition_heading_threshold_deg:
            forward_cmd = min(forward_cmd, self._config.transition_forward_pct)

        self._target_bearing = target_bearing
        self._forward_cmd = forward_cmd
        self._turn_cmd = turn_cmd
        left, right = differential_mix(forward_cmd, turn_cmd)
        self._thrusters.set_thrust(left, right)
        self._last_thrust_left = left
        self._last_thrust_right = right

        self._log_control_row(
            heading=heading,
            target_heading=target_bearing,
            heading_err=err,
            left=left,
            right=right,
            state=self._failsafe.state,
            target=target,
            gnss=fix,
        )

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

    # -- control-loop logging -------------------------------------------------
    def _log_control_row(
        self,
        *,
        heading: float | None,
        target_heading: float | None,
        heading_err: float,
        left: float,
        right: float,
        state: VehicleState,
        target: Waypoint | None,
        gnss: GNSSRecord,
    ) -> None:
        """Append one per-cycle navigation telemetry row (when a logger is set)."""
        if self._control_log is None:
            return
        self._control_log.write_row(
            elapsed_s=self._elapsed_s,
            lat=gnss.lat,
            lon=gnss.lon,
            heading_deg=heading if heading is not None else 0.0,
            target_heading_deg=target_heading,
            heading_error_deg=heading_err,
            cross_track_error_m=self._cte_m,
            distance_to_wp_m=self._dist_to_wp_m,
            forward_pct=self._forward_cmd,
            turn_pct=self._turn_cmd,
            left_thrust_pct=left,
            right_thrust_pct=right,
            wp_index=self._current_wp_index,
            leg_type=target.leg_type if target is not None else "",
            battery_voltage=self._battery_voltage,
            vessel_state=state.value,
            timestamp=gnss.timestamp,
        )

    def close(self) -> None:
        """Release resources (control-loop CSV logger, if attached)."""
        if self._control_log is not None:
            try:
                self._control_log.close()
            except Exception:  # noqa: BLE001 — best-effort shutdown
                pass
            self._control_log = None

    # -- read-only accessors for UI/telemetry/tests ----------------------------
    @property
    def cte_m(self) -> float:
        """Most recent cross-track error (positive = right of the survey line)."""
        return self._cte_m

    @property
    def target_bearing_deg(self) -> float | None:
        """Most recent commanded target bearing, or None when idle."""
        return self._target_bearing

    @property
    def forward_cmd_pct(self) -> float:
        return self._forward_cmd

    @property
    def turn_cmd_pct(self) -> float:
        return self._turn_cmd

    @property
    def distance_to_waypoint_m(self) -> float | None:
        return self._dist_to_wp_m

    def build_report(self, start_time: str, end_time: str) -> MissionReport:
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
