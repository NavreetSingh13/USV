"""Diagnostics: full-system health snapshot for UI and logging."""

from __future__ import annotations

import platform
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class DiagnosticsSnapshot:
    """One-shot snapshot of the whole system."""

    timestamp: str = ""
    app_state: str = ""
    mission_state: str = ""
    gnss_healthy: bool | None = None
    gnss_age_s: float | None = None
    heading_healthy: bool | None = None
    battery_voltage: float | None = None
    battery_current: float | None = None
    battery_percent: float | None = None
    propulsion_healthy: bool | None = None
    echo_healthy: bool | None = None
    camera_healthy: bool | None = None
    cpu_temperature_c: float | None = None
    storage_free_mb: float | None = None
    storage_total_mb: float | None = None
    watchdog_faults: list[str] = field(default_factory=list)
    active_faults: list[str] = field(default_factory=list)
    loop_rate_hz: float | None = None
    loop_dt_mean_ms: float | None = None
    loop_dt_max_ms: float | None = None
    platform: str = platform.platform()

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


def _storage_free_mb(path: str | Path = ".") -> tuple[float | None, float | None]:
    try:
        usage = shutil.disk_usage(path)
        return usage.free / (1024 * 1024), usage.total / (1024 * 1024)
    except OSError:
        return None, None


def _cpu_temp_c() -> float | None:
    # Works on Raspberry Pi; returns None on non-Linux platforms.
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read().strip()) / 1000.0
    except (OSError, ValueError):
        return None


def build_diagnostics_snapshot(
    *,
    app_state: str = "",
    mission_state: str = "",
    gnss_healthy: bool | None = None,
    gnss_age_s: float | None = None,
    heading_healthy: bool | None = None,
    battery_voltage: float | None = None,
    battery_current: float | None = None,
    battery_percent: float | None = None,
    propulsion_healthy: bool | None = None,
    echo_healthy: bool | None = None,
    camera_healthy: bool | None = None,
    watchdog_faults: list[str] | None = None,
    active_faults: list[str] | None = None,
    loop_dt_mean_ms: float | None = None,
    loop_dt_max_ms: float | None = None,
) -> DiagnosticsSnapshot:
    import datetime

    free, total = _storage_free_mb()
    return DiagnosticsSnapshot(
        timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        app_state=app_state,
        mission_state=mission_state,
        gnss_healthy=gnss_healthy,
        gnss_age_s=gnss_age_s,
        heading_healthy=heading_healthy,
        battery_voltage=battery_voltage,
        battery_current=battery_current,
        battery_percent=battery_percent,
        propulsion_healthy=propulsion_healthy,
        echo_healthy=echo_healthy,
        camera_healthy=camera_healthy,
        cpu_temperature_c=_cpu_temp_c(),
        storage_free_mb=free,
        storage_total_mb=total,
        watchdog_faults=watchdog_faults or [],
        active_faults=active_faults or [],
        loop_rate_hz=None,
        loop_dt_mean_ms=loop_dt_mean_ms,
        loop_dt_max_ms=loop_dt_max_ms,
    )
