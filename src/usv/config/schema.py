"""Configuration schema and YAML loader with validation.

Config is versioned so future schema changes can be migrated explicitly
rather than silently breaking on old config files in the field.
"""
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from usv.exceptions import ConfigError

CONFIG_SCHEMA_VERSION = 1


@dataclass
class GNSSConfig:
    port: str = "/dev/ttyAMA0"
    baud: int = 115200
    timeout_s: float = 1.0
    max_fix_age_s: float = 3.0


@dataclass
class ThrusterConfig:
    pwm_channel_left: int = 0
    pwm_channel_right: int = 1
    pwm_frequency_hz: int = 50
    min_pulse_us: int = 1100
    neutral_pulse_us: int = 1500
    max_pulse_us: int = 1900


@dataclass
class EchoSounderConfig:
    port: str = "/dev/ttyUSB0"
    baud: int = 9600
    max_sample_age_s: float = 2.0


@dataclass
class BatteryConfig:
    i2c_bus: int = 1
    i2c_address: int = 0x40
    low_voltage_threshold_v: float = 21.0
    critical_voltage_threshold_v: float = 19.5


@dataclass
class ControlConfig:
    heading_kp: float = 1.2
    heading_ki: float = 0.02
    heading_kd: float = 0.15
    loop_rate_hz: float = 10.0
    max_thrust_pct: float = 80.0


@dataclass
class MissionConfig:
    line_spacing_m: float = 5.0
    planned_speed_mps: float = 1.5
    waypoint_capture_radius_m: float = 1.5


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


@dataclass
class SafetyConfig:
    watchdog_period_s: float = 0.5
    gnss_timeout_s: float = 5.0
    echo_sounder_timeout_s: float = 5.0
    comms_timeout_s: float = 10.0


@dataclass
class SimulationConfig:
    enabled: bool = False
    seed: int = 42


@dataclass
class AppConfig:
    schema_version: int = CONFIG_SCHEMA_VERSION
    gnss: GNSSConfig = field(default_factory=GNSSConfig)
    thrusters: ThrusterConfig = field(default_factory=ThrusterConfig)
    echo_sounder: EchoSounderConfig = field(default_factory=EchoSounderConfig)
    battery: BatteryConfig = field(default_factory=BatteryConfig)
    control: ControlConfig = field(default_factory=ControlConfig)
    mission: MissionConfig = field(default_factory=MissionConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    simulation: SimulationConfig = field(default_factory=SimulationConfig)


def _build_dataclass(cls, data: Optional[Dict[str, Any]]):
    data = data or {}
    kwargs = {}
    for f in fields(cls):
        if f.name in data:
            value = data[f.name]
            if is_dataclass(f.type) if isinstance(f.type, type) else False:
                value = _build_dataclass(f.type, value)
            kwargs[f.name] = value
    return cls(**kwargs)


def load_config(path: str | Path) -> AppConfig:
    """Load and validate a YAML config file into an AppConfig instance.

    Raises ConfigError on missing file, malformed YAML, or an unsupported
    schema_version.
    """
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")

    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"Malformed YAML in {path}: {e}") from e

    version = raw.get("schema_version", CONFIG_SCHEMA_VERSION)
    if version != CONFIG_SCHEMA_VERSION:
        raise ConfigError(
            f"Unsupported config schema_version {version}; expected {CONFIG_SCHEMA_VERSION}"
        )

    try:
        cfg = AppConfig(
            schema_version=version,
            gnss=_build_dataclass(GNSSConfig, raw.get("gnss")),
            thrusters=_build_dataclass(ThrusterConfig, raw.get("thrusters")),
            echo_sounder=_build_dataclass(EchoSounderConfig, raw.get("echo_sounder")),
            battery=_build_dataclass(BatteryConfig, raw.get("battery")),
            control=_build_dataclass(ControlConfig, raw.get("control")),
            mission=_build_dataclass(MissionConfig, raw.get("mission")),
            logging=_build_dataclass(LoggingConfig, raw.get("logging")),
            telemetry=_build_dataclass(TelemetryConfig, raw.get("telemetry")),
            safety=_build_dataclass(SafetyConfig, raw.get("safety")),
            simulation=_build_dataclass(SimulationConfig, raw.get("simulation")),
        )
    except TypeError as e:
        raise ConfigError(f"Invalid config field in {path}: {e}") from e

    return cfg
