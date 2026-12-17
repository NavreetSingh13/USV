"""Configuration schema and YAML loader with validation.

Config is versioned so future schema changes can be migrated explicitly
rather than silently breaking on old config files in the field.
"""

from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

import yaml

from usv.exceptions import ConfigError

CONFIG_SCHEMA_VERSION = 5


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
    min_pulse_us: int = 1000
    neutral_pulse_us: int = 1500
    max_pulse_us: int = 2000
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
    pwm_backend: str = "lgpio"  # "lgpio" (default) | "pigpio" (daemon)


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
    turn_deadband_pct: float = 2.0
    cte_gain: float = 0.5
    max_cross_track_correction_pct: float = 30.0
    transition_heading_threshold_deg: float = 30.0
    transition_forward_pct: float = 15.0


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
    gnss_stale_timeout_s: float = 3.0


@dataclass
class SimulationConfig:
    enabled: bool = False
    seed: int = 42
    gnss_noise_m: float = 1.5
    heading_noise_deg: float = 1.0
    position_noise_m: float = 1.0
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
class LinkConfig:
    """Boat <-> ground-station radio link (Wi-Fi HaLow / any IP link).

    Defaults are deliberately *safe*: the link is off, and when it is on
    the boat refuses to arm unless it can actually see a ground station.
    """

    enabled: bool = False
    boat_bind_ip: str = "0.0.0.0"
    ground_host: str = "auto"
    """``"auto"`` replies to whichever ground station last spoke to us.

    A literal IPv4 address or a hostname (``usv-screen.local``) also works.
    Discovery means the screen Pi's DHCP lease can change without the boat
    needing to be re-flashed with a new address.
    """
    ground_port_hint: int = 14550
    telemetry_port: int = 14550
    command_port: int = 14551
    file_port: int = 14552
    video_port: int = 14560
    """Ground-side port for the camera stream. Separate from telemetry so
    video can be dropped wholesale (or filtered by its own socket buffer)
    without touching the command/telemetry path."""
    telemetry_rate_hz: float = 5.0
    # -- supervision / failsafe ------------------------------------------- #
    heartbeat_timeout_s: float = 2.0
    """Silence after which the link is reported DEGRADED to the operator."""

    link_loss_timeout_s: float = 6.0
    """Silence after which the loss action fires. Must exceed the above."""

    loss_action: str = "safe_hold"  # "safe_hold" | "return_home" | "continue"
    max_unattended_s: float = 0.0
    """Hard bound on unsupervised operation. 0 = unlimited (only sane with
    ``loss_action: continue``)."""

    require_link_before_arm: bool = True
    """Refuse to arm unless a ground station is in contact. This is what
    makes the remote architecture safe: you cannot fly the boat blind."""

    # -- attended manual control ------------------------------------------- #
    manual_max_throttle_pct: float = 60.0
    manual_max_steering_pct: float = 60.0
    manual_ramp_rate_pct_per_s: float = 120.0
    manual_command_timeout_s: float = 1.0
    """A fresh ``MANUAL_CONTROL`` setpoint must arrive this often or the boat
    stops. A dead console must never leave the throttle latched."""

    # -- inbound mission files -------------------------------------------- #
    inbound_dir: str = "./missions/inbound"
    max_file_bytes: int = 2_000_000
    file_socket_timeout_s: float = 10.0
    # -- allow-listed runtime tunables via SET_PARAM ----------------------- #
    allow_param_override: bool = True


@dataclass
class DGPSConfig:
    """DGPS receiver configuration (radio-linked GNSS with RTCM corrections)."""

    enabled: bool = False
    port: str = "/dev/ttyAMA1"
    baud: int = 115200
    rtcm_port: str = ""
    rtcm_baud: int = 115200
    timeout_s: float = 1.0
    max_fix_age_s: float = 3.0
    min_satellites: int = 6
    max_hdop: float = 2.0
    min_fix_quality: int = 2  # Require DGPS/RTK fix
    correction_timeout_s: float = 10.0


@dataclass
class WiFiHaLowConfig:
    """WiFi HaLow (802.11ah) radio configuration for long-range comms."""

    enabled: bool = False
    interface: str = "wlan1"
    ssid: str = "usv-halow"
    password: str = "usv-halow-pass"
    country_code: str = "US"
    channel: int = 1
    bandwidth_mhz: int = 1
    mcs_index: int = 0
    tx_power_dbm: int = 20


@dataclass
class VideoStreamConfig:
    """Live camera stream from the boat to the ground station.

    Video is the only high-bandwidth stream and is carried as fragmented
    JPEG over UDP. Incomplete frames are dropped, never delivered torn.
    """

    enabled: bool = False
    fps: float = 8.0
    fragment_payload_bytes: int = 1200
    """UDP payload per fragment. Keep well under the path MTU (1200 is a
    safe default for 802.11ah links with overhead)."""

    reencode: bool = False
    """Re-encode/downscale each frame with Pillow. Costs CPU on the boat
    but is the only way to hit a bitrate target without changing the
    camera's own resolution setting."""

    reencode_width: int = 640
    reencode_quality: int = 60
    max_frames: int = 0
    """Stop after N frames (0 = unlimited). Used by the link test harness."""


@dataclass
class AppConfig:
    schema_version: int = CONFIG_SCHEMA_VERSION
    gnss: GNSSConfig = field(default_factory=GNSSConfig)
    home_acquisition: HomeAcquisitionConfig = field(
        default_factory=HomeAcquisitionConfig
    )
    thrusters: ThrusterConfig = field(default_factory=ThrusterConfig)
    battery: BatteryConfig = field(default_factory=BatteryConfig)
    compass: CompassConfig = field(default_factory=CompassConfig)
    control: ControlConfig = field(default_factory=ControlConfig)
    mission: MissionConfig = field(default_factory=MissionConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    simulation: SimulationConfig = field(default_factory=SimulationConfig)
    ui: UISConfig = field(default_factory=UISConfig)
    link: LinkConfig = field(default_factory=LinkConfig)
    video: VideoStreamConfig = field(default_factory=VideoStreamConfig)
    dgps: DGPSConfig = field(default_factory=DGPSConfig)
    wifi_halow: WiFiHaLowConfig = field(default_factory=WiFiHaLowConfig)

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
    "BatteryConfig": BatteryConfig,
    "CompassConfig": CompassConfig,
    "ControlConfig": ControlConfig,
    "MissionConfig": MissionConfig,
    "CameraConfig": CameraConfig,
    "LoggingConfig": LoggingConfig,
    "TelemetryConfig": TelemetryConfig,
    "DatabaseConfig": DatabaseConfig,
    "SafetyConfig": SafetyConfig,
    "SimulationConfig": SimulationConfig,
    "UISConfig": UISConfig,
    "LinkConfig": LinkConfig,
    "VideoStreamConfig": VideoStreamConfig,
    "DGPSConfig": DGPSConfig,
    "WiFiHaLowConfig": WiFiHaLowConfig,
}


def load_config(path: str | Path) -> AppConfig:
    """Load and validate YAML config files into an AppConfig instance.

    Reads the base file at `path`, then layers any section override files
    that exist in the same directory:
      hardware.yaml -> thrusters/gnss/battery/home_acquisition
      navigation.yaml -> control/mission
      mission.yaml -> mission
      battery.yaml -> battery
      camera.yaml -> camera
      logging.yaml -> logging
      telemetry.yaml -> telemetry
      safety.yaml -> safety
      simulation.yaml -> simulation
      link.yaml -> link
      video.yaml -> video
      dgps.yaml -> dgps
      wifi_halow.yaml -> wifi_halow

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
            "battery",
            "dgps",
            "wifi_halow",
        ),
        "navigation.yaml": ("control", "mission"),
        "mission.yaml": ("mission",),
        "battery.yaml": ("battery",),
        "camera.yaml": ("camera",),
        "logging.yaml": ("logging",),
        "telemetry.yaml": ("telemetry",),
        "safety.yaml": ("safety",),
        "simulation.yaml": ("simulation",),
        "link.yaml": ("link",),
        "video.yaml": ("video",),
        "dgps.yaml": ("dgps",),
        "wifi_halow.yaml": ("wifi_halow",),
    }
    for fname, sections in section_overrides.items():
        override_path = path.parent / fname
        if override_path.exists():
            overrides = _load_yaml(override_path)
            for sec in sections:
                if isinstance(overrides.get(sec), dict):
                    merged.setdefault(sec, {})
                    merged[sec].update(overrides[sec])

    # The HaLow file also carries link/video tuning for the low-bandwidth
    # radio. Only apply those when HaLow is actually enabled, otherwise the
    # normal WiFi link.yaml / video.yaml settings must win.
    halow_path = path.parent / "wifi_halow.yaml"
    halow_cfg = merged.get("wifi_halow")
    if (
        halow_path.exists()
        and isinstance(halow_cfg, dict)
        and halow_cfg.get("enabled")
    ):
        halow_overrides = _load_yaml(halow_path)
        for sec in ("link", "video"):
            if isinstance(halow_overrides.get(sec), dict):
                merged.setdefault(sec, {})
                merged[sec].update(halow_overrides[sec])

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
            battery=_build_dataclass(BatteryConfig, merged.get("battery")),
            compass=_build_dataclass(CompassConfig, merged.get("compass")),
            control=_build_dataclass(ControlConfig, merged.get("control")),
            mission=_build_dataclass(MissionConfig, merged.get("mission")),
            camera=_build_dataclass(CameraConfig, merged.get("camera")),
            logging=_build_dataclass(LoggingConfig, merged.get("logging")),
            telemetry=_build_dataclass(TelemetryConfig, merged.get("telemetry")),
            database=_build_dataclass(DatabaseConfig, merged.get("database")),
            safety=_build_dataclass(SafetyConfig, merged.get("safety")),
            simulation=_build_dataclass(SimulationConfig, merged.get("simulation")),
            ui=_build_dataclass(UISConfig, merged.get("ui")),
            link=_build_dataclass(LinkConfig, merged.get("link")),
            video=_build_dataclass(VideoStreamConfig, merged.get("video")),
            dgps=_build_dataclass(DGPSConfig, merged.get("dgps")),
            wifi_halow=_build_dataclass(WiFiHaLowConfig, merged.get("wifi_halow")),
        )
    except TypeError as e:
        raise ConfigError(f"Invalid config field in {path}: {e}") from e

    return cfg
