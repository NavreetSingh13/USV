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
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from usv.camera import CameraManager
from usv.config import AppConfig, load_config
from usv.control import ManualController, ManualLimits
from usv.diagnostics import HealthMonitor, build_diagnostics_snapshot
from usv.exceptions import MissionValidationError, USVError
from usv.gis import parse_kml_polygon, validate_and_repair_polygon, write_mission_kml
from usv.hal.interfaces import (
    BatteryMonitorInterface,
    CameraInterface,
    CompassInterface,
    DGPSInterface,
    GNSSInterface,
    ThrusterInterface,
    WiFiHaLowInterface,
)
from usv.hal.simulated import (
    SimBattery,
    SimCamera,
    SimCompass,
    SimDGPS,
    SimGNSS,
    SimThrusters,
    SimulatedHardware,
    SimWiFiHaLow,
)
from usv.link import protocol as proto
from usv.link.ground_link import CommandResult, GroundStationLink
from usv.logging import ControlLoopLogger, StructuredLogger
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
from usv.safety.link_watchdog import LinkState, LossAction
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

#: Version of the flat telemetry contract consumed by the ground station.
#: Bump this whenever a field is renamed or its meaning changes; the console
#: logs a warning rather than silently misreading an older boat.
TELEMETRY_SCHEMA_VERSION = 1

#: App states in which the propulsion system is live (thrusters enabled).
_ARMED_APP_STATES = frozenset({"ARMED", "RUNNING", "MANUAL"})


class AppLifecycleState(str, Enum):
    BOOT = "BOOT"
    INITIALIZING = "INITIALIZING"
    SELF_TEST = "SELF_TEST"
    READY = "READY"
    MISSION_LOADED = "MISSION_LOADED"
    HOME_ACQUIRING = "HOME_ACQUIRING"
    ARMED = "ARMED"
    RUNNING = "RUNNING"
    MANUAL = "MANUAL"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"
    SHUTDOWN = "SHUTDOWN"


class ControlAction(str, Enum):
    """Operator verbs that the boat applies to its own executor.

    These are the *only* things a remote station can ask the boat to do to
    its motion. There is no thrust-level verb, by design.
    """

    PAUSE = "PAUSE"
    RESUME = "RESUME"
    RETURN_HOME = "RETURN_HOME"
    ABORT = "ABORT"
    SAFE_HOLD = "SAFE_HOLD"


#: Actions that must reduce or stop thrust *immediately*, before the control
#: loop gets a chance to run. The thrust write is thread-safe in the HAL
#: drivers; the state transition is not, which is why only the thrust write
#: happens inline and the transition is queued.
_IMMEDIATE_STOP_ACTIONS = frozenset(
    {
        ControlAction.PAUSE,
        ControlAction.RETURN_HOME,
        ControlAction.ABORT,
        ControlAction.SAFE_HOLD,
    }
)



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
        tolerant_hardware: bool = False,
    ):
        """Create the application.

        ``ui_mode`` overrides the configured UI mode: ``"gui"`` suppresses the
        console renderers (the tkinter dashboard takes over rendering) and
        ``None`` falls back to ``config.ui.mode``.

        ``tolerant_hardware`` is for bench rigs and bit-by-bit hardware bring-up:
        the startup self-test only enforces the safety-critical subsystems that
        are actually present (thrusters), while GNSS/compass/battery are treated
        as optional. Defaults to ``False`` so the full boat still aborts startup
        on any missing sensor.
        """
        self.paths = paths
        self.simulate = simulate
        self.ui_mode = ui_mode
        self.tolerant_hardware = tolerant_hardware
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
        self._link: GroundStationLink | None = None
        # -- remote-control plumbing -------------------------------------- #
        # The ground station's command handler runs on the link RX thread;
        # the executor may only be touched from the mission thread. Requests
        # are therefore funnelled through this queue and drained once per
        # control iteration, bounding the response latency to one loop
        # period (100 ms at the default 10 Hz).
        self._control_lock = threading.Lock()
        self._pending_control: list[tuple[ControlAction, str]] = []
        self._control_thread_running = False
        self._mission_loaded_boundary: Path | None = None
        # -- attended manual control --------------------------------------- #
        # Manual driving is owned by a dedicated controller/thread, never by
        # the executor. ``_manual_requested`` bridges the gap when an operator
        # takes over while a mission loop is still unwinding: the mission
        # holds first, then the manual loop starts once it has exited.
        self._manual: ManualController | None = None
        self._manual_requested = False
        # HAL devices (uploaded for diagnostics / UI)
        self.gnss: GNSSInterface | None = None
        self.thrusters: ThrusterInterface | None = None
        self.battery: BatteryMonitorInterface | None = None
        self.compass: CompassInterface | None = None
        self.dgps: DGPSInterface | None = None
        self.wifi_halow: WiFiHaLowInterface | None = None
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

        # Ground-station radio link. Started last so telemetry and video are
        # already live when the first packet goes out, and so the operator
        # sees the boat's health immediately after switching it on.
        self._init_link()

    def _init_hardware(self) -> None:
        assert self.config is not None and self.logger is not None
        if not self.simulate:
            from usv.hal.real.factory import build_real_hardware

            self.real_hw = build_real_hardware(self.config)
            self.real_hw.start()
            self.gnss = self.real_hw.gnss
            self.thrusters = self.real_hw.thrusters
            self.battery = self.real_hw.battery
            self.compass = self.real_hw.compass
            self.dgps = self.real_hw.dgps
            self.wifi_halow = self.real_hw.wifi_halow
            self.logger.info("application", "real hardware initialized", simulate=False)
            return
        self.hw = SimulatedHardware(
            seed=self.config.simulation.seed,
            config=self.config.simulation,
        )
        self.gnss = SimGNSS(self.hw)
        self.thrusters = SimThrusters(self.hw)
        self.battery = SimBattery(self.hw)
        self.compass = SimCompass(self.hw)
        self.dgps = SimDGPS(self.hw)
        self.wifi_halow = SimWiFiHaLow()

    def _self_test(self) -> None:
        assert self.config is not None and self.logger is not None
        if self.simulate:
            assert self.hw is not None
            checks = {
                "gnss": self.hw.gnss_healthy(),
                "compass": self.hw.compass_healthy(),
            }
            # DGPS is optional - skip if not enabled/configured
            if self.dgps is not None:
                checks["dgps"] = self.dgps.is_healthy()
            # WiFi HaLow is optional - skip if not enabled/configured
            if self.wifi_halow is not None:
                checks["wifi_halow"] = self.wifi_halow.is_healthy()
        else:
            checks = self._real_self_test_checks()
        if self.thrusters is not None and not self.thrusters.is_healthy():
            checks["thrusters"] = False
        for subsystem, ok in checks.items():
            if ok:
                self._health.record_ok(subsystem)
            else:
                # DGPS and WiFi HaLow are optional - skip instead of fail
                if subsystem in ("dgps", "wifi_halow"):
                    self.logger.warning(
                        "self_test", f"{subsystem} not available, skipping",
                        subsystem_name=subsystem
                    )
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
        checks: dict[str, bool] = {}

        if self.tolerant_hardware:
            # Bench / bring-up mode: only enforce what is present. A rig
            # without GNSS, compass or battery must still boot as long as the
            # safety-critical thrusters are healthy.
            if self.thrusters is not None:
                checks["thrusters"] = self.thrusters.is_healthy()
            return checks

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

        if self.gnss is not None:
            checks["gnss"] = _nmea_ok(self.gnss)
        if self.compass is not None:
            checks["compass"] = _nmea_ok(self.compass)
        if self.battery is not None:
            # Force an actual I2C transaction: this runs the device-id probe
            # and marks the monitor unhealthy on a missing/broken bus.
            voltage = self.battery.read_voltage()
            checks["battery"] = self.battery.is_healthy() and voltage > 0.0
        if self.thrusters is not None:
            checks["thrusters"] = self.thrusters.is_healthy()
        # DGPS is optional - check if enabled and available
        if self.dgps is not None:
            checks["dgps"] = self.dgps.is_healthy()
        # WiFi HaLow is optional - check if enabled and available
        if self.wifi_halow is not None:
            checks["wifi_halow"] = self.wifi_halow.is_healthy()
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
    # Ground-station link
    # ------------------------------------------------------------------ #
    @property
    def link(self) -> GroundStationLink | None:
        """The radio link, or ``None`` when ``link.enabled`` is false."""
        return self._link

    @property
    def manual(self) -> ManualController | None:
        """The attended manual controller, or ``None`` before any takeover.

        Read-only on purpose: the controller's own thread owns the thrusters
        while it is active, so callers may inspect it (telemetry, diagnostics,
        tests) but must enter/leave through ``MANUAL``/``AUTO``.
        """
        return self._manual

    def _init_link(self) -> None:
        if self.config is None or not self.config.link.enabled:
            return
        self._link = GroundStationLink(
            self.config.link,
            self.config.video,
            telemetry_provider=self._telemetry_payload,
            command_handler=self.handle_ground_command,
            loss_action_handler=self._on_link_lost,
            camera=self._camera_mgr,
            logger=self.logger,
        )
        self._link.start()
        assert self.logger is not None
        self.logger.info(
            "application",
            "ground station link initialized",
            ground_host=self.config.link.ground_host,
            loss_action=self.config.link.loss_action,
            require_link_before_arm=self.config.link.require_link_before_arm,
        )

    def _telemetry_payload(self) -> dict[str, Any]:
        """Full telemetry body: canonical flat fields + mission + comms.

        The flat keys are the contract shared with ``screen_pi``. The older
        display-state keys are kept alongside them so a console running an
        older build still shows position/battery instead of blanks; new code
        reads the canonical names.
        """
        d = self._build_display_state()
        payload: dict[str, Any] = d.to_dict()

        mission = self.mission
        executor = self.executor
        has_fix = d.fix_type not in ("NO_FIX", "NONE", "") and not (
            abs(d.latitude) < 1e-9 and abs(d.longitude) < 1e-9
        )

        home = self.home
        payload.update(
            {
                "schema": TELEMETRY_SCHEMA_VERSION,
                "state": d.app_state,
                "armed": d.app_state in _ARMED_APP_STATES,
                "mission_id": mission.id if mission is not None else "-",
                "mission_state": d.mission_state,
                "waypoint_index": d.current_waypoint,
                "waypoint_total": d.total_waypoints,
                "lat": d.latitude if has_fix else None,
                "lon": d.longitude if has_fix else None,
                "fix_type": d.fix_type,
                "satellites": d.satellites,
                "hdop": d.hdop,
                "speed_mps": d.speed_mps,
                "heading_deg": d.heading_deg,
                "home_lat": home.latitude if home is not None and home.valid else None,
                "home_lon": home.longitude if home is not None and home.valid else None,
                "home_distance_m": d.home_distance_m,
                "cte_m": executor.cte_m if executor is not None else None,
                "thruster_left_pct": d.left_thrust_pct,
                "thruster_right_pct": d.right_thrust_pct,
                "battery_v": d.battery_voltage if self.battery is not None else None,
            }
        )
        payload["mission"] = self._mission_telemetry()
        payload["manual"] = {
            "active": d.manual_active,
            "throttle_pct": d.manual_throttle_pct,
            "steering_pct": d.manual_steering_pct,
            "command_age_s": d.manual_command_age_s,
            "timed_out": d.manual_timed_out,
        }
        link = self._link
        payload["comms"] = link.snapshot() if link is not None else {}
        return payload

    def _mission_telemetry(self) -> dict[str, Any]:
        m = self.mission
        if m is None:
            return {
                "loaded": False,
                "id": "",
                "name": "",
                "waypoints": 0,
                "line_spacing_m": 0.0,
                "orientation_deg": 0.0,
                "margin_m": 0.0,
                "planned_speed_mps": self.config.mission.planned_speed_mps
                if self.config
                else 0.0,
            }
        return {
            "loaded": True,
            "id": m.id,
            "name": m.name,
            "waypoints": len(m.waypoints),
            "line_spacing_m": m.line_spacing_m,
            "orientation_deg": m.survey_orientation_deg,
            "margin_m": m.boundary_margin_m,
            "planned_speed_mps": m.planned_speed_mps,
        }

    def handle_ground_command(
        self, command: proto.Command, args: dict[str, Any]
    ) -> CommandResult:
        """Dispatch one command from the ground station.

        Runs on the link's RX thread. Must return quickly and must never
        raise. ``START`` is the only command that does real work, and it
        hands the mission off to a dedicated thread so the RX loop keeps
        servicing ABORT while the boat is acquiring home and arming.
        """
        assert self.logger is not None
        try:
            if command is proto.Command.PING:  # handled inside the link
                return CommandResult.ok_result("pong")
            if command is proto.Command.REQUEST_STATUS:
                link = self._link
                if link is not None:
                    link.send_telemetry()
                return CommandResult.ok_result("telemetry sent on request")
            if command is proto.Command.LOAD_MISSION:
                return self._cmd_load_mission(args)
            if command is proto.Command.START:
                return self._cmd_start()
            if command is proto.Command.PAUSE:
                return self.request_control(ControlAction.PAUSE, "operator pause")
            if command is proto.Command.RESUME:
                return self.request_control(ControlAction.RESUME, "operator resume")
            if command is proto.Command.HOLD:
                return self.request_control(ControlAction.SAFE_HOLD, "operator hold")
            if command is proto.Command.RETURN_HOME:
                return self.request_control(
                    ControlAction.RETURN_HOME, "operator return home"
                )
            if command is proto.Command.ABORT:
                return self.request_control(ControlAction.ABORT, "operator abort")
            if command is proto.Command.SET_PARAM:
                return self._cmd_set_param(args)
            if command is proto.Command.MANUAL:
                return self._cmd_manual()
            if command is proto.Command.MANUAL_CONTROL:
                return self._cmd_manual_control(args)
            if command is proto.Command.AUTO:
                return self._cmd_auto()
            return CommandResult.rejected(f"unhandled command {command.value}")
        except USVError as exc:
            self.logger.warning(
                "link", "ground command failed", command=command.value, error=str(exc)
            )
            return CommandResult.rejected(str(exc))
        except Exception as exc:  # noqa: BLE001 — an ACK is always owed
            self.logger.error(
                "link", "ground command raised", command=command.value, error=str(exc)
            )
            return CommandResult.error(str(exc))

    def _cmd_load_mission(self, args: dict[str, Any]) -> CommandResult:
        assert self.logger is not None
        filename = args.get("filename")
        if not isinstance(filename, str) or not filename:
            return CommandResult.rejected("LOAD_MISSION requires args.filename")
        link = self._link
        if link is None:
            return CommandResult.rejected("link is disabled")
        path = link.inbound_path(filename)
        if path is None or not path.is_file():
            return CommandResult.rejected(
                f"boundary file '{filename}' was not uploaded — upload it first"
            )
        if self.state in (AppLifecycleState.ARMED, AppLifecycleState.RUNNING):
            return CommandResult.rejected(
                "cannot load a mission while the boat is armed or running; "
                "ABORT first"
            )
        line_spacing_m: float | None = None
        raw_spacing = args.get("line_spacing_m")
        if raw_spacing is not None:
            try:
                line_spacing_m = float(raw_spacing)
            except (TypeError, ValueError):
                return CommandResult.rejected("LOAD_MISSION line_spacing_m must be a number")
            if not math.isfinite(line_spacing_m) or not 1.0 <= line_spacing_m <= 200.0:
                return CommandResult.rejected(
                    "LOAD_MISSION line_spacing_m must be between 1 and 200 m"
                )
        mission = self.load_mission_from_kml(path, line_spacing_m=line_spacing_m)
        self._mission_loaded_boundary = path
        self.logger.info(
            "link",
            "mission loaded from uploaded boundary",
            filename=filename,
            mission_id=mission.id,
            waypoints=len(mission.waypoints),
            line_spacing_m=mission.line_spacing_m,
        )
        return CommandResult.ok_result(
            f"loaded {len(mission.waypoints)} waypoints "
            f"(spacing {mission.line_spacing_m:.1f}m)"
        )

    def _cmd_start(self) -> CommandResult:
        """Acquire home, arm, and run the loaded mission on a new thread."""
        assert self.logger is not None
        # Manual control owns the thrusters. Starting a mission on top of it
        # would give two control loops the same outputs, so refuse until the
        # operator explicitly releases manual with AUTO.
        if self._manual_requested or (
            self._manual is not None and self._manual.active
        ):
            return CommandResult.rejected(
                "release manual control (AUTO) before starting a mission"
            )
        link = self._link
        if link is not None and self.config is not None:
            if self.config.link.require_link_before_arm and not link.is_connected:
                state = link.link_state.value
                return CommandResult.rejected(
                    f"refusing to start: no ground station in contact (link={state})"
                )
        if self.mission is None:
            return CommandResult.rejected(
                "no mission loaded — send LOAD_MISSION with an uploaded KML first"
            )
        # The reservation MUST be taken under ``_control_lock`` and BEFORE the
        # thread starts, not inside it. A retransmitted START (or an
        # impatient operator) would otherwise race two threads past the check
        # and arm the boat twice, and a concurrent PAUSE could observe a
        # False flag and try to apply itself while the boat is arming.
        with self._control_lock:
            if self._control_thread_running:
                return CommandResult.rejected("a mission thread is already running")
            self._control_thread_running = True

        thread = threading.Thread(
            target=self._run_commanded_mission,
            args=(True,),
            name="usv-remote-mission",
            daemon=True,
        )
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001 — roll the reservation back
            with self._control_lock:
                self._control_thread_running = False
            return CommandResult.error(f"could not start the mission thread: {exc}")
        return CommandResult.ok_result(
            "mission starting: acquiring home, running pre-arm checks, then arming"
        )

    def _run_commanded_mission(self, claimed: bool = True) -> None:
        """Mission body for a ground-initiated START. Never raises.

        ``claimed`` records that the caller already set
        ``_control_thread_running``; a ``False`` means this thread does not
        own the flag and must not clear it.
        """
        assert self.logger is not None
        if claimed:
            self._control_thread_running = True
        try:
            home = self.acquire_home()
            self.logger.info(
                "link",
                "home acquired for remote mission",
                lat=home.latitude,
                lon=home.longitude,
                samples=home.num_samples,
                std_dev_m=home.std_dev_m,
            )
            failures = self.pre_arm_checks()
            if failures:
                detail = "; ".join(failures)
                self.logger.error("link", "remote mission pre-arm failed", detail=detail)
                self._notify(proto.EventLevel.CRITICAL, "safety",
                             f"Pre-arm checks FAILED: {detail}")
                return
            self.build_executor()
            self.arm()
            self._notify(
                proto.EventLevel.INFO,
                "mission",
                f"ARMED — running {len(self.mission.waypoints)} waypoints",  # type: ignore[union-attr]
            )
            self.run_mission()
            self._notify(
                proto.EventLevel.INFO,
                "mission",
                f"Mission finished in state {self.state.value}",
            )
        except USVError as exc:
            self.logger.error("link", "remote mission failed", error=str(exc))
            self._notify(proto.EventLevel.CRITICAL, "mission", f"Mission failed: {exc}")
        except Exception as exc:  # noqa: BLE001 — the RX thread must not see this
            self.logger.error("link", "remote mission crashed", error=str(exc))
            self._notify(
                proto.EventLevel.CRITICAL, "mission", f"Mission crashed: {exc}"
            )
        finally:
            if claimed:
                with self._control_lock:
                    self._control_thread_running = False
            self._maybe_start_requested_manual()

    def _cmd_set_param(self, args: dict[str, Any]) -> CommandResult:
        """Adjust an allow-listed runtime parameter.

        Deliberately narrow. Anything that changes the survey geometry
        (line spacing, orientation, margin) requires a re-plan, so the
        operator must re-upload and reload the mission instead.
        """
        assert self.logger is not None
        if self.config is None or not self.config.link.allow_param_override:
            return CommandResult.rejected("SET_PARAM is disabled by configuration")
        key = args.get("key")
        if not isinstance(key, str):
            return CommandResult.rejected("SET_PARAM requires args.key")
        try:
            value = float(args.get("value", "nan"))
        except (TypeError, ValueError):
            return CommandResult.rejected(f"value for {key!r} is not a number")
        if not math.isfinite(value):
            return CommandResult.rejected("value must be a finite number")

        # key -> (getter, setter, min, max)
        allowed: dict[str, tuple[Any, Any, float, float]] = {
            "mission.planned_speed_mps": (
                lambda: self.config.mission.planned_speed_mps,  # type: ignore[union-attr]
                lambda v: setattr(self.config.mission, "planned_speed_mps", v),  # type: ignore[union-attr]
                0.2,
                5.0,
            ),
            "control.max_thrust_pct": (
                lambda: self.config.control.max_thrust_pct,  # type: ignore[union-attr]
                lambda v: setattr(self.config.control, "max_thrust_pct", v),  # type: ignore[union-attr]
                0.0,
                100.0,
            ),
            "control.loop_rate_hz": (
                lambda: self.config.control.loop_rate_hz,  # type: ignore[union-attr]
                lambda v: setattr(self.config.control, "loop_rate_hz", v),  # type: ignore[union-attr]
                1.0,
                50.0,
            ),
            "link.telemetry_rate_hz": (
                lambda: self.config.link.telemetry_rate_hz,  # type: ignore[union-attr]
                lambda v: self._link.set_telemetry_rate(v)  # type: ignore[union-attr]
                if self._link is not None
                else None,
                0.5,
                20.0,
            ),
        }
        entry = allowed.get(key)
        if entry is None:
            return CommandResult.rejected(
                f"{key!r} is not remotely adjustable; allowed: "
                f"{', '.join(sorted(allowed))}"
            )
        getter, setter, lo, hi = entry
        if not lo <= value <= hi:
            return CommandResult.rejected(
                f"{key}={value} is out of range [{lo}, {hi}]"
            )
        # The telemetry-rate setter is the only one that can legitimately fail
        # (it refuses while link is disabled), and it reports failure by
        # returning False. Plain attribute assignment returns None, which is
        # success — so the check must be on an explicit False, never on None.
        if setter(value) is False:
            return CommandResult.rejected(
                f"{key} cannot be changed right now (link is disabled)"
            )
        applied = getter()
        self.logger.info(
            "link",
            "runtime parameter overridden",
            key=key,
            requested=value,
            applied=applied,
        )
        self._notify(
            proto.EventLevel.INFO,
            "link",
            f"Parameter {key} is now {applied}",
        )
        return CommandResult.ok_result(f"{key} = {applied}")

    # ------------------------------------------------------------------ #
    # Attended manual control
    # ------------------------------------------------------------------ #
    def _manual_limits(self) -> ManualLimits:
        assert self.config is not None
        link = self.config.link
        return ManualLimits(
            max_throttle_pct=link.manual_max_throttle_pct,
            max_steering_pct=link.manual_max_steering_pct,
            ramp_rate_pct_per_s=link.manual_ramp_rate_pct_per_s,
            command_timeout_s=link.manual_command_timeout_s,
        )

    def _cmd_manual(self) -> CommandResult:
        """Enter attended manual control.

        Two cases, both explicit:

        * Nothing is running: start the manual loop now.
        * A mission loop is running: zero thrust, queue a SAFE_HOLD, and let
          the mission thread finish unwinding. The manual loop starts from the
          mission thread's ``finally`` block, so two control loops can never
          own the thrusters at once.
        """
        assert self.logger is not None
        link = self._link
        if self.thrusters is None:
            return CommandResult.rejected("manual control needs a thruster interface")
        if link is not None and not link.is_connected:
            return CommandResult.rejected(
                f"refusing manual control: no ground station in contact "
                f"(link={link.link_state.value})"
            )
        if self._manual is not None and self._manual.active:
            return CommandResult.ok_result("already in manual control")

        with self._control_lock:
            running = self._control_thread_running
            if running:
                self._manual_requested = True
        if running:
            # request_control zeroes thrust inline and queues the state
            # transition for the mission thread's next tick.
            self.request_control(
                ControlAction.SAFE_HOLD, "manual takeover requested"
            )
            self.logger.warning(
                "manual", "manual takeover requested while mission running"
            )
            return CommandResult.ok_result(
                "holding the mission; manual control starts when the boat is stopped"
            )

        self._start_manual()
        return CommandResult.ok_result("manual control active")

    def _start_manual(self) -> None:
        assert self.logger is not None
        if self._manual is not None and self._manual.active:
            return
        if self.thrusters is None:
            self._manual_requested = False
            return
        self._manual = ManualController(
            self.thrusters,
            self._manual_limits(),
            on_timeout=self._on_manual_timeout,
        )
        self._manual_requested = False
        self.state = AppLifecycleState.MANUAL
        self._manual.start()
        self.logger.warning("manual", "attended manual control ACTIVE")
        self._notify(
            proto.EventLevel.WARNING,
            "manual",
            "MANUAL CONTROL ACTIVE — thrusters are driven by the operator",
        )

    def _maybe_start_requested_manual(self) -> None:
        """Start a pending takeover after the mission loop has exited."""
        with self._control_lock:
            requested = self._manual_requested
            running = self._control_thread_running
        if requested and not running:
            self._start_manual()

    def _cmd_manual_control(self, args: dict[str, Any]) -> CommandResult:
        assert self.logger is not None
        manual = self._manual
        if manual is None or not manual.active:
            return CommandResult.rejected(
                "manual setpoint refused: send MANUAL first"
            )
        try:
            throttle, steering = proto.validate_manual_args(args)
        except proto.ProtocolError as exc:
            return CommandResult.rejected(str(exc))
        applied = manual.set_command(throttle, steering)
        return CommandResult.ok_result(
            f"manual throttle={applied[0]:.0f}% steering={applied[1]:.0f}%"
        )

    def _cmd_auto(self) -> CommandResult:
        assert self.logger is not None
        if self._manual is None or not self._manual.active:
            self._manual_requested = False
            if self.state == AppLifecycleState.MANUAL:
                self.state = AppLifecycleState.READY
            return CommandResult.ok_result("already in automatic control")
        self._stop_manual("operator returned to automatic control")
        self.state = AppLifecycleState.READY
        self._notify(
            proto.EventLevel.INFO, "manual", "AUTO — manual control released"
        )
        return CommandResult.ok_result("automatic control restored; thrust stopped")

    def _stop_manual(self, reason: str) -> None:
        self._manual_requested = False
        manual = self._manual
        if manual is not None:
            manual.stop(reason)
        if self.state == AppLifecycleState.MANUAL:
            self.state = AppLifecycleState.READY
        if self.logger is not None:
            self.logger.warning("manual", "manual control stopped", reason=reason)

    def _on_manual_timeout(self) -> None:
        """Called from the manual thread when setpoints stop arriving."""
        if self.logger is not None:
            self.logger.error(
                "safety",
                "manual control timed out — thrust stopped",
                timeout_s=(
                    self.config.link.manual_command_timeout_s
                    if self.config is not None
                    else -1.0
                ),
            )
        self.state = AppLifecycleState.READY
        self._notify(
            proto.EventLevel.CRITICAL,
            "safety",
            "MANUAL CONTROL TIMED OUT — thrust stopped; send MANUAL to resume",
        )

    def _on_link_lost(self, action: LossAction, reason: str) -> None:
        """Failsafe response to losing the ground station.

        Called on the link monitor thread. Only the thrust write happens
        inline; the state transition is queued for the control loop, exactly
        like a commanded PAUSE. That keeps the executor single-threaded while
        still stopping thrust within milliseconds of the link dropping.
        """
        assert self.logger is not None
        self.logger.error(
            "safety",
            "ground station supervision lost",
            action=action.value,
            reason=reason,
        )
        # Manual control is only safe while a human is connected. Drop it
        # before applying the configured loss action.
        if self._manual is not None and self._manual.active:
            self._stop_manual(f"link lost: {reason}")
        if action is LossAction.NONE:
            return
        mapped = (
            ControlAction.SAFE_HOLD
            if action is LossAction.SAFE_HOLD
            else ControlAction.RETURN_HOME
        )
        result = self.request_control(
            mapped, f"link lost: {reason}"
        )
        if not result.ok:
            self.logger.error(
                "safety",
                "link-loss failsafe could not be applied",
                action=action.value,
                detail=result.detail,
            )
        # If nothing is running, the queued action could not apply (no
        # executor yet), so say so plainly rather than pretending.
        if self.executor is None:
            self.logger.warning(
                "safety",
                "link lost with no executor built — thrusters stopped, "
                "no state transition needed",
                action=action.value,
            )

    # ------------------------------------------------------------------ #
    # Control request queue
    # ------------------------------------------------------------------ #
    def request_control(self, action: ControlAction | str, reason: str = "") -> CommandResult:
        """Queue an operator control action for the mission thread.

        Thread-safe; callable from the link RX thread, a signal handler or
        the local console. Thrust is zeroed inline for any motion-reducing
        action so the physical response is immediate even though the state
        transition waits for the next control tick.
        """
        assert self.logger is not None
        try:
            act = ControlAction(action)
        except ValueError:
            return CommandResult.rejected(f"unknown control action {action!r}")

        # RESUME is not a stop verb, so it would leave the manual loop running
        # while telling the executor to drive again. Require an explicit AUTO
        # first; the operator should not have to guess which controller wins.
        if (
            act is ControlAction.RESUME
            and self._manual is not None
            and self._manual.active
        ):
            return CommandResult.rejected(
                "release manual control (AUTO) before resuming the mission"
            )

        # Any autonomous/safety verb takes the boat out of attended manual
        # control. Leaving a manual loop running underneath a HOLD would let
        # the two controllers fight over the thrusters.
        if act in _IMMEDIATE_STOP_ACTIONS and self._manual is not None:
            if self._manual.active:
                self._stop_manual(f"{act.value}: {reason or 'operator command'}")

        if act in _IMMEDIATE_STOP_ACTIONS and self.thrusters is not None:
            try:
                self.thrusters.stop()
            except Exception as exc:  # noqa: BLE001 — never fail a safety command here
                self.logger.error(
                    "safety", "inline thrust stop failed", action=act.value, error=str(exc)
                )

        with self._control_lock:
            running = self._control_thread_running
            if running:
                self._pending_control.append((act, reason))

        if not running:
            return self._apply_control(act, reason)

        self.logger.info(
            "mission", "control action queued", action=act.value, reason=reason
        )
        queued_note = (
            "queued; thrust zeroed now, state changes on the next control tick"
            if act in _IMMEDIATE_STOP_ACTIONS
            else "queued for the next control tick"
        )
        return CommandResult.ok_result(queued_note)

    def _drain_control(self) -> None:
        """Apply queued control actions. Mission thread only."""
        with self._control_lock:
            if not self._pending_control:
                return
            pending, self._pending_control = self._pending_control, []
        for act, reason in pending:
            self._apply_control(act, reason)

    def _apply_control(self, act: ControlAction, reason: str) -> CommandResult:
        """Execute a control action against the executor. Must be called
        from the thread that owns the executor (the mission thread, or any
        single thread when no mission is running)."""
        assert self.logger is not None
        ex = self.executor
        if ex is None:
            # A stop verb is still meaningful with no mission loaded: manual
            # control may be the only thing running, and the operator pressing
            # HOLD/ABORT must get an ACK that says "stopped", not a rejection
            # that makes a working button look broken. Thrust has already been
            # zeroed and manual control released by ``request_control``.
            if act in _IMMEDIATE_STOP_ACTIONS and act is not ControlAction.RETURN_HOME:
                self._notify(
                    proto.EventLevel.INFO,
                    "safety",
                    f"{act.value} — thrust stopped (no mission running)",
                )
                return CommandResult.ok_result(
                    f"{act.value}: thrust stopped; no mission is running"
                )
            return CommandResult.rejected(
                f"{act.value} needs a loaded mission and an armed plan; "
                f"load a mission and arm first"
            )
        try:
            if act is ControlAction.PAUSE:
                ex.pause()
            elif act is ControlAction.RESUME:
                ex.resume()
            elif act is ControlAction.RETURN_HOME:
                ex.request_return_home(reason or "operator return home")
            elif act is ControlAction.ABORT:
                ex.abort(reason or "operator abort")
            elif act is ControlAction.SAFE_HOLD:
                ex.safe_hold(reason or "operator hold")
            else:  # pragma: no cover - ControlAction is exhaustive
                return CommandResult.rejected(f"unhandled action {act.value}")
        except ValueError as exc:
            # Illegal state transition: report it, never crash the RX thread.
            return CommandResult.rejected(str(exc))
        self._notify(
            proto.EventLevel.INFO,
            "mission",
            f"{act.value}" + (f" — {reason}" if reason else ""),
        )
        return CommandResult.ok_result(
            f"{act.value} applied; state={ex.state.value}"
        )

    def _notify(self, level: proto.EventLevel, subsystem: str, message: str) -> None:
        link = self._link
        if link is not None:
            link.emit_event(level, subsystem, message)

    # ------------------------------------------------------------------ #
    # Phase 2: Mission Preparation
    # ------------------------------------------------------------------ #
    def load_mission_from_kml(
        self, boundary_kml_path: str | Path, line_spacing_m: float | None = None
    ) -> Mission:
        assert self.config is not None and self.logger is not None
        line_spacing_m = line_spacing_m or self.config.mission.line_spacing_m

        raw_points = parse_kml_polygon(boundary_kml_path)
        _validate_boundary_coords(raw_points)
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

        # Publish the plan where the file server can GET it. The console uses
        # this to draw exactly what the boat will execute; if the link is off
        # (bench/offline mode) the local copy is still written above.
        link = self._link
        if link is not None:
            try:
                plan_bytes = planned_path.read_bytes()
            except OSError as exc:
                self.logger.warning(
                    "application", "could not read planned KML for publishing",
                    error=str(exc),
                )
            else:
                plan_name = f"plan_{mission.id}.kml"
                published = link.publish_file(plan_name, plan_bytes)
                self.logger.info(
                    "application",
                    "planned KML published for download",
                    filename=plan_name,
                    available=published is not None,
                    bytes=len(plan_bytes),
                )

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
        failures.extend(self.link_pre_arm_failures())
        return failures

    def link_pre_arm_failures(self) -> list[str]:
        """Refuse to arm when the supervising ground station is not there.

        This is the gate that makes the remote architecture safe rather than
        merely convenient: with ``require_link_before_arm`` on, the boat
        cannot be armed by a stale or spoofed command while nobody is
        actually watching it.
        """
        if self.config is None or not self.config.link.enabled:
            return []
        if not self.config.link.require_link_before_arm:
            return []
        link = self._link
        if link is None:
            return ["ground station link not initialised"]
        if link.is_connected:
            return []
        return [
            (
                f"ground station not in contact (link={link.link_state.value}) — "
                f"the boat will not arm unsupervised"
            )
        ]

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
            turn_deadband_pct=self.config.control.turn_deadband_pct,
            cte_gain=self.config.control.cte_gain,
            max_cross_track_correction_pct=(
                self.config.control.max_cross_track_correction_pct
            ),
            transition_heading_threshold_deg=(
                self.config.control.transition_heading_threshold_deg
            ),
            transition_forward_pct=self.config.control.transition_forward_pct,
        )
        assert self.gnss is not None and self.thrusters is not None
        assert self.battery is not None

        control_log = ControlLoopLogger(self.mission.id, self.paths.output_dir)

        self.executor = MissionExecutor(
            self.mission,
            self.gnss,
            self.thrusters,
            self.battery,
            self.logger,
            config=cfg,
            compass=self.compass,
            home=self.home,
            control_log=control_log,
            dgps=self.dgps,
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
        # Own the executor for the duration of the loop: control requests
        # raised by the link RX thread are queued, not applied inline.
        with self._control_lock:
            self._control_thread_running = True
        try:
            for _ in range(max_steps):
                # Service operator commands (PAUSE/RESUME/RTH/ABORT/HOLD) and
                # the link-loss failsafe at the top of every iteration, so
                # the worst-case response latency is one control period.
                self._drain_control()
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
        finally:
            with self._control_lock:
                self._control_thread_running = False
            self._maybe_start_requested_manual()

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

        # Persist mission data
        if self._db is not None:
            self._db.flush()

        self.executor.close()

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

    @property
    def camera(self) -> CameraManager | None:
        """Public accessor for the camera manager."""
        return self._camera_mgr

    # ------------------------------------------------------------------ #
    # UI state provider
    # ------------------------------------------------------------------ #
    def build_display_state(self) -> MissionDisplayState:
        """Public accessor: build the current display state snapshot."""
        return self._build_display_state()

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
            d.cte_m = self.executor.cte_m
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
        manual = self._manual
        if manual is not None:
            throttle, steering, left, right = manual.output
            d.manual_active = manual.active
            d.manual_throttle_pct = throttle
            d.manual_steering_pct = steering
            d.manual_command_age_s = manual.command_age_s if manual.active else None
            d.manual_timed_out = manual.timed_out
            if manual.active:
                # The manual loop owns the thrusters while it runs; report its
                # actual output rather than the stale mission values.
                d.left_thrust_pct = left
                d.right_thrust_pct = right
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
        link = self._link
        if link is not None and link.link_state is not LinkState.CONNECTED:
            faults.append(f"link:{link.link_state.value}")
        return build_diagnostics_snapshot(
            app_state=self.state.value,
            mission_state=self.failsafe_state().value,
            gnss_healthy=self.gnss.is_healthy() if self.gnss else None,
            heading_healthy=self.compass.is_healthy() if self.compass else None,
            battery_voltage=batt_v,
            battery_current=batt_a,
            battery_percent=batt_pct,
            propulsion_healthy=self.thrusters.is_healthy() if self.thrusters else None,
            camera_healthy=self._camera_mgr.is_healthy() if self._camera_mgr else None,
            active_faults=faults,
            loop_dt_mean_ms=mean_ms,
            loop_dt_max_ms=max_ms,
        )

    def link_diagnostics(self) -> dict[str, Any]:
        """Verbose link counters for the operator's diagnostics panel."""
        if self._link is None:
            return {"enabled": False}
        return {"enabled": True, **self._link.diagnostics()}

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
            except Exception:  # noqa: BLE001 — force shutdown regardless
                pass
        # Stop the link before the UI/camera so the operator's last telemetry
        # frame already shows thrust zeroed, and so no command can arrive
        # after propulsion has been shut down.
        if self._link is not None:
            try:
                self._link.stop()
            except Exception:  # noqa: BLE001 — force shutdown regardless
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
            except Exception:  # noqa: BLE001 — force shutdown regardless
                pass
        if self.executor is not None:
            try:
                self.executor.close()
            except Exception:  # noqa: BLE001 — force shutdown regardless
                pass
        if self._db is not None:
            self._db.close()
        if self.logger:
            self.logger.info("application", "shutdown", final_state=self.state.value)
            # Release the rotating log file handle: without this, Windows
            # cannot delete the output directory and a power cut on the Pi
            # loses the last buffered lines.
            try:
                self.logger.close()
            except Exception:  # noqa: BLE001 — force shutdown regardless
                pass
        self.state = AppLifecycleState.SHUTDOWN


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    from usv.gis.coords import haversine_m

    return haversine_m(lat1, lon1, lat2, lon2)


def _validate_boundary_coords(points: list[tuple[float, float]]) -> None:
    """Reject survey-boundary coordinates outside valid WGS84 ranges.

    Prevents a broken/mis-projected boundary from reaching mission planning
    — critical safety validation before a real boat plans a survey.
    """
    for lat, lon in points:
        if not (-90.0 <= lat <= 90.0):
            raise MissionValidationError(
                f"Survey boundary latitude out of range: {lat} (must be -90..90)"
            )
        if not (-180.0 <= lon <= 180.0):
            raise MissionValidationError(
                f"Survey boundary longitude out of range: {lon} (must be -180..180)"
            )
