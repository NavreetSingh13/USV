"""Application layer: the single place every subsystem is wired together.

This is intentionally the *only* module that knows about all subsystems
at once (config, logging, HAL, GIS, mission, control, safety, diagnostics,
camera, UI, persistence). Everything below it stays layered and ignorant
of its neighbors.

Lifecycle:
    BOOT -> INITIALIZING -> SELF_TEST -> READY -> MISSION_LOADED
         -> HOME_ACQUIRING -> ARMED -> RUNNING -> RETURNING_HOME
         -> COMPLETED -> SHUTDOWN
"""

# ruff: noqa: PLE1205 -- StructuredLogger kwargs are JSON fields, not logging format args
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from usv.camera import CameraManager
from usv.config import AppConfig, load_config
from usv.diagnostics import HealthMonitor, build_diagnostics_snapshot
from usv.exceptions import USVError
from usv.gis import parse_kml_polygon, validate_and_repair_polygon, write_mission_kml
from usv.hal.interfaces import (
    BatteryMonitorInterface,
    CameraInterface,
    CompassInterface,
    EchoSounderInterface,
    EStopInterface,
    GNSSInterface,
    ThrusterInterface,
)
from usv.hal.simulated import (
    SimBattery,
    SimCamera,
    SimCompass,
    SimEchoSounder,
    SimEStop,
    SimGNSS,
    SimThrusters,
    SimulatedHardware,
)
from usv.logging import StructuredLogger
from usv.mission.executor import ExecutorConfig, MissionExecutor
from usv.mission.planner import plan_lawnmower_path
from usv.models import (
    FixQuality,
    HomePosition,
    Mission,
    MissionReport,
    VehicleState,
)
from usv.navigation.home_acquisition import HomeAcquisitor
from usv.persistence import USVDatabase
from usv.telemetry import TelemetrySender
from usv.ui import (
    HeadlessUI,
    MissionDisplayState,
    TerminalUI,
    UIBase,
    UIDispatcher,
)

# Tolerance (seconds) for the first real sensor readings to arrive during the
# startup self-test. NMEA receivers/UARTs need a moment after power-on.
_SELFTEST_GRACE_S = 12.0


class AppLifecycleState(str, Enum):
    BOOT = "BOOT"
    INITIALIZING = "INITIALIZING"
    SELF_TEST = "SELF_TEST"
    READY = "READY"
    MISSION_LOADED = "MISSION_LOADED"
    HOME_ACQUIRING = "HOME_ACQUIRING"
    ARMED = "ARMED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"
    SHUTDOWN = "SHUTDOWN"


@dataclass
class ApplicationPaths:
    config_path: Path
    missions_dir: Path
    output_dir: Path
    logs_dir: Path
    database_path: Path | None = None


class Application:
    """Owns startup, mission execution, and shutdown."""

    def __init__(
        self,
        paths: ApplicationPaths,
        simulate: bool = True,
        ui_mode: str | None = None,
    ):
        """Create the application.

        ``ui_mode`` overrides the configured UI mode: ``"gui"`` suppresses the
        console renderers (the tkinter dashboard takes over rendering) and
        ``None`` falls back to ``config.ui.mode``.
        """
        self.paths = paths
        self.simulate = simulate
        self.ui_mode = ui_mode
        self.state = AppLifecycleState.BOOT
        self.config: AppConfig | None = None
        self.logger: StructuredLogger | None = None
        self.hw: SimulatedHardware | None = None
        self.real_hw: Any | None = None  # RealHardwareBundle when simulate=False
        self.executor: MissionExecutor | None = None
        self.mission: Mission | None = None
        self.home: HomePosition | None = None
        self.last_report: MissionReport | None = None  # from the last run_mission()
        self._health = HealthMonitor()
        self._display_state = MissionDisplayState()
        self._loop_times: list[float] = []
        self._ui: UIDispatcher | None = None
        self._db: USVDatabase | None = None
        self._telemetry: TelemetrySender | None = None
        self._camera_mgr: CameraManager | None = None
        # HAL devices (uploaded for diagnostics / UI)
        self.gnss: GNSSInterface | None = None
        self.thrusters: ThrusterInterface | None = None
        self.echo: EchoSounderInterface | None = None
        self.battery: BatteryMonitorInterface | None = None
        self.estop: EStopInterface | None = None
        self.compass: CompassInterface | None = None
        # Startup self-test tolerance for the first sensor readings to arrive.
        self._selftest_grace_s = _SELFTEST_GRACE_S

    # ------------------------------------------------------------------ #
    # Phase 1: Startup
    # ------------------------------------------------------------------ #
    def initialize(self) -> None:
        self.state = AppLifecycleState.INITIALIZING
        self.config = load_config(self.paths.config_path)

        self.paths.logs_dir.mkdir(parents=True, exist_ok=True)
        self.paths.output_dir.mkdir(parents=True, exist_ok=True)
        self.paths.missions_dir.mkdir(parents=True, exist_ok=True)

        self.logger = StructuredLogger(
            self.paths.logs_dir,
            max_file_mb=self.config.logging.max_file_mb,
            backup_count=self.config.logging.backup_count,
            level=self.config.logging.level,
        )
        self.logger.info("application", "initializing", simulate=self.simulate)

        # Database
        db_path = self.paths.database_path or (
            Path(self.config.database.directory) / self.config.database.filename
        )
        if self.config.database.enabled:
            self._db = USVDatabase(db_path, batch_size=self.config.database.batch_size)
            self._db.connect()
            self.logger.info("application", "database connected", path=str(db_path))
        else:
            self.logger.info("application", "database disabled")

        self._init_hardware()
        self.state = AppLifecycleState.SELF_TEST
        self._self_test()
        self.state = AppLifecycleState.READY
        self.logger.info("application", "self-test passed, READY")

        # Camera
        self._init_camera()

        # UI
        self._init_ui()

        # Telemetry
        self._init_telemetry()

    def _init_hardware(self) -> None:
        assert self.config is not None and self.logger is not None
        if not self.simulate:
            from usv.hal.real.factory import build_real_hardware

            self.real_hw = build_real_hardware(self.config)
            self.real_hw.start()
            self.gnss = self.real_hw.gnss
            self.thrusters = self.real_hw.thrusters
            self.echo = self.real_hw.echo
            self.battery = self.real_hw.battery
            self.estop = self.real_hw.estop
            self.compass = self.real_hw.compass
            self.logger.info("application", "real hardware initialized", simulate=False)
            return
        self.hw = SimulatedHardware(
            seed=self.config.simulation.seed,
            config=self.config.simulation,
        )
        self.gnss = SimGNSS(self.hw)
        self.thrusters = SimThrusters(self.hw)
        self.echo = SimEchoSounder(self.hw)
        self.battery = SimBattery(self.hw)
        self.estop = SimEStop(self.hw)
        self.compass = SimCompass(self.hw)

    def _self_test(self) -> None:
        assert self.config is not None and self.logger is not None
        if self.simulate:
            assert self.hw is not None
            checks = {
                "gnss": self.hw.gnss_healthy(),
                "echo_sounder": self.hw.echo_healthy(),
                "compass": self.hw.compass_healthy(),
            }
        else:
            checks = self._real_self_test_checks()
        if self.thrusters is not None and not self.thrusters.is_healthy():
            checks["thrusters"] = False
        for subsystem, ok in checks.items():
            if ok:
                self._health.record_ok(subsystem)
            else:
                self._health.record_fault(subsystem, "self-test failed")
        if self._health.has_critical_fault():
            self.state = AppLifecycleState.ABORTED
            raise USVError("Self-test failed; aborting startup")

    def _real_self_test_checks(self) -> dict[str, bool]:
        """Evaluate the real-hardware bundle at startup.

        NMEA sensors need a short grace period before their first readings
        exist. A device passes as soon as it reports healthy *or* proves it is
        streaming sentences — a cold-start GNSS that has not locked a fix yet
        must not block the boat from booting (the executor's failsafes handle
        a fix that never qualifies), but a port that never speaks is a fault.
        """
        assert self.config is not None

        def _nmea_ok(dev: Any) -> bool:
            deadline = time.monotonic() + self._selftest_grace_s
            while time.monotonic() < deadline:
                if dev.is_healthy():
                    return True
                stream = getattr(dev, "has_stream", None)
                if callable(stream) and stream():
                    return True
                time.sleep(0.25)
            # Grace expired: pass if the device is genuinely healthy or is
            # demonstrably streaming NMEA (a cold-start GNSS with no qualified
            # fix yet). A silent port is a fault.
            try:
                if dev.is_healthy():
                    return True
            except Exception:  # noqa: BLE001 — a raising health check is a fault
                return False
            stream = getattr(dev, "has_stream", None)
            return bool(callable(stream) and stream())

        checks: dict[str, bool] = {}
        if self.gnss is not None:
            checks["gnss"] = _nmea_ok(self.gnss)
        if self.echo is not None:
            checks["echo_sounder"] = _nmea_ok(self.echo)
        if self.compass is not None:
            checks["compass"] = _nmea_ok(self.compass)
        if self.battery is not None:
            # Force an actual I2C transaction: this runs the device-id probe
            # and marks the monitor unhealthy on a missing/broken bus.
            voltage = self.battery.read_voltage()
            checks["battery"] = self.battery.is_healthy() and voltage > 0.0
        if self.thrusters is not None:
            checks["thrusters"] = self.thrusters.is_healthy()
        if self.estop is not None:
            try:
                checks["estop"] = isinstance(self.estop.is_triggered(), bool)
            except Exception:  # noqa: BLE001 — a dead GPIO line is a fault
                checks["estop"] = False
        return checks

    def _init_camera(self) -> None:
        assert self.config is not None and self.logger is not None
        camera_dev: CameraInterface | None = None
        if self.simulate and self.hw is not None:
            camera_dev = SimCamera(self.hw)
        elif self.real_hw is not None and self.real_hw.camera is not None:
            camera_dev = self.real_hw.camera
        self._camera_mgr = CameraManager(camera_dev, self.config.camera)
        self._camera_mgr.start()
        if camera_dev is not None:
            self.logger.info(
                "application",
                "camera initialized",
                resolution=f"{self.config.camera.resolution_width}x{self.config.camera.resolution_height}",
            )

    def _init_ui(self) -> None:
        if self.config is None:
            return
        if not self.config.ui.enabled:
            return
        mode = self.ui_mode or self.config.ui.mode
        renderers: list[UIBase] = []
        if mode == "terminal":
            renderers.append(TerminalUI(print_output=True))
        elif mode == "gui":
            # The tkinter dashboard owns rendering; no console renderer.
            pass
        else:
            renderers.append(HeadlessUI(print_output=False))
        self._ui = UIDispatcher(
            renderers=renderers,
            state_provider=self._build_display_state,
            refresh_rate_hz=self.config.ui.refresh_rate_hz,
        )
        self._ui.start()

    def _init_telemetry(self) -> None:
        if self.config is None:
            return
        self._telemetry = TelemetrySender(
            host=self.config.telemetry.host,
            port=self.config.telemetry.port,
            send_rate_hz=self.config.telemetry.send_rate_hz,
            enabled=self.config.telemetry.enabled,
        )
        self._telemetry.set_provider(lambda: self._build_display_state().to_dict())
        self._telemetry.start()

    # ------------------------------------------------------------------ #
    # Phase 2: Mission Preparation
    # ------------------------------------------------------------------ #
    def load_mission_from_kml(
        self, boundary_kml_path: str | Path, line_spacing_m: float | None = None
    ) -> Mission:
        assert self.config is not None and self.logger is not None
        line_spacing_m = line_spacing_m or self.config.mission.line_spacing_m

        raw_points = parse_kml_polygon(boundary_kml_path)
        repaired = validate_and_repair_polygon(raw_points)
        mission = plan_lawnmower_path(
            repaired,
            line_spacing_m=line_spacing_m,
            orientation_deg=self.config.mission.survey_orientation_deg,
            margin_m=self.config.mission.boundary_margin_m,
        )
        mission.planned_speed_mps = self.config.mission.planned_speed_mps

        planned_dir = self.paths.missions_dir / "planned"
        planned_dir.mkdir(parents=True, exist_ok=True)
        planned_path = planned_dir / f"{mission.id}.kml"
        write_mission_kml(mission, planned_path)

        self.mission = mission
        self.state = AppLifecycleState.MISSION_LOADED
        self.logger.info(
            "application",
            "mission loaded",
            mission_id=mission.id,
            waypoint_count=len(mission.waypoints),
            planned_kml=str(planned_path),
            line_spacing_m=line_spacing_m,
        )

        if self._db is not None:
            self._db.store_mission(mission)

        return mission

    def acquire_home(self) -> HomePosition:
        """Acquire a validated home position before arming."""
        assert self.config is not None and self.logger is not None
        if self.gnss is None:
            raise USVError("GNSS not initialized")
        self.state = AppLifecycleState.HOME_ACQUIRING
        self.logger.info("application", "acquiring home position")
        acq = HomeAcquisitor(self.gnss, self.config.home_acquisition)
        result = acq.acquire()
        if result.home is None or not result.home.valid:
            self.state = AppLifecycleState.MISSION_LOADED
            raise USVError(f"Home acquisition failed: {result.reason}")
        self.home = result.home
        self.state = AppLifecycleState.ARMED
        self.logger.info(
            "application",
            "home acquired",
            lat=self.home.latitude,
            lon=self.home.longitude,
            samples=self.home.num_samples,
            std_dev_m=self.home.std_dev_m,
        )
        return self.home

    def pre_arm_checks(self) -> list[str]:
        """Return a list of pre-arm check failures (empty = all pass)."""
        failures: list[str] = []
        if self.gnss is None or not self.gnss.is_healthy():
            failures.append("GNSS unhealthy")
        if self.battery is not None:
            v = self.battery.read_voltage()
            if (
                v <= self.config.safety.battery_critical_threshold_v
                if self.config
                else False
            ):
                failures.append(f"battery critical ({v:.1f}V)")
        if self.thrusters is None:
            failures.append("thrusters unavailable")
        if self.mission is None:
            failures.append("no mission loaded")
        if self.home is None:
            failures.append("no home position")
        return failures

    def arm(self) -> None:
        """Run pre-arm checks, then arm the thrusters.

        The executor's failsafe state machine requires the explicit
        INIT -> SELF_TEST -> READY walk (``executor.start()``) before arming;
        ``MissionExecutor.arm()`` then replays READY -> ... -> ARMED.
        """
        failures = self.pre_arm_checks()
        if failures:
            raise USVError(f"Pre-arm checks failed: {'; '.join(failures)}")
        assert self.executor is not None and self.logger is not None
        if self.executor.state == VehicleState.INIT:
            self.executor.start()
        self.executor.arm()
        self.state = AppLifecycleState.ARMED
        self.logger.info("application", "armed")

    def build_executor(self) -> MissionExecutor:
        assert self.config is not None and self.logger is not None
        if self.mission is None:
            raise USVError("No mission loaded")

        cfg = ExecutorConfig(
            heading_kp=self.config.control.heading_kp,
            heading_ki=self.config.control.heading_ki,
            heading_kd=self.config.control.heading_kd,
            loop_rate_hz=self.config.control.loop_rate_hz,
            max_thrust_pct=self.config.control.max_thrust_pct,
            max_forward_pct=self.config.control.max_forward_pct,
            max_turn_pct=self.config.control.max_turn_pct,
            ramp_rate_pct_per_s=self.config.control.ramp_rate_pct_per_s,
            waypoint_capture_radius_m=self.config.mission.waypoint_capture_radius_m,
            return_home_tolerance_m=self.config.mission.return_home_tolerance_m,
            gnss_timeout_s=self.config.safety.gnss_timeout_s,
            echo_timeout_s=self.config.safety.echo_sounder_timeout_s,
            heading_timeout_s=self.config.safety.heading_timeout_s,
            battery_warning_v=self.config.battery.warning_threshold_v,
            battery_critical_v=self.config.battery.critical_threshold_v,
            battery_hysteresis_v=self.config.battery.hysteresis_v,
            commanded_speed_mps=self.config.mission.planned_speed_mps,
            speed_kp=self.config.control.speed_kp,
            speed_ki=self.config.control.speed_ki,
            speed_kd=self.config.control.speed_kd,
            gnss_stale_timeout_s=self.config.safety.gnss_stale_timeout_s,
            max_speed_mps=self.config.simulation.max_speed_mps,
        )
        assert self.gnss is not None and self.thrusters is not None
        assert (
            self.echo is not None
            and self.battery is not None
            and self.estop is not None
        )

        self.executor = MissionExecutor(
            self.mission,
            self.gnss,
            self.thrusters,
            self.echo,
            self.battery,
            self.estop,
            self.logger,
            config=cfg,
            compass=self.compass,
            home=self.home,
        )
        return self.executor

    # ------------------------------------------------------------------ #
    # Phase 3 & 4: Mission Execution + Post-Mission
    # ------------------------------------------------------------------ #
    def run_mission(self, max_steps: int = 5000, dt: float = 0.1) -> Path:
        if self.mission is None:
            raise USVError("No mission loaded — call load_mission_from_kml() first")
        assert self.config is not None and self.logger is not None
        assert self.thrusters is not None

        if self.executor is None:
            self.build_executor()
        assert self.executor is not None

        if self.failsafe_state() == VehicleState.INIT:
            self.executor.start()
        if self.failsafe_state() in (
            VehicleState.READY,
            VehicleState.MISSION_LOADED,
            VehicleState.MISSION_VALIDATED,
            VehicleState.ARMED,
        ):
            self.executor.begin_mission()

        self.state = AppLifecycleState.RUNNING
        start_time = datetime.now(timezone.utc).isoformat()

        terminal_states = (
            VehicleState.COMPLETED,
            VehicleState.SAFE_HOLD,
            VehicleState.ABORTED,
            VehicleState.SHUTDOWN,
        )
        final_state = None
        for _ in range(max_steps):
            iter_start = time.monotonic()
            final_state = self.executor.step(dt=dt)
            left = getattr(self.thrusters, "last_left", 0.0)
            right = getattr(self.thrusters, "last_right", 0.0)
            # Physics model only exists in simulation; the real loop just
            # paces its own iteration to the configured dt.
            if self.simulate:
                if self.hw is None:
                    raise USVError("simulated hardware not initialized")
                self.hw.step(left, right, dt)
            else:
                sleep_for = dt - (time.monotonic() - iter_start)
                if sleep_for > 0:
                    time.sleep(sleep_for)
            iter_time = (time.monotonic() - iter_start) * 1000.0
            self._loop_times.append(iter_time)
            if final_state in terminal_states:
                break

        end_time = datetime.now(timezone.utc).isoformat()

        if final_state == VehicleState.COMPLETED:
            self.state = AppLifecycleState.COMPLETED
        elif final_state in (
            VehicleState.SAFE_HOLD,
            VehicleState.ABORTED,
            VehicleState.FAILSAFE,
        ):
            self.state = AppLifecycleState.ABORTED
        else:
            self.logger.warning(
                "application",
                "max_steps reached before mission completion",
                waypoints_reached=self.executor.current_waypoint_index,
                waypoints_total=len(self.mission.waypoints),
                final_state=final_state.value if final_state else "None",
            )

        # Persist depth records
        if self._db is not None:
            for rec in self.executor.depth_log:
                self._db.record_depth(self.mission.id, rec)
            self._db.flush()

        report = self.executor.build_report(start_time, end_time)
        self.last_report = report
        if self._db is not None:
            self._db.store_report(report)
        report_path = self.paths.output_dir / "reports" / f"{self.mission.id}.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report.to_dict(), indent=2))
        self.logger.info(
            "application",
            "mission run complete",
            app_state=self.state.value,
            report_path=str(report_path),
        )
        return report_path

    def failsafe_state(self) -> VehicleState:
        if self.executor is None:
            return VehicleState.INIT
        return self.executor.state

    # ------------------------------------------------------------------ #
    # UI state provider
    # ------------------------------------------------------------------ #
    def _build_display_state(self) -> MissionDisplayState:
        d = self._display_state
        assert self.config is not None
        d.app_state = self.state.value
        if self.executor is not None:
            d.mission_state = self.executor.state.value
        if self.mission is not None:
            d.total_waypoints = len(self.mission.waypoints)
            d.current_waypoint = (
                self.executor.current_waypoint_index if self.executor else 0
            )
            d.target_speed_mps = self.config.mission.planned_speed_mps
            if d.total_waypoints > 0:
                d.progress_pct = min(
                    100.0, 100.0 * d.current_waypoint / d.total_waypoints
                )
        if self.executor is not None:
            rec = self.executor.last_gnss
            if rec is not None:
                d.latitude = rec.lat
                d.longitude = rec.lon
                d.satellites = rec.num_sats
                d.hdop = rec.hdop
                d.fix_type = FixQuality.from_nmea(rec.fix_quality).name
                d.speed_mps = rec.speed_mps
        elif self.gnss is not None:
            rec = self.gnss.read()
            if rec is not None:
                d.latitude = rec.lat
                d.longitude = rec.lon
                d.satellites = rec.num_sats
                d.hdop = rec.hdop
                d.fix_type = FixQuality.from_nmea(rec.fix_quality).name
                d.speed_mps = rec.speed_mps
        if self.battery is not None:
            d.battery_voltage = self.battery.read_voltage()
            d.battery_current = self.battery.read_current()
            d.battery_percent = self.battery.read_percent()
        if self.executor is not None:
            d.distance_traveled_m = self.executor.track_length_m
            d.elapsed_seconds = self.executor.elapsed_seconds
        if self.compass is not None and self.executor is None:
            h = self.compass.read_heading_deg()
            if h is not None:
                d.heading_deg = h
        elif self.executor is not None and self.executor.last_heading is not None:
            d.heading_deg = self.executor.last_heading
        if self.home is not None:
            d.home_distance_m = _haversine(
                d.latitude, d.longitude, self.home.latitude, self.home.longitude
            )
        if self._camera_mgr is not None:
            d.camera_healthy = self._camera_mgr.is_healthy()
        if self.thrusters is not None:
            d.left_thrust_pct = getattr(self.thrusters, "last_left", 0.0)
            d.right_thrust_pct = getattr(self.thrusters, "last_right", 0.0)
        return d

    def diagnostics(self):
        """Return a DiagnosticsSnapshot of the current system state."""
        loop_ms = self._loop_times[-100:] if self._loop_times else []
        mean_ms = sum(loop_ms) / len(loop_ms) if loop_ms else None
        max_ms = max(loop_ms) if loop_ms else None
        batt_v = self.battery.read_voltage() if self.battery else None
        batt_a = self.battery.read_current() if self.battery else None
        batt_pct = self.battery.read_percent() if self.battery else None
        faults = [
            hs.message or hs.fault_code
            for hs in self._health.snapshot()
            if hs.status == "FAULT"
        ]
        return build_diagnostics_snapshot(
            app_state=self.state.value,
            mission_state=self.failsafe_state().value,
            gnss_healthy=self.gnss.is_healthy() if self.gnss else None,
            heading_healthy=self.compass.is_healthy() if self.compass else None,
            battery_voltage=batt_v,
            battery_current=batt_a,
            battery_percent=batt_pct,
            propulsion_healthy=self.thrusters.is_healthy() if self.thrusters else None,
            echo_healthy=self.echo.is_healthy() if self.echo else None,
            camera_healthy=self._camera_mgr.is_healthy() if self._camera_mgr else None,
            active_faults=faults,
            loop_dt_mean_ms=mean_ms,
            loop_dt_max_ms=max_ms,
        )

    # ------------------------------------------------------------------ #
    # Phase 5: Shutdown
    # ------------------------------------------------------------------ #
    def shutdown(self) -> None:
        # Stop propulsion first — always.
        if self.thrusters is not None:
            try:
                self.thrusters.stop()
                if hasattr(self.thrusters, "disable"):
                    self.thrusters.disable()
            except Exception:  # noqa: BLE001, S110 — force shutdown regardless
                pass
        if self._ui is not None:
            self._ui.stop()
        if self._telemetry is not None:
            self._telemetry.stop()
        if self._camera_mgr is not None:
            self._camera_mgr.stop()
        if self.real_hw is not None:
            try:
                self.real_hw.close()
            except Exception:  # noqa: BLE001, S110 — force shutdown regardless
                pass
        if self._db is not None:
            self._db.close()
        if self.logger:
            self.logger.info("application", "shutdown", final_state=self.state.value)
        self.state = AppLifecycleState.SHUTDOWN


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    from usv.gis.coords import haversine_m

    return haversine_m(lat1, lon1, lat2, lon2)
