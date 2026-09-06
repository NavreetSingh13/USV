"""Configuration schema and YAML loader with validation.

Config is versioned so future schema changes can be migrated explicitly
rather than silently breaking on old config files in the field.
"""

from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

import yaml

from usv.exceptions import ConfigError

CONFIG_SCHEMA_VERSION = 3


@dataclass
class GNSSConfig:
    port: str = "/dev/ttyAMA0"
    baud: int = 115200
    timeout_s: float = 1.0
    max_fix_age_s: float = 3.0
    min_satellites: int = 6
    max_hdop: float = 2.5
    min_fix_quality: int = 1
    heading_valid: bool = False
    position_freshness_s: float = 1.0
    update_rate_hz: float = 10.0


@dataclass
class HomeAcquisitionConfig:
    min_samples: int = 50
    max_duration_s: float = 60.0
    max_std_dev_m: float = 5.0
    min_satellites: int = 6
    max_hdop: float = 2.5
    sample_interval_s: float = 0.2
    min_fix_quality: int = 1


@dataclass
class ThrusterConfig:
    left_esc_output: int = 0
    right_esc_output: int = 1
    pwm_frequency_hz: int = 50
    min_pulse_us: int = 1100
    neutral_pulse_us: int = 1500
    max_pulse_us: int = 1900
    startup_pulse_us: int = 1500
    ramp_rate_pct_per_s: float = 100.0
    max_allowed_command_pct: float = 100.0
    command_timeout_s: float = 0.5
    neutral_timeout_s: float = 1.0
    motor_invert_left: bool = False
    motor_invert_right: bool = False
    mixing_mode: str = "differential"
    calibration_pulse_us: int = 1500
    watchdog_enabled: bool = True
    pwm_backend: str = "pigpio"  # "pigpio" | "simulated" (tests/bench)


@dataclass
class EchoSounderConfig:
    port: str = "/dev/ttyUSB0"
    baud: int = 9600
    timeout_s: float = 1.0
    max_sample_age_s: float = 2.0
    protocol: str = "nmea"  # "nmea" | "nmea_dpt" | "nmea_dbt" | "generic"


@dataclass
class BatteryConfig:
    i2c_bus: int = 1
    i2c_address: int = 0x40
    device: str = "ina226"  # "ina226" | "generic" (unimplemented)
    shunt_resistance_ohm: float = 0.002  # MUST match physical shunt
    max_expected_current_a: float = 60.0
    i2c_speed_hz: int = 100_000
    voltage_min_v: float = 18.0
    voltage_max_v: float = 25.2
    warning_threshold_v: float = 21.0
    critical_threshold_v: float = 19.5
    hysteresis_v: float = 0.5
    min_recovery_threshold_v: float = 21.5
    debounce_duration_s: float = 2.0
    low_current_draw_a: float = 0.0


@dataclass
class CompassConfig:
    enabled: bool = False
    port: str = "/dev/ttyUSB1"
    baud: int = 4800
    timeout_s: float = 1.0
    protocol: str = "nmea_hdt"  # "nmea_hdt" | "nmea_hdg" | "nmea" (both)
    max_age_s: float = 1.0


@dataclass
class EStopConfig:
    enabled: bool = True
    gpio_pin: int = 17  # BCM GPIO — MUST match physical wiring
    active_low: bool = True
    debounce_s: float = 0.05


@dataclass
class ControlConfig:
    heading_kp: float = 1.2
    heading_ki: float = 0.02
    heading_kd: float = 0.15
    loop_rate_hz: float = 10.0
    max_thrust_pct: float = 80.0
    speed_kp: float = 0.6
    speed_ki: float = 0.01
    speed_kd: float = 0.05
    turn_kp: float = 1.5
    turn_ki: float = 0.03
    turn_kd: float = 0.1
    forward_gain: float = 1.0
    steering_gain: float = 1.0
    max_forward_pct: float = 80.0
    max_turn_pct: float = 60.0
    ramp_rate_pct_per_s: float = 100.0


@dataclass
class MissionConfig:
    line_spacing_m: float = 5.0
    planned_speed_mps: float = 1.5
    waypoint_capture_radius_m: float = 1.5
    survey_orientation_deg: float = 0.0
    min_segment_length_m: float = 5.0
    turn_radius_m: float = 3.0
    boundary_margin_m: float = 2.0
    waypoint_tolerance_m: float = 1.5
    return_home_tolerance_m: float = 3.0
    max_mission_duration_s: float = 3600.0


@dataclass
class CameraConfig:
    enabled: bool = True
    resolution_width: int = 1280
    resolution_height: int = 720
    fps: int = 15
    preview_enabled: bool = True
    record_enabled: bool = True
    record_directory: str = "./output/video"
    health_timeout_s: float = 5.0


@dataclass
class LoggingConfig:
    directory: str = "./logs"
    max_file_mb: int = 20
    backup_count: int = 10
    level: str = "INFO"


@dataclass
class TelemetryConfig:
    host: str = "0.0.0.0"
    port: int = 14550
    send_rate_hz: float = 2.0
    enabled: bool = False


@dataclass
class DatabaseConfig:
    directory: str = "./database"
    filename: str = "usv.db"
    enabled: bool = True
    batch_size: int = 100


@dataclass
class SafetyConfig:
    watchdog_period_s: float = 0.5
    gnss_timeout_s: float = 5.0
    echo_sounder_timeout_s: float = 5.0
    comms_timeout_s: float = 10.0
    battery_warning_threshold_v: float = 21.0
    battery_critical_threshold_v: float = 19.5
    battery_hysteresis_v: float = 0.5
    max_cpu_temperature_c: float = 80.0
    min_storage_free_mb: float = 100.0
    heading_timeout_s: float = 5.0
    camera_timeout_s: float = 5.0
    mission_timeout_s: float = 3600.0
    heartbeat_timeout_s: float = 2.0
    estop_active: bool = False
    gnss_stale_timeout_s: float = 3.0


@dataclass
class SimulationConfig:
    enabled: bool = False
    seed: int = 42
    gnss_noise_m: float = 1.5
    heading_noise_deg: float = 1.0
    position_noise_m: float = 1.0
    depth_base_m: float = 5.0
    depth_variation_m: float = 2.0
    battery_drain_rate_vs: float = 0.00002
    battery_voltage_start_v: float = 24.0
    max_speed_mps: float = 2.0
    turn_rate_dps_per_pct: float = 3.0
    dt_default_s: float = 0.1


@dataclass
class UISConfig:
    enabled: bool = True
    mode: str = "headless"  # "headless" | "gui"
    refresh_rate_hz: float = 5.0


@dataclass
class AppConfig:
    schema_version: int = CONFIG_SCHEMA_VERSION
    gnss: GNSSConfig = field(default_factory=GNSSConfig)
    home_acquisition: HomeAcquisitionConfig = field(
        default_factory=HomeAcquisitionConfig
    )
    thrusters: ThrusterConfig = field(default_factory=ThrusterConfig)
    echo_sounder: EchoSounderConfig = field(default_factory=EchoSounderConfig)
    battery: BatteryConfig = field(default_factory=BatteryConfig)
    compass: CompassConfig = field(default_factory=CompassConfig)
    estop: EStopConfig = field(default_factory=EStopConfig)
    control: ControlConfig = field(default_factory=ControlConfig)
    mission: MissionConfig = field(default_factory=MissionConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    simulation: SimulationConfig = field(default_factory=SimulationConfig)
    ui: UISConfig = field(default_factory=UISConfig)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        for f in fields(self):
            val = getattr(self, f.name)
            if is_dataclass(val):
                d[f.name] = {sub.name: getattr(val, sub.name) for sub in fields(val)}
            else:
                d[f.name] = val
        return d


def _build_dataclass(cls, data: dict[str, Any] | None | Any):
    data = data or {}
    kwargs: dict[str, Any] = {}
    for f in fields(cls):
        if isinstance(data, dict) and f.name in data:
            value = data[f.name]
            if isinstance(value, dict):
                ftype = f.type
                target = None
                # Resolve the class if it's a string annotation
                if isinstance(ftype, str):
                    target = _schema_types.get(ftype)
                elif isinstance(ftype, type) and is_dataclass(ftype):
                    target = ftype
                if target is not None:
                    value = _build_dataclass(target, value)
            kwargs[f.name] = value
    return cls(**kwargs)


_schema_types = {
    "GNSSConfig": GNSSConfig,
    "HomeAcquisitionConfig": HomeAcquisitionConfig,
    "ThrusterConfig": ThrusterConfig,
    "EchoSounderConfig": EchoSounderConfig,
    "BatteryConfig": BatteryConfig,
    "CompassConfig": CompassConfig,
    "EStopConfig": EStopConfig,
    "ControlConfig": ControlConfig,
    "MissionConfig": MissionConfig,
    "CameraConfig": CameraConfig,
    "LoggingConfig": LoggingConfig,
    "TelemetryConfig": TelemetryConfig,
    "DatabaseConfig": DatabaseConfig,
    "SafetyConfig": SafetyConfig,
    "SimulationConfig": SimulationConfig,
    "UISConfig": UISConfig,
}


def load_config(path: str | Path) -> AppConfig:
    """Load and validate YAML config files into an AppConfig instance.

    Reads the base file at `path`, then layers any section override files
    that exist in the same directory:
      hardware.yaml -> thrusters/gnss/echo_sounder/battery/home_acquisition
      navigation.yaml -> control/mission
      mission.yaml -> mission
      battery.yaml -> battery
      camera.yaml -> camera
      logging.yaml -> logging
      telemetry.yaml -> telemetry
      safety.yaml -> safety

    Raises ConfigError on missing file, malformed YAML, or an unsupported
    schema_version.
    """
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")

    def _load_yaml(p: Path) -> dict[str, Any]:
        try:
            raw = yaml.safe_load(p.read_text())
        except yaml.YAMLError as e:
            raise ConfigError(f"Malformed YAML in {p}: {e}") from e
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            raise ConfigError(
                f"Config root must be a mapping, got {type(raw).__name__} in {p}"
            )
        return raw

    merged: dict[str, Any] = _load_yaml(path)

    # Layer section overrides from sibling files in the config directory.
    section_overrides = {
        "hardware.yaml": (
            "gnss",
            "home_acquisition",
            "thrusters",
            "echo_sounder",
            "battery",
        ),
        "navigation.yaml": ("control", "mission"),
        "mission.yaml": ("mission",),
        "battery.yaml": ("battery",),
        "camera.yaml": ("camera",),
        "logging.yaml": ("logging",),
        "telemetry.yaml": ("telemetry",),
        "safety.yaml": ("safety",),
        "simulation.yaml": ("simulation",),
    }
    for fname, sections in section_overrides.items():
        override_path = path.parent / fname
        if override_path.exists():
            overrides = _load_yaml(override_path)
            for sec in sections:
                if isinstance(overrides.get(sec), dict):
                    merged.setdefault(sec, {})
                    merged[sec].update(overrides[sec])

    if not isinstance(merged, dict):
        raise ConfigError(f"Config root must be a mapping, got {type(merged).__name__}")

    version = merged.get("schema_version", CONFIG_SCHEMA_VERSION)
    if version != CONFIG_SCHEMA_VERSION:
        raise ConfigError(
            f"Unsupported config schema_version {version}; expected {CONFIG_SCHEMA_VERSION}"
        )

    try:
        cfg = AppConfig(
            schema_version=version,
            gnss=_build_dataclass(GNSSConfig, merged.get("gnss")),
            home_acquisition=_build_dataclass(
                HomeAcquisitionConfig, merged.get("home_acquisition")
            ),
            thrusters=_build_dataclass(ThrusterConfig, merged.get("thrusters")),
            echo_sounder=_build_dataclass(
                EchoSounderConfig, merged.get("echo_sounder")
            ),
            battery=_build_dataclass(BatteryConfig, merged.get("battery")),
            compass=_build_dataclass(CompassConfig, merged.get("compass")),
            estop=_build_dataclass(EStopConfig, merged.get("estop")),
            control=_build_dataclass(ControlConfig, merged.get("control")),
            mission=_build_dataclass(MissionConfig, merged.get("mission")),
            camera=_build_dataclass(CameraConfig, merged.get("camera")),
            logging=_build_dataclass(LoggingConfig, merged.get("logging")),
            telemetry=_build_dataclass(TelemetryConfig, merged.get("telemetry")),
            database=_build_dataclass(DatabaseConfig, merged.get("database")),
            safety=_build_dataclass(SafetyConfig, merged.get("safety")),
            simulation=_build_dataclass(SimulationConfig, merged.get("simulation")),
            ui=_build_dataclass(UISConfig, merged.get("ui")),
        )
    except TypeError as e:
        raise ConfigError(f"Invalid config field in {path}: {e}") from e

    return cfg
