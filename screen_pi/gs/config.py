"""Ground-station configuration.

Kept deliberately small and flat: one YAML file, one dataclass, hard
validation. The ground station is an *operator console*, so anything that
could be misconfigured in a way that endangers the boat must fail loudly at
startup rather than degrade quietly at sea.
"""

from __future__ import annotations

import difflib
import ipaddress
import re
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import yaml

GS_CONFIG_VERSION = 1

DEFAULT_CONFIG_PATH = Path("config/ground_station.yaml")


class GSConfigError(ValueError):
    """Raised for a missing, malformed or unsafe ground-station config."""


#: Commands that must always be on the fast retry budget. Not configurable,
#: because "ABORT" on a half-second timeout is not a preference.
REQUIRED_CRITICAL_COMMANDS = ("ABORT", "HOLD", "RETURN_HOME")


@dataclass
class GSConfig:
    """Everything the operator console needs to talk to the boat.

    Ports MUST match the boat's ``link:`` section. The startup self-check
    prints both sides so a mismatch is obvious immediately.
    """

    # -- addressing ------------------------------------------------------- #
    boat_host: str = "auto"
    """``"auto"`` learns the boat's address from the first packet it sends.

    A literal IPv4 address or a resolvable hostname (``usv-boat.local``) also
    works and pins the address. The default is discovery because the boat's
    DHCP lease changes, and an operator should never have to read an IP off a
    monitor to connect.
    """
    bind_ip: str = "0.0.0.0"
    telemetry_port: int = 14550
    command_port: int = 14551
    file_port: int = 14552
    video_port: int = 14560

    # WiFi HaLow addressing (used when halow_mode: true)
    boat_host_halow: str = "auto"
    bind_ip_halow: str = "0.0.0.0"

    # -- link supervision -------------------------------------------------- #
    ping_interval_s: float = 1.0
    """How often to PING the boat. This is what keeps the boat's watchdog fed
    while the operator is only watching."""

    stale_telemetry_s: float = 2.0
    """No telemetry for this long => the console shows the link DEGRADED."""

    link_loss_timeout_s: float = 6.0
    """Nothing at all from the boat for this long => the console shows DOWN
    and the operator is told the boat is on its own failsafe."""

    # HaLow-specific timeouts (higher latency)
    ping_interval_s_halow: float = 2.0
    stale_telemetry_s_halow: float = 5.0
    link_loss_timeout_s_halow: float = 15.0

    # -- command reliability ------------------------------------------------ #
    ack_timeout_s: float = 0.5
    ack_retries: int = 3
    critical_ack_timeout_s: float = 0.2
    """Shorter for ABORT/HOLD/RETURN_HOME: their latency budget is a fraction
    of a control period, not a human reaction time."""

    critical_ack_retries: int = 8
    critical_commands: tuple[str, ...] = (
        "ABORT",
        "HOLD",
        "RETURN_HOME",
        "PAUSE",
        "MANUAL",
        "AUTO",
    )
    """Commands on the fast retry budget. ``MANUAL_CONTROL`` is deliberately
    absent: a stale throttle setpoint must never be retransmitted."""

    # -- video -------------------------------------------------------------- #
    video_enabled: bool = True
    video_max_fps: float = 15.0
    """Display-side cap. The boat may send faster; dropping frames on the
    console is better than saturating the UI thread."""

    video_stale_s: float = 3.0
    video_startial_s: float = 2.0
    """How long a half-assembled frame waits for its missing fragments before
    being discarded. Must exceed the real inter-frame interval with room to
    spare, or good frames are thrown away while a genuinely broken one is
    kept. Set it above ``1.0 / video_max_fps``."""

    # HaLow video settings (lower bandwidth)
    video_max_fps_halow: float = 3.0
    video_requested_quality_halow: int = 40
    video_requested_width_halow: int = 320

    # -- UI ----------------------------------------------------------------- #
    ui_refresh_ms: int = 200
    map_trail_points: int = 5000
    follow_boat: bool = True
    """Auto-fit the map once, then keep the boat centred."""

    show_cte: bool = True

    # -- local storage -------------------------------------------------------- #
    log_dir: str = "./logs"
    output_dir: str = "./output"
    missions_dir: str = "./missions/inbound"
    record_telemetry_csv: bool = True
    record_rate_hz: float = 1.0
    max_event_log: int = 800

    # -- behaviour ------------------------------------------------------------ #
    arm_requires_ack: bool = True
    """If START cannot be acknowledged, the console must say so loudly
    rather than implying the boat accepted it."""

    video_requested_quality: int = 60
    video_requested_width: int = 640

    # -- attended manual control -------------------------------------------- #
    manual_max_throttle_pct: float = 60.0
    manual_max_steering_pct: float = 60.0
    manual_send_hz: float = 10.0
    """How often the console repeats the current manual setpoint.

    The boat stops if fresh setpoints stop arriving, so this is a heartbeat
    as much as a control rate. It is deliberately *not* a retransmit queue:
    only the newest setpoint is ever on the wire.
    """

    # -- WiFi HaLow mode ------------------------------------------------------ #
    halow_mode: bool = False
    """When true, uses HaLow IPs, timeouts, and video settings."""

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def validate(self) -> None:
        """Raise :class:`GSConfigError` on anything unsafe or impossible."""
        if self.halow_mode:
            _require_host("boat_host_halow", self.boat_host_halow)
            _require_ipv4("bind_ip_halow", self.bind_ip_halow, allow_any=True)
        else:
            _require_host("boat_host", self.boat_host)
            _require_ipv4("bind_ip", self.bind_ip, allow_any=True)
        for name in (
            "telemetry_port",
            "command_port",
            "file_port",
            "video_port",
        ):
            value = getattr(self, name)
            if not isinstance(value, int) or not 1 <= value <= 65535:
                raise GSConfigError(f"{name} must be an int in 1..65535, got {value!r}")
        ports = {
            "telemetry_port": self.telemetry_port,
            "command_port": self.command_port,
            "file_port": self.file_port,
            "video_port": self.video_port,
        }
        if len(set(ports.values())) != len(ports):
            raise GSConfigError(
                f"ports must be distinct so one stream cannot collide with "
                f"another: {ports}"
            )
        if self.halow_mode:
            if self.ping_interval_s_halow <= 0:
                raise GSConfigError("ping_interval_s_halow must be > 0")
            if not 0 < self.stale_telemetry_s_halow < self.link_loss_timeout_s_halow:
                raise GSConfigError(
                    "stale_telemetry_s_halow must be > 0 and less than link_loss_timeout_s_halow"
                )
        else:
            if self.ping_interval_s <= 0:
                raise GSConfigError("ping_interval_s must be > 0")
            if not 0 < self.stale_telemetry_s < self.link_loss_timeout_s:
                raise GSConfigError(
                    "stale_telemetry_s must be > 0 and less than link_loss_timeout_s"
                )
        if self.ack_timeout_s <= 0 or self.ack_retries < 1:
            raise GSConfigError("ack_timeout_s must be > 0 and ack_retries >= 1")
        if self.critical_ack_timeout_s <= 0 or self.critical_ack_retries < 1:
            raise GSConfigError(
                "critical_ack_timeout_s must be > 0 and critical_ack_retries >= 1"
            )
        if self.critical_ack_timeout_s > self.ack_timeout_s:
            raise GSConfigError(
                "critical_ack_timeout_s must not exceed ack_timeout_s — the "
                "emergency path is the fast one"
            )
        if not self.critical_commands:
            raise GSConfigError("critical_commands must not be empty")
        missing_safety = [
            c for c in REQUIRED_CRITICAL_COMMANDS if c not in self.critical_commands
        ]
        if missing_safety:
            raise GSConfigError(
                f"critical_commands must include {', '.join(REQUIRED_CRITICAL_COMMANDS)}; "
                f"missing {', '.join(missing_safety)}. Dropping one puts that "
                f"command on the slow retry budget — for ABORT that is the "
                f"difference between stopping now and stopping in half a second"
            )
        if self.ui_refresh_ms < 50:
            raise GSConfigError("ui_refresh_ms must be >= 50 (20 Hz UI ceiling)")
        if self.map_trail_points < 10:
            raise GSConfigError("map_trail_points must be >= 10")
        if self.record_rate_hz <= 0:
            raise GSConfigError("record_rate_hz must be > 0")
        if self.video_max_fps <= 0:
            raise GSConfigError("video_max_fps must be > 0")
        if self.video_startial_s <= 0:
            raise GSConfigError("video_startial_s must be > 0")
        frame_period = 1.0 / self.video_max_fps
        if self.video_startial_s <= frame_period:
            raise GSConfigError(
                f"video_startial_s ({self.video_startial_s}) must exceed one "
                f"frame period ({frame_period:.3f}s at {self.video_max_fps} fps) "
                f"or every good frame is discarded as incomplete"
            )
        if self.halow_mode:
            if self.video_max_fps_halow <= 0:
                raise GSConfigError("video_max_fps_halow must be > 0")
        if not 0 < self.manual_max_throttle_pct <= 100:
            raise GSConfigError("manual_max_throttle_pct must be in (0, 100]")
        if not 0 < self.manual_max_steering_pct <= 100:
            raise GSConfigError("manual_max_steering_pct must be in (0, 100]")
        if not 1 <= self.manual_send_hz <= 50:
            raise GSConfigError("manual_send_hz must be in 1..50")


#: A DNS/mDNS hostname: letters, digits, hyphens and dots. Deliberately
#: conservative — an operator typo must fail at startup, not become a
#: mysterious DNS timeout at sea.
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$"
)


def _require_host(name: str, value: str) -> None:
    """Accept ``auto``, a literal IPv4 address, or a resolvable hostname."""
    text = str(value).strip()
    if text.lower() in ("auto", "broadcast"):
        return
    if not text:
        raise GSConfigError(
            f"{name} must be 'auto', an IPv4 address, or a hostname, not empty"
        )
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        if not _HOSTNAME_RE.match(text):
            raise GSConfigError(
                f"{name} must be 'auto', an IPv4 address, or a hostname, "
                f"got {value!r}"
            ) from None
        return
    if addr.version != 4:
        raise GSConfigError(f"{name} must be IPv4, got {value!r}")
    if addr.is_unspecified:
        raise GSConfigError(
            f"{name} must be the boat's real address, not {value!r} — use "
            f"'auto' to discover it instead"
        )


def _require_ipv4(name: str, value: str, allow_any: bool = False) -> None:
    try:
        addr = ipaddress.ip_address(value)
    except ValueError as exc:
        raise GSConfigError(
            f"{name} must be a literal IPv4 address, got {value!r}"
        ) from exc
    if addr.version != 4:
        raise GSConfigError(f"{name} must be IPv4, got {value!r}")
    if addr.is_unspecified and not allow_any:
        raise GSConfigError(
            f"{name} must be the boat's real address, not {value!r} — a DHCP "
            f"lease can move and an operator console must not depend on that"
        )


def _coerce(name: str, value: Any, target: Any) -> Any:
    try:
        if target is bool:
            if isinstance(value, bool):
                return value
            raise TypeError("not a bool")
        if target is int:
            return int(value)
        if target is float:
            return float(value)
        if target is tuple:
            if isinstance(value, str):
                return tuple(v.strip() for v in value.split(",") if v.strip())
            return tuple(value)
        return str(value)
    except (TypeError, ValueError) as exc:
        raise GSConfigError(
            f"{name}: cannot read {value!r} as {target.__name__}"
        ) from exc


def load_gs_config(path: str | Path | None = None) -> GSConfig:
    """Load, coerce and validate the ground-station YAML config.

    Missing file is not an error: the built-in defaults are a working
    single-link setup, and the operator can start the console to *discover*
    the boat's address before writing a config at all. A file that exists
    but is wrong IS an error.
    """
    cfg = GSConfig()
    p = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not p.is_file():
        cfg.validate()
        return cfg

    try:
        raw = yaml.safe_load(p.read_text()) or {}
    except yaml.YAMLError as exc:
        raise GSConfigError(f"malformed YAML in {p}: {exc}") from exc
    if not isinstance(raw, dict):
        raise GSConfigError(f"config root must be a mapping in {p}")

    version = raw.get("config_version", GS_CONFIG_VERSION)
    if version != GS_CONFIG_VERSION:
        raise GSConfigError(
            f"unsupported config_version {version!r} in {p}; "
            f"expected {GS_CONFIG_VERSION}"
        )

    section = raw.get("ground_station", raw)
    if not isinstance(section, dict):
        raise GSConfigError(f"'ground_station' must be a mapping in {p}")

    types = {f.name: f.type for f in fields(GSConfig)}
    for key, value in section.items():
        if key in ("config_version", "ground_station"):
            continue
        if key not in types:
            # Name the near-miss. A typo must never fall back to a default:
            # ``telemetry_port`` becoming 14550 by accident looks configured
            # and simply never links, which is the worst outcome available.
            close = difflib.get_close_matches(key, sorted(types), n=1, cutoff=0.6)
            hint = f"; did you mean {close[0]!r}?" if close else ""
            raise GSConfigError(
                f"unknown config key {key!r} in {p}{hint}. "
                f"Valid keys: {', '.join(sorted(types))}"
            )
        target = types[key]
        if isinstance(target, str):  # postponed annotations
            target = {
                "str": str,
                "int": int,
                "float": float,
                "bool": bool,
                "tuple[str, ...]": tuple,
            }.get(target, str)
        setattr(cfg, key, _coerce(key, value, target))

    cfg.validate()
    return cfg


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "GS_CONFIG_VERSION",
    "GSConfig",
    "GSConfigError",
    "load_gs_config",
]
