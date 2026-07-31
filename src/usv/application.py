"""Application layer: the single place every subsystem is wired together.

This is intentionally the *only* module that knows about all subsystems
at once (config, logging, HAL, GIS, mission, control, safety, diagnostics).
Everything below it stays layered and ignorant of its neighbors, per the
design spec's layered-architecture requirement. If you're looking for
"where does the program actually start," it's here and in `main.py`.

Lifecycle implemented (subset of the full BOOT..SHUTDOWN spec — the states
not yet wired to real behavior, e.g. MISSION_PAUSED resume-from-disk, are
noted inline as extension points):

    BOOT -> INITIALIZING -> SELF_TEST -> READY -> MISSION_LOADED
         -> RUNNING -> COMPLETED -> SHUTDOWN
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

from usv.config import AppConfig, load_config
from usv.diagnostics import HealthMonitor
from usv.exceptions import USVError
from usv.gis import parse_kml_polygon, validate_and_repair_polygon, write_mission_kml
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
from usv.models import Mission, VehicleState


class AppLifecycleState(str, Enum):
    BOOT = "BOOT"
    INITIALIZING = "INITIALIZING"
    SELF_TEST = "SELF_TEST"
    READY = "READY"
    MISSION_LOADED = "MISSION_LOADED"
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


class Application:
    """Owns startup, mission execution, and shutdown.

    Runs against SimulatedHardware today. Swapping in real drivers (RPi.GPIO
    / pyserial / smbus2-backed classes implementing the same hal.interfaces
    Protocols) is a one-line change in `_init_hardware` — nothing above the
    HAL needs to change, which is the entire point of the HAL boundary.
    """

    def __init__(self, paths: ApplicationPaths, simulate: bool = True):
        self.paths = paths
        self.simulate = simulate
        self.state = AppLifecycleState.BOOT
        self.config: Optional[AppConfig] = None
        self.logger: Optional[StructuredLogger] = None
        self.hw: Optional[SimulatedHardware] = None
        self.executor: Optional[MissionExecutor] = None
        self.mission: Optional[Mission] = None
        self._health = HealthMonitor()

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

        self._init_hardware()
        self.state = AppLifecycleState.SELF_TEST
        self._self_test()
        self.state = AppLifecycleState.READY
        self.logger.info("application", "self-test passed, READY")

    def _init_hardware(self) -> None:
        if not self.simulate:
            # Extension point: construct real drivers here, e.g.
            #   from usv.hal.rpi import RpiGNSS, RpiThrusters, ...
            # implementing the same Protocols as the Sim* classes below.
            raise USVError(
                "Real-hardware drivers are not included in this reference "
                "implementation — run with simulate=True, or add hal/rpi.py "
                "implementations of the hal.interfaces Protocols."
            )
        self.hw = SimulatedHardware()

    def _self_test(self) -> None:
        assert self.hw is not None
        checks = {
            "gnss": self.hw.gnss_healthy(),
            "echo_sounder": self.hw.echo_healthy(),
        }
        for subsystem, ok in checks.items():
            if ok:
                self._health.record_ok(subsystem)
            else:
                self._health.record_fault(subsystem, "self-test failed")
        if self._health.has_critical_fault():
            self.state = AppLifecycleState.ABORTED
            raise USVError("Self-test failed; aborting startup")

    # ------------------------------------------------------------------ #
    # Phase 2: Mission Preparation
    # ------------------------------------------------------------------ #
    def load_mission_from_kml(self, boundary_kml_path: str | Path, line_spacing_m: Optional[float] = None) -> Mission:
        assert self.config is not None and self.logger is not None
        line_spacing_m = line_spacing_m or self.config.mission.line_spacing_m

        raw_points = parse_kml_polygon(boundary_kml_path)
        repaired = validate_and_repair_polygon(raw_points)
        mission = plan_lawnmower_path(repaired, line_spacing_m=line_spacing_m)

        planned_path = self.paths.missions_dir / "planned" / f"{mission.id}.kml"
        planned_path.parent.mkdir(parents=True, exist_ok=True)
        write_mission_kml(mission, planned_path)

        self.mission = mission
        self.state = AppLifecycleState.MISSION_LOADED
        self.logger.info(
            "application",
            "mission loaded",
            mission_id=mission.id,
            waypoint_count=len(mission.waypoints),
            planned_kml=str(planned_path),
        )
        return mission

    # ------------------------------------------------------------------ #
    # Phase 3 & 4: Mission Execution + Post-Mission
    # ------------------------------------------------------------------ #
    def run_mission(self, max_steps: int = 5000, dt: float = 0.1) -> Path:
        if self.mission is None:
            raise USVError("No mission loaded — call load_mission_from_kml() first")
        assert self.config is not None and self.logger is not None and self.hw is not None

        exec_cfg = ExecutorConfig(
            heading_kp=self.config.control.heading_kp,
            heading_ki=self.config.control.heading_ki,
            heading_kd=self.config.control.heading_kd,
            max_thrust_pct=self.config.control.max_thrust_pct,
            waypoint_capture_radius_m=self.config.mission.waypoint_capture_radius_m,
            gnss_timeout_s=self.config.safety.gnss_timeout_s,
            echo_timeout_s=self.config.safety.echo_sounder_timeout_s,
        )
        gnss, thrusters, echo, battery, estop = (
            SimGNSS(self.hw),
            SimThrusters(self.hw),
            SimEchoSounder(self.hw),
            SimBattery(self.hw),
            SimEStop(self.hw),
        )
        self.executor = MissionExecutor(
            self.mission, gnss, thrusters, echo, battery, estop, self.logger, config=exec_cfg
        )

        self.state = AppLifecycleState.RUNNING
        start_time = datetime.now(timezone.utc).isoformat()
        self.executor.start()

        terminal_states = (VehicleState.COMPLETE, VehicleState.SAFE_HOLD, VehicleState.ABORTED)
        final_state = None
        for _ in range(max_steps):
            final_state = self.executor.step(dt=dt)
            self.hw.step(thrusters.last_left, thrusters.last_right, dt)
            if final_state in terminal_states:
                break

        end_time = datetime.now(timezone.utc).isoformat()
        if final_state == VehicleState.COMPLETE:
            self.state = AppLifecycleState.COMPLETED
        elif final_state in (VehicleState.SAFE_HOLD, VehicleState.ABORTED):
            self.state = AppLifecycleState.ABORTED
        else:
            # Ran out of max_steps before reaching a terminal state — the
            # mission is still in progress, not aborted. Callers wanting a
            # full survey should raise max_steps or resume with more steps.
            self.logger.warning(
                "application",
                "max_steps reached before mission completion",
                waypoints_reached=self.executor._current_wp_index,
                waypoints_total=len(self.mission.waypoints),
            )

        report = self.executor.build_report(start_time, end_time)
        report_path = self.paths.output_dir / "reports" / f"{self.mission.id}.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        import json

        report_path.write_text(json.dumps(report.to_dict(), indent=2))
        self.logger.info(
            "application",
            "mission run complete",
            final_state=self.state.value,
            report_path=str(report_path),
        )
        return report_path

    # ------------------------------------------------------------------ #
    # Phase 5: Shutdown
    # ------------------------------------------------------------------ #
    def shutdown(self) -> None:
        if self.logger:
            self.logger.info("application", "shutdown", final_state=self.state.value)
        self.state = AppLifecycleState.SHUTDOWN
