"""Tkinter dashboard: live camera feed + telemetry for the boat's display.

Runs entirely in the main (tkinter) thread. The mission control loop and CSV
logging run in background threads; this module only *reads* pre-built state
snapshots through injected providers, so it contains no navigation logic.

Import safety: importing this module must never require a window system —
tkinter is stubbed out when unavailable (e.g. headless CI), and all helpers
that produce formatted text are plain functions, unit-testable anywhere.
"""

from __future__ import annotations

import io
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

try:
    import tkinter as tk
    from tkinter import filedialog

    _TK_AVAILABLE = True
except Exception:  # noqa: BLE001 - headless CI without python3-tk
    tk = None  # type: ignore[assignment]
    _TK_AVAILABLE = False

from usv.camera.camera_manager import CameraFrame
from usv.ui.renderer import MissionDisplayState

# (state field, label, value formatter kind)
TELEMETRY_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("app_state", "App state", "raw"),
    ("mission_state", "Mission", "raw"),
    ("latitude", "Latitude", "lonlat"),
    ("longitude", "Longitude", "lonlat"),
    ("fix_type", "Fix", "raw"),
    ("satellites", "Sats", "int"),
    ("hdop", "HDOP", "float2"),
    ("heading_deg", "Heading", "float1"),
    ("speed_mps", "Boat speed", "float2"),
    ("target_speed_mps", "Target", "float2"),
    ("current_waypoint", "Waypoint", "wp"),
    ("progress_pct", "Progress", "pct"),
    ("battery_voltage", "Battery", "float2"),
    ("battery_current", "Current", "float2"),
    ("battery_percent", "Charge", "pct"),
    ("dist_to_waypoint_m", "Dist to WP", "float1"),
    ("home_distance_m", "Dist home", "float1"),
    ("distance_traveled_m", "Dist travelled", "float1"),
    ("left_thrust_pct", "Thrust L", "int0"),
    ("right_thrust_pct", "Thrust R", "int0"),
    ("elapsed_seconds", "Elapsed", "int"),
    ("camera_healthy", "Camera", "ok_fail"),
)


def _format_value(kind: str, value: Any) -> str:
    """Render one telemetry value for the dashboard (pure, testable)."""
    if value is None:
        return "n/a"
    if kind == "lonlat":
        return f"{value:.6f}"
    if kind in ("float2", "pct"):
        return f"{value:.2f}{'%' if kind == 'pct' else ''}"
    if kind == "float1":
        return f"{value:.1f}"
    if kind == "int":
        return str(int(value))
    if kind == "int0":
        return f"{int(value):d}"
    if kind == "wp":
        return f"{int(value)}"
    if kind == "ok_fail":
        return "OK" if value else "NO SIGNAL"
    return str(value)


def _format_status_line(state: MissionDisplayState) -> str:
    """One-line status for the bottom bar (pure, testable)."""
    home = _format_value("float1", state.home_distance_m)
    return (
        f"{state.mission_state} | WP {state.current_waypoint}/{state.total_waypoints} "
        f"({state.progress_pct:.1f}%) | "
        f"{state.fix_type} sats={state.satellites} hdop={state.hdop:.1f} | "
        f"home {home}m | cam {'OK' if state.camera_healthy else 'FAIL'}"
    )


def pick_kml_file(
    initialdir: str = "missions/input",
    title: str = "Select the survey boundary KML file",
) -> str | None:
    """Show a native file dialog; returns the chosen path or None.

    Only ``.kml`` is offered — the mission loader does not support the zipped
    ``.kmz`` container format.
    """
    if not _TK_AVAILABLE:
        return None
    return filedialog.askopenfilename(
        title=title,
        initialdir=initialdir,
        filetypes=[("KML files", "*.kml"), ("All files", "*.*")],
    )


class _CameraView:
    """Renders JPEG camera frames into the tkinter window."""

    _WIDTH = 640
    _HEIGHT = 400

    def __init__(self, frame_provider: Callable[[], CameraFrame | None]):
        self._frame_provider = frame_provider
        self._photo: Any = None
        self._last_error: str | None = None

    def render(self, widget: tk.Label) -> None:
        """Load the latest frame and repaint the label (main thread only)."""
        try:
            frame = self._frame_provider()
            if frame is None or not frame.data:
                self._show_text(widget, "Camera: no frame yet")
                return
            from PIL import Image, ImageTk  # heavy import, keep lazy

            img = Image.open(io.BytesIO(frame.data))
            img.thumbnail((self._WIDTH, self._HEIGHT), Image.Resampling.LANCZOS)
            self._photo = ImageTk.PhotoImage(img)
            widget.configure(image=self._photo, text="")
            self._last_error = None
        except Exception:  # noqa: BLE001 - a broken frame must not kill the UI
            if self._last_error != "bad_frame":
                self._last_error = "bad_frame"
                self._show_text(widget, "Camera frame unavailable")

    def _show_text(self, widget: tk.Label, text: str) -> None:
        widget.configure(image="", text=text)


class MissionGUI:
    """Tkinter dashboard window (camera + telemetry + event log)."""

    def __init__(
        self,
        *,
        state_provider: Callable[[], MissionDisplayState],
        frame_provider: Callable[[], CameraFrame | None] | None = None,
        refresh_ms: int = 200,
    ):
        if not _TK_AVAILABLE:  # pragma: no cover - requires python3-tk
            raise RuntimeError("tkinter is not available (install python3-tk)")
        self._state_provider = state_provider
        self._camera = _CameraView(frame_provider or (lambda: None))
        self._refresh_ms = refresh_ms
        self._event_queue: queue.Queue[str] = queue.Queue()
        self._done_event = threading.Event()
        self._closed = False

        self.root = tk.Tk()
        self.root.title("USV Survey - Survey Console")
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._vars: dict[str, tk.StringVar] = {}
        self._build_window()

        self.root.after(self._refresh_ms, self._tick)

    # -- construction ------------------------------------------------------ #
    def _build_window(self) -> None:
        self._status = tk.Label(
            self.root,
            text="starting...",
            anchor="w",
            font=("TkDefaultFont", 11, "bold"),
            fg="#0a5",
            bg="#000",
        )
        self._status.pack(fill="x")

        body = tk.Frame(self.root)
        body.pack(fill="both", expand=True)

        self._camera_label = tk.Label(
            body, bg="#000", fg="#888", text="Camera starting...", width=85, height=22
        )
        self._camera_label.grid(row=0, column=0, sticky="nsew", padx=(4, 2), pady=4)

        right = tk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew", padx=(2, 4), pady=4)
        self._build_telemetry(right)

        events = tk.Frame(self.root)
        events.pack(fill="x", padx=4, pady=(0, 4))
        tk.Label(events, text="Mission log", anchor="w").pack(anchor="w")
        self._events = tk.Text(events, height=7, state="disabled", wrap="word")
        self._events.pack(fill="x")

        body.grid_columnconfigure(0, weight=3)
        body.grid_columnconfigure(1, weight=2)

    def _build_telemetry(self, parent: tk.Widget) -> None:
        grid = tk.LabelFrame(parent, text="Telemetry", padx=6, pady=6)
        grid.pack(fill="both", expand=True)
        for row, (field, label, kind) in enumerate(TELEMETRY_FIELDS):
            tk.Label(grid, text=f"{label}:", anchor="w").grid(
                row=row, column=0, sticky="w"
            )
            var = tk.StringVar(value="n/a")
            value = tk.Label(
                grid, textvariable=var, anchor="e", font=("TkFixedFont", 10)
            )
            value.grid(row=row, column=1, sticky="e", padx=6)
            self._vars[field] = var

    # -- event loop -------------------------------------------------------- #
    def run(self) -> None:
        """Enter the tkinter main loop (blocks the calling/main thread)."""
        self.root.mainloop()

    def mark_done(self) -> None:
        """Signal the mission finished; the UI closes on its next tick.

        Thread-safe: callable from the mission thread (no tkinter calls).
        """
        self._done_event.set()

    def _on_close(self) -> None:
        self._closed = True
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001 - destroying an already-broken root
            pass

    def log_event(self, title: str, message: str) -> None:
        """Queue a mission event for the on-screen log (any thread)."""
        self._event_queue.put(f"{time.strftime('%H:%M:%S')} [{title}] {message}")

    def _tick(self) -> None:
        if self._closed:
            return
        if self._done_event.is_set():
            self._on_close()
            return
        try:
            self._drain_events()
            state = self._state_provider()
            self._render_state(state)
            self._camera.render(self._camera_label)
            self._status.configure(text=_format_status_line(state))
        except Exception:  # noqa: BLE001 - UI must survive transient noise
            pass
        if not self._closed:
            self.root.after(self._refresh_ms, self._tick)

    def _drain_events(self) -> None:
        lines: list[str] = []
        while True:
            try:
                lines.append(self._event_queue.get_nowait())
            except queue.Empty:
                break
        if not lines:
            return
        self._events.configure(state="normal")
        for line in lines:
            self._events.insert("end", line + "\n")
        self._events.see("end")
        self._events.configure(state="disabled")

    def _render_state(self, state: MissionDisplayState) -> None:
        for field, _, kind in TELEMETRY_FIELDS:
            var = self._vars[field]
            var.set(_format_value(kind, getattr(state, field)))
