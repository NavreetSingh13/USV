"""UI layer: subscribes to application state and displays telemetry.

The UI contains NO business/navigation logic — it only renders state.
Supports a headless (text/console) mode for tests and a terminal-based
display for interactive operation. A full touchscreen (e.g., tkinter/PyGame)
can be layered on later by implementing the same rendering interface.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class MissionDisplayState:
    """Immutable snapshot of everything the UI needs to render."""

    app_state: str = "BOOT"
    mission_state: str = "INIT"
    mission_state_raw: str = "INIT"
    current_waypoint: int = 0
    total_waypoints: int = 0
    latitude: float = 0.0
    longitude: float = 0.0
    fix_type: str = "NO_FIX"
    satellites: int = 0
    hdop: float = 0.0
    heading_deg: float = 0.0
    speed_mps: float = 0.0
    target_speed_mps: float = 0.0
    battery_voltage: float = 0.0
    battery_current: float = 0.0
    battery_percent: float | None = None
    left_thrust_pct: float = 0.0
    right_thrust_pct: float = 0.0
    cte_m: float | None = None
    dist_to_waypoint_m: float | None = None
    distance_traveled_m: float = 0.0
    elapsed_seconds: float = 0.0
    cpu_temperature_c: float | None = None
    storage_free_mb: float | None = None
    warning: str | None = None
    fault: str | None = None
    home_distance_m: float | None = None
    progress_pct: float = 0.0
    camera_healthy: bool = True
    # -- attended manual control ------------------------------------------ #
    manual_active: bool = False
    manual_throttle_pct: float = 0.0
    manual_steering_pct: float = 0.0
    manual_command_age_s: float | None = None
    manual_timed_out: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


class UIBase:
    """Abstract renderer interface. Subclasses implement render()."""

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def render(self, state: MissionDisplayState) -> None:
        raise NotImplementedError


class HeadlessUI(UIBase):
    """Non-interactive text renderer for headless/tests.

    Keeps a copy of the last state so callers/tests can inspect it,
    and optionally prints a compact status line each render pass.
    """

    def __init__(
        self,
        print_output: bool = False,
        log_callback: Callable[[str], None] | None = None,
    ):
        self._print_output = print_output
        self._log = log_callback
        self._latest: MissionDisplayState | None = None
        self._render_count = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def render(self, state: MissionDisplayState) -> None:
        self._latest = state
        self._render_count += 1
        if self._print_output:
            line = f"[{state.mission_state}] WP {state.current_waypoint}/{state.total_waypoints}"
            if self._log:
                self._log(line)

    @property
    def latest(self) -> MissionDisplayState | None:
        return self._latest

    @property
    def render_count(self) -> int:
        return self._render_count


class TerminalUI(HeadlessUI):
    """Multiline terminal dashboard (works headless via SSH)."""

    def render(self, state: MissionDisplayState) -> None:
        super().render(state)
        if not self._print_output:
            return
        home = state.home_distance_m
        home_str = f"{home:.0f}m" if home is not None else "n/a"
        lines = [
            f"USV Mission  [{state.mission_state}]  app={state.app_state}",
            (
                f"Position: {state.latitude:.6f}, {state.longitude:.6f}  "
                f"{state.fix_type} sats={state.satellites} hdop={state.hdop:.2f}"
            ),
            (
                f"WP {state.current_waypoint}/{state.total_waypoints}  "
                f"progress {state.progress_pct:.1f}%  home {home_str}"
            ),
            f"Heading {state.heading_deg:.1f}deg  speed {state.speed_mps:.2f} m/s",
            (
                f"Battery {state.battery_voltage:.1f}V {state.battery_current:.1f}A"
            ),
        ]
        if self._log:
            self._log("\n".join(lines))


class UIDispatcher:
    """Wraps one or more renderers and throttles their update rate.

    Owns a background thread that polls a state provider and calls render()
    at a configured rate, keeping UI updates off the navigation loop.
    """

    def __init__(
        self,
        renderers: list[UIBase],
        state_provider: Callable[[], MissionDisplayState],
        refresh_rate_hz: float = 5.0,
    ):
        self._renderers = renderers
        self._provider = state_provider
        self._rate = refresh_rate_hz
        self._thread: threading.Thread | None = None
        self._running = False

    def start(self) -> None:
        if not self._renderers:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="usv-ui", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        interval = 1.0 / self._rate
        while self._running:
            try:
                state = self._provider()
                for r in self._renderers:
                    r.render(state)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(interval)

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
