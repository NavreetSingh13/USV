"""The operator display.

Split deliberately in two:

* :class:`KioskView` is pure. Given a supervisor it produces the rows of text
  the operator should be reading, and nothing else. No widgets, no display, no
  event loop — so the part of the kiosk that decides what the operator is told
  is covered by tests that run on a laptop with no screen attached.

* :class:`KioskWindow` is the Tk shell that paints those rows and routes
  presses back to the supervisor. It is deliberately thin. Every decision that
  would be dangerous to get wrong lives in :mod:`kiosk.supervisor` or
  :mod:`kiosk.armgate`, not in here, because a Tk callback is a place where
  safety-relevant code tends to hide from a test suite.

The screen button is a *hold*. The gesture is measured in
:class:`~kiosk.armgate.ArmGate` against real elapsed time, and the view only
mirrors the progress it reports — it never decides that a hold completed.

Nothing in this module talks to the boat directly. The only path to a command
is :meth:`~kiosk.supervisor.Supervisor.request_command` or
:meth:`~kiosk.supervisor.Supervisor.request_safety`, which the UI thread
drains on every tick.

Enhanced UI features:
- Map panel showing boat position, track, waypoints, and survey boundary
- Video feed panel with live camera stream
- Improved color scheme with high-contrast/night mode
- Touch-friendly button sizes (minimum 48px)
- Night mode for low-light conditions
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
import tkinter as tk
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiosk.armgate import ArmStatus
    from kiosk.budget import BudgetReport
    from kiosk.health import HostHealth, LinkMargin
    from kiosk.supervisor import Supervisor
    from kiosk.watchdog import Liveness

__all__ = ["STATUS_COLOURS", "KioskView", "KioskWindow", "ViewPanel"]

_LOGGER = logging.getLogger(__name__)

#: One colour per thing the operator must be able to tell apart at a glance
#: from across a wet boat. Chosen to survive being read on a cheap 7" panel in
#: daylight, and to stay distinguishable for the most common forms of colour
#: vision deficiency — which is why state is *never* carried by colour alone:
#: every one of these is paired with a word.
STATUS_COLOURS = {
    "good": "#1b7f3b",
    "warn": "#a06000",
    "bad": "#b00020",
    "idle": "#444444",
    "armed": "#00509e",
    "stale": "#8b5a00",
    # Shell colours (not severities) so one palette drives the whole window.
    "bg": "#101418",
    "panel": "#181d23",
    "text": "#e8edf2",
    "label": "#9aa4ae",
    "button": "#1d2229",
}

# Night mode palette (for low-light conditions)
NIGHT_COLOURS = {
    "good": "#00a844",
    "warn": "#d4a017",
    "bad": "#e84444",
    "idle": "#666666",
    "armed": "#4a90d9",
    "stale": "#c8962e",
    "bg": "#0a0e14",
    "panel": "#121820",
    "text": "#e8edf2",
    "label": "#9aa4ae",
    "button": "#1b232c",
}

#: How often the display refreshes. Fast enough that a hold looks continuous,
#: slow enough that the UI thread is not the reason the boat loses telemetry.
REFRESH_MS = 100

#: Telemetry older than this is drawn as stale, whatever the packet count says.
STALE_AFTER_S = 2.0

#: Minimum button size for touch targets
TOUCH_TARGET_PX = 48


@dataclass(frozen=True)
class ViewPanel:
    """A titled block of ``(label, value)`` rows plus an overall severity."""

    title: str
    severity: str
    rows: tuple[tuple[str, str], ...]
    banner: str = ""

    @property
    def colour(self) -> str:
        return STATUS_COLOURS.get(self.severity, STATUS_COLOURS["idle"])


def _age(value: float) -> str:
    """Render a packet age for a human, including the 'never' case."""
    if value == float("inf"):
        return "never"
    if value < 0.0:
        return "0.0 s"
    if value >= 90.0:
        return f"{value / 60.0:.0f} min"
    return f"{value:.1f} s"


def _pick(*candidates: tuple[bool, str, str]) -> str:
    """First matching severity, else ``"idle"``.

    Ordered by how much the operator would want to act on it, so the worst
    thing that is true wins.
    """
    for matched, severity, _ in candidates:
        if matched:
            return severity
    return "idle"


class KioskView:
    """Turns supervisor state into what the operator sees.

    Every method takes no arguments beyond what it reads, so the same view can
    be driven by a live supervisor in the field and by fakes in a test.
    """

    def __init__(self, supervisor: Supervisor) -> None:
        self.sup = supervisor
        self._night_mode = False

    def set_night_mode(self, enabled: bool) -> None:
        self._night_mode = enabled

    @property
    def colours(self) -> dict[str, str]:
        return NIGHT_COLOURS if self._night_mode else STATUS_COLOURS

    def _get_colour(self, severity: str) -> str:
        return self.colours.get(severity, self.colours["idle"])

    # -- individual panels --------------------------------------------------- #

    def link_state(self) -> str:
        """The link state the *interlock* is using, not the one in the snapshot.

        The arm gate is gated on the live link object, so a headline computed
        from the snapshot could read READY while the gate has already blocked
        the arm — the display and the button disagreeing is exactly the state
        in which an operator pushes the start button and nothing happens, and
        concludes the boat is broken. One source, both places.
        """
        link = self.sup.app.link
        return str(getattr(link.state, "value", link.state))

    def link_panel(self) -> ViewPanel:
        margin: LinkMargin = self.sup.link_margin
        snap = self.sup.app.snapshot
        state = self.link_state()
        stale = snap.updated_age_s > STALE_AFTER_S
        severity = _pick(
            (state not in ("UP", "DEGRADED"), "bad", ""),
            (stale, "warn", ""),
            (margin.quality.value in ("POOR", "CRITICAL"), "warn", ""),
        )
        rows = [
            ("State", state),
            ("Margin", margin.quality.value),
            ("RTT", f"{margin.rtt_ms:.0f} ms (base {margin.baseline_rtt_ms:.0f})"),
            ("Packet loss", "n/a" if margin.loss_pct < 0 else f"{margin.loss_pct:.0f} %"),
            ("Telemetry age", _age(snap.updated_age_s)),
        ]
        if margin.reasons:
            rows.append(("Why", "; ".join(margin.reasons)))
        return ViewPanel("LINK", severity, tuple(rows))

    def boat_panel(self) -> ViewPanel:
        snap = self.sup.app.snapshot
        severity = _pick(
            (snap.armed and snap.state not in ("IDLE", "COMPLETE", "FAULT"), "armed", ""),
            (snap.state == "FAULT", "bad", ""),
            (snap.state == "UNKNOWN", "warn", ""),
        )
        return ViewPanel("BOAT", severity, tuple(snap.rows()))

    def arm_panel(self) -> ViewPanel:
        status: ArmStatus = self.sup.arm_status
        phase = status.phase.value
        rows: list[tuple[str, str]] = [("Phase", phase)]
        if status.mission_id:
            rows.append(("Mission", status.mission_id))
        if status.hold_progress > 0.0 and phase == "ARMING":
            rows.append(("Hold", f"{status.hold_progress * 100.0:.0f} %"))
        if phase == "READY" and status.countdown_remaining_s > 0.0:
            rows.append(("Arms in", f"{status.countdown_remaining_s:.1f} s"))
        # What would block the *next* arm, not just what blocked the last one:
        # an operator should be able to read the reason off the screen before
        # they press, rather than discovering it by pressing.
        blocked = status.block or status.blocking_now
        if blocked:
            rows.append(("Blocked by", blocked))
        if status.blocked_advice:
            rows.append(("What to do", status.blocked_advice))
        severity = _pick(
            (phase == "BLOCKED", "bad", ""),
            (bool(status.blocking_now) and phase == "IDLE", "warn", ""),
            (phase == "ARMED", "armed", ""),
            (phase in ("ARMING", "READY"), "warn", ""),
        )
        return ViewPanel("ARM", severity, tuple(rows))

    def map_panel(self) -> ViewPanel:
        """Map panel showing boat position and mission status."""
        snap = self.sup.app.snapshot
        margin: LinkMargin = self.sup.link_margin
        state = self.link_state()

        severity = _pick(
            (state not in ("UP", "DEGRADED"), "bad", ""),
            (margin.quality.value in ("POOR", "CRITICAL"), "warn", ""),
        )

        rows = []
        if snap.has_fix:
            rows.append(("GPS", f"{snap.lat:.6f}, {snap.lon:.6f}"))
        else:
            rows.append(("GPS", "NO FIX"))
        rows.append(("Fix", f"{snap.fix_type} sats={snap.satellites} hdop={snap.hdop:.1f}"))
        rows.append(("Waypoints created", str(snap.waypoint_total)))
        rows.append(("Waypoint reached", f"{snap.waypoint_index} / {snap.waypoint_total}"))
        if snap.home_lat is not None and snap.home_lon is not None:
            rows.append(("Home location", f"{snap.home_lat:.6f}, {snap.home_lon:.6f}"))
        else:
            rows.append(("Home location", "not acquired"))
        if snap.heading_deg is not None:
            rows.append(("Heading", f"{snap.heading_deg:.0f}°"))
        if snap.speed_mps is not None:
            rows.append(("Speed", f"{snap.speed_mps:.2f} m/s"))

        return ViewPanel("MAP", severity, tuple(rows))

    def video_panel(self) -> ViewPanel:
        """Video feed panel."""
        video = self.sup.app.video
        stats = video.stats() if hasattr(video, "stats") else {}
        raw_state = getattr(video, "state", stats.get("state", "UNKNOWN"))
        video_state = getattr(raw_state, "value", str(raw_state))
        video_state = str(video_state).upper()

        severity = _pick(
            (video_state == "STALE", "warn", ""),
            (video_state == "LIVE", "good", ""),
            (video_state == "WAITING", "idle", ""),
            (video_state == "DISABLED", "idle", ""),
        )

        rows = [
            ("State", video_state),
            ("FPS", f"{stats.get('fps', 0):.1f}"),
            ("Frame", f"{stats.get('jpeg_bytes', 0) // 1024} KB"),
        ]
        ratio = stats.get("frame_success_ratio", -1.0)
        if ratio >= 0:
            rows.append(("Success Rate", f"{ratio * 100:.0f}%"))
        if stats.get("frames_dropped"):
            rows.append(("Dropped", str(stats["frames_dropped"])))

        return ViewPanel("CAMERA", severity, tuple(rows))

    def budget_report_severity(self) -> str:
        return {
            "OVER": "bad",
            "CRITICAL": "bad",
            "TIGHT": "warn",
        }.get(self.sup.budget_report.verdict.value, "idle")

    def host_panel(self) -> ViewPanel:
        report: BudgetReport = self.sup.budget_report
        health: HostHealth | None = self.sup.host_health
        liveness: Liveness = self.sup.liveness
        liveness_state = liveness.state.value
        rows: list[tuple[str, str]] = [
            ("Display", liveness_state),
            ("Link budget", f"{report.verdict.value} ({report.used_kbps:.0f} kbps)"),
        ]
        for line in report.lines:
            rows.append((f"  {line.name}", line.detail or f"{line.kbps:.0f} kbps"))
        if report.reasons:
            rows.append(("Budget", "; ".join(report.reasons)))
        rows.append(("Last update", _age(liveness.last_beat_age_s)))
        if health is not None:
            rows.extend(health.rows())
        severity = _pick(
            (liveness_state == "STALLED", "bad", ""),
            (self.budget_report_severity() == "bad", "bad", ""),
            (liveness_state == "LATE", "warn", ""),
            (self.budget_report_severity() == "warn", "warn", ""),
            (health is not None and health.severity.value in ("FAIL", "CRITICAL"), "warn", ""),
        )
        return ViewPanel("KIOSK", severity, tuple(rows))

    def event_panel(self, limit: int = 6) -> ViewPanel:
        lines = self.sup.app.log_lines(limit=limit)
        severity = _pick(
            (any("FAIL" in line for line in lines), "bad", ""),
            (any("WARN" in line for line in lines), "warn", ""),
        )
        return ViewPanel("EVENTS", severity, tuple(("Log", line) for line in lines))

    def panels(self) -> tuple[ViewPanel, ...]:
        return (
            self.link_panel(),
            self.boat_panel(),
            self.arm_panel(),
            self.map_panel(),
            self.video_panel(),
            self.host_panel(),
            self.event_panel(),
        )

    def headline(self) -> tuple[str, str]:
        """The one line, and its severity, for the status strip.

        This is the thing read from arm's length while working on a boat, so
        it names the single most important fact and nothing else. In
        particular it never says "OK" when the arm is not available: an
        operator who reads "OK" and reaches for the start button that is greyed
        out loses more time than one who is told the reason.
        """
        status = self.sup.arm_status
        snap = self.sup.app.snapshot
        liveness = self.sup.liveness.state.value
        state = self.link_state()
        if state not in ("UP", "DEGRADED"):
            return f"NO LINK TO BOAT ({state})", "bad"
        if liveness == "STALLED":
            return "DISPLAY HAS LOST THE BOAT", "bad"
        if snap.manual_active:
            return "MANUAL CONTROL — STICKS LIVE", "warn"
        if status.phase == "BLOCKED":
            return f"CANNOT ARM — {status.block_advice or status.block}", "bad"
        if status.phase == "ARMED":
            return f"ARMED — {snap.state}", "armed"
        if status.phase in ("ARMING", "READY"):
            return f"ARMING — {status.phase.value}", "warn"
        if liveness == "LATE":
            return "BOAT DATA IS OLD", "warn"
        # Before "ready", because an arm that cannot happen is the more urgent
        # fact. Reported whenever an arm *would* be refused, not just after one
        # has been.
        if status.blocking_now:
            return f"CANNOT ARM — {status.blocked_advice or status.blocking_now}", "bad"
        # No separate "waiting for the boat" case. The interlock does not gate
        # on the boat's reported state, so a headline that did would disagree
        # with the button next to it — and the state is already on the line
        # below, spelled out.
        return f"READY — {snap.state}", "good"

    def advisory(self) -> str:
        """A single suggested next action, or nothing.

        Only offered when something is actually wrong. A kiosk that always has
        a suggestion is one whose suggestions stop being read.
        """
        text, _ = self.headline()
        if text.startswith("CANNOT ARM"):
            return self.sup.arm_status.blocked_advice
        if text.startswith("NO LINK"):
            return (
                "Step 0: connect Screen Pi to the same Wi-Fi as Boat Pi (WI-FI SETUP), "
                "then wait for auto-discovery. Check boat is powered."
            )
        if text.startswith("DISPLAY HAS LOST"):
            return "The boat is beyond reliable range. Do not arm."
        if text.startswith("MANUAL CONTROL"):
            return "Release manual (RELEASE / AUTO) before arming an autonomous mission."
        if text.startswith("BOAT DATA IS OLD"):
            return "Telemetry is arriving late. Check range and antenna."
        if text.startswith("READY"):
            if self.budget_report_severity() in ("warn", "bad"):
                return budget_advice(self.sup.budget_report)
        return ""


def budget_advice(report: BudgetReport) -> str:
    """The one-line nudge from a budget report, or nothing if it is fine."""
    if report.verdict.value in ("OVER", "CRITICAL"):
        return "Too much data for the link — turn the camera down or narrow the bandwidth."
    if report.verdict.value == "TIGHT":
        return "The link is close to its limit. Keep an eye on it."
    return ""


class _ScrollFrame:
    """A vertically scrollable frame.

    The telemetry column is taller than a 7" panel once every panel is
    populated, so it scrolls rather than silently clipping the last rows. A
    wheel event is bound on the canvas and on the frame it holds so a mouse
    works anywhere over the column; touch panels can drag the scrollbar.
    """

    def __init__(self, parent: tk.Misc, background: str) -> None:
        self.canvas = tk.Canvas(parent, background=background, highlightthickness=0)
        self.scrollbar = tk.Scrollbar(parent, orient=tk.VERTICAL, command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, background=background)
        window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.inner.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(window, width=e.width),
        )
        for widget in (self.canvas, self.inner):
            widget.bind("<MouseWheel>", self._on_wheel)
            widget.bind("<Button-4>", lambda _e: self.canvas.yview_scroll(-1, "units"))
            widget.bind("<Button-5>", lambda _e: self.canvas.yview_scroll(1, "units"))
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

    def _on_wheel(self, event: Any) -> None:
        delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta, "units")


class KioskWindow:
    """The Tk shell. All the decisions are made upstream; this paints them."""

    def __init__(self, supervisor: Supervisor, view: KioskView | None = None) -> None:
        self.sup = supervisor
        self.view = view or KioskView(supervisor)
        self.root = tk.Tk()
        self.root.title("USV Screen Pi")
        self._screen_w = max(320, self.root.winfo_screenwidth())
        self._screen_h = max(240, self.root.winfo_screenheight())
        # Default to windowed mode with taskbar visible for operator access.
        # Fullscreen can be enabled in screen.yaml (screen.fullscreen: true).
        self.root.attributes("-fullscreen", bool(self.sup.screen.fullscreen))
        if not bool(self.sup.screen.fullscreen):
            w = max(int(self.sup.screen.min_width), int(self._screen_w * 0.95))
            h = max(int(self.sup.screen.min_height), int(self._screen_h * 0.90))
            self.root.geometry(f"{w}x{h}+20+20")
        self._scale = max(
            0.7, min(1.6, min(self._screen_w / 800.0, self._screen_h / 480.0))
        )
        self._fonts = self._make_fonts(self._scale)
        self._night_mode = False
        self._map_canvas: tk.Canvas | None = None
        self._video_label: tk.Label | None = None
        self._video_image: Any = None
        self._last_video_obj: Any = None
        self._panel_frames: dict[str, tuple[tk.Frame, tk.Frame, tk.Label, tk.Label, tk.Frame]] = {}
        self._panel_values: dict[str, list[tk.Label]] = {}
        self._panel_signatures: dict[str, tuple[str, ...]] = {}
        self._mission_status: tk.Label | None = None
        self._status_frame: tk.Frame | None = None
        self._mission_bar: tk.Frame | None = None
        self._spacing_var: tk.StringVar | None = None
        self._bottom_bar: tk.Frame | None = None
        self._manual_bar: tk.Frame | None = None
        self._manual_toggle: tk.Button | None = None
        self._manual_status: tk.Label | None = None
        self._manual_throttle_label: tk.Label | None = None
        self._manual_steering_label: tk.Label | None = None
        # The stick positions live here, not in the widgets, so the UI tick
        # can send them without reading a Tk variable from a callback.
        self._manual_throttle = 0.0
        self._manual_steering = 0.0
        self._pending_load: str | None = None
        self._build()
        self._job: str | None = None
        self._manual_job: str | None = None

    def _make_fonts(self, scale: float) -> dict[str, tkfont.Font]:
        family = "DejaVu Sans"

        def px(
            size: int,
            weight: Literal["normal", "bold"] = "normal",
            mono: bool = False,
        ) -> tkfont.Font:
            return tkfont.Font(
                family="DejaVu Sans Mono" if mono else family,
                size=max(8, round(size * scale)),
                weight=weight,
            )

        return {
            "headline": px(28, "bold"),
            "title": px(14, "bold"),
            "row": px(14),
            "log": px(11, mono=True),
            "button": px(15, "bold"),
            "small": px(11),
        }

    def _build(self) -> None:
        colours = self.view.colours
        bg = colours["bg"]
        self.root.configure(background=bg)

        self._build_status_bar()

        body = tk.Frame(self.root, background=bg)
        body.pack(fill=tk.BOTH, expand=True)

        # Roughly 42 % of a 7" panel for telemetry, the rest for map+video.
        left_width = max(260, int(self._screen_w * 0.42))
        left = tk.Frame(body, background=bg, width=left_width)
        left.pack(side=tk.LEFT, fill=tk.BOTH, padx=(4, 2), pady=4)
        left.pack_propagate(False)
        self._left = _ScrollFrame(left, colours["panel"])

        self._panel_frames = {}
        self._panel_values = {}
        self._panel_signatures = {}
        for panel in self.view.panels():
            self._sync_panel(panel)

        right = tk.Frame(body, background=bg)
        right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=(2, 4), pady=4)
        # Camera first: it is the operator's primary sense of what the boat is
        # doing. The map is secondary context, and the six controls live in a
        # dedicated bottom bar below both.
        right.rowconfigure(1, weight=4)
        right.rowconfigure(2, weight=2)
        right.columnconfigure(0, weight=1)

        self._build_mission_bar(right)

        video_wrap = tk.Frame(right, background="#000000")
        video_wrap.grid(row=1, column=0, sticky="nsew", pady=(4, 2))
        self._video_label = tk.Label(
            video_wrap,
            background="#000000",
            text="NO CAMERA FEED",
            font=self._fonts["title"],
            foreground=colours["label"],
        )
        self._video_label.pack(fill=tk.BOTH, expand=True)

        self._map_canvas = tk.Canvas(
            right, background=bg, highlightthickness=0, height=int(150 * self._scale)
        )
        self._map_canvas.grid(row=2, column=0, sticky="nsew", pady=(2, 0))

        # Pack the six mission verbs first so they occupy the very bottom
        # edge, then the manual bar above them. The manual controls are a
        # mode switch, not one of the mission verbs, and must not push the
        # requested left-to-right button order around.
        self._build_buttons()
        self._build_manual_panel()

        self.root.bind("<Control-n>", lambda _e: self._toggle_night_mode())
        self.root.bind("<Escape>", lambda _e: self.root.attributes("-fullscreen", False))

    def _build_mission_bar(self, parent: tk.Misc) -> None:
        colours = self.view.colours
        bar = tk.Frame(parent, background=colours["bg"])
        bar.grid(row=0, column=0, sticky="ew")
        bar.columnconfigure(5, weight=1)
        self._mission_bar = bar

        for col, (text, command) in enumerate(
            (
                ("WI-FI SETUP", self._on_wifi_setup),
                ("UPLOAD KML", self._on_upload),
                ("LOAD MISSION", self._on_load),
            )
        ):
            button = tk.Button(
                bar,
                text=text,
                font=self._fonts["small"],
                background=colours["button"],
                activebackground=colours["button"],
                foreground=colours["text"],
                relief=tk.FLAT,
                bd=0,
                padx=10,
                pady=5,
            )
            button.configure(command=command)
            button.grid(row=0, column=col, sticky="w", padx=(0, 6))

        tk.Label(
            bar,
            text="Spacing (m):",
            font=self._fonts["small"],
            background=colours["bg"],
            foreground=colours["label"],
        ).grid(row=0, column=3, sticky="w", padx=(8, 2))

        self._spacing_var = tk.StringVar(value="12")
        spacing_box = ttk.Combobox(
            bar,
            textvariable=self._spacing_var,
            values=["5", "8", "10", "12", "15", "20", "25", "30", "40", "50"],
            width=4,
            state="readonly",
            font=self._fonts["small"],
        )
        spacing_box.grid(row=0, column=4, sticky="w", padx=(0, 8))

        self._mission_status = tk.Label(
            bar,
            text="",
            font=self._fonts["small"],
            background=colours["bg"],
            foreground=colours["label"],
            anchor="w",
        )
        self._mission_status.grid(row=0, column=5, sticky="ew")

    def _on_wifi_setup(self) -> None:
        """Open the Wi-Fi setup window so the operator can connect on startup."""
        script = Path(__file__).resolve().parents[1] / "scripts" / "wifi_setup.py"
        if not script.is_file():
            messagebox.showerror(
                "Wi-Fi setup unavailable",
                f"Could not find Wi-Fi setup script:\n{script}",
                parent=self.root,
            )
            return
        try:
            subprocess.Popen([sys.executable, str(script)], close_fds=True)
            self._set_mission_status("Wi-Fi setup opened — connect to network, then boat auto-discovery will resume")
        except Exception as exc:  # noqa: BLE001 - UI action must not crash kiosk
            messagebox.showerror("Wi-Fi setup failed", str(exc), parent=self.root)

    def _on_upload(self) -> None:
        try:
            path = filedialog.askopenfilename(
                parent=self.root,
                title="Select survey boundary KML",
                initialdir=self.sup.app.cfg.missions_dir,
                filetypes=[("KML files", "*.kml"), ("All files", "*.*")],
            )
        except Exception:  # noqa: BLE001 - a bad dialog must not kill the shell
            return
        if not path:
            return
        name = Path(path).name
        spacing = self._selected_spacing_m()
        try:
            started = self.sup.app.upload_mission(Path(path))
        except Exception as exc:  # noqa: BLE001 - show the failure to the operator
            messagebox.showerror("Upload failed", str(exc), parent=self.root)
            return
        if started:
            # Auto-load after upload so waypoints are created immediately with the
            # selected spacing, while keeping the LOAD MISSION button available.
            self._pending_load = name
            self._set_mission_status(
                f"uploading {name}… will create waypoints at {spacing:.0f} m spacing"
            )
        else:
            messagebox.showwarning(
                "Upload refused", "A transfer is already running.", parent=self.root
            )

    def _on_load(self) -> None:
        files = self.sup.app.missions.uploaded()
        if not files:
            # No transfer has completed this session. Let the operator pick a
            # local boundary (the missions folder is the natural starting
            # point), upload it, and load it automatically once the boat has
            # acknowledged and verified it.
            try:
                path = filedialog.askopenfilename(
                    parent=self.root,
                    title="Select a survey boundary to upload and load",
                    initialdir=self.sup.app.cfg.missions_dir,
                    filetypes=[("KML files", "*.kml"), ("All files", "*.*")],
                )
            except Exception:  # noqa: BLE001 - a bad dialog must not kill the shell
                return
            if not path:
                return
            name = Path(path).name
            try:
                started = self.sup.app.upload_mission(Path(path))
            except Exception as exc:  # noqa: BLE001 - show the failure to the operator
                messagebox.showerror("Upload failed", str(exc), parent=self.root)
                return
            if not started:
                messagebox.showwarning(
                    "Upload refused",
                    "A transfer is already running.",
                    parent=self.root,
                )
                return
            self._pending_load = name
            self._set_mission_status(
                f"uploading {name}… will load it when the boat verifies it"
            )
            return

        if len(files) == 1:
            name = files[0].name
        else:
            chosen = self._choose_uploaded(files)
            if not chosen:
                return
            name = chosen
        self._dispatch_load(name)

    def _choose_uploaded(self, files: list[Any]) -> str | None:
        """Ask which uploaded boundary to load when more than one is present."""
        names = [mission.name for mission in files]
        dialog = tk.Toplevel(self.root)
        dialog.title("Select uploaded mission")
        dialog.configure(background=self.view.colours["bg"])
        dialog.transient(self.root)
        dialog.grab_set()

        tk.Label(
            dialog,
            text="Missions verified on the boat:",
            font=self._fonts["row"],
            background=self.view.colours["bg"],
            foreground=self.view.colours["text"],
            anchor="w",
        ).pack(fill=tk.X, padx=10, pady=(10, 4))

        listbox = tk.Listbox(
            dialog,
            height=min(8, max(3, len(names))),
            font=self._fonts["row"],
            background=self.view.colours["panel"],
            foreground=self.view.colours["text"],
            selectbackground=self.view.colours["armed"],
            activestyle="none",
        )
        for name in names:
            listbox.insert(tk.END, name)
        listbox.selection_set(len(names) - 1)
        listbox.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        result: dict[str, str | None] = {"name": None}

        def _ok(_event: Any = None) -> None:
            selected = listbox.curselection()
            if selected:
                result["name"] = names[selected[0]]
            dialog.destroy()

        def _cancel(_event: Any = None) -> None:
            dialog.destroy()

        buttons = tk.Frame(dialog, background=self.view.colours["bg"])
        buttons.pack(fill=tk.X, padx=10, pady=(4, 10))
        tk.Button(
            buttons,
            text="CANCEL",
            font=self._fonts["small"],
            command=_cancel,
            background=self.view.colours["button"],
            foreground=self.view.colours["text"],
            relief=tk.FLAT,
        ).pack(side=tk.RIGHT, padx=(6, 0))
        tk.Button(
            buttons,
            text="LOAD",
            font=self._fonts["small"],
            command=_ok,
            background=self.view.colours["armed"],
            foreground="#ffffff",
            relief=tk.FLAT,
        ).pack(side=tk.RIGHT)

        listbox.bind("<Double-Button-1>", _ok)
        dialog.bind("<Return>", _ok)
        dialog.bind("<Escape>", _cancel)
        listbox.focus_set()
        self.root.wait_window(dialog)
        return result["name"]

    def _selected_spacing_m(self) -> float:
        raw = self._spacing_var.get() if self._spacing_var is not None else "12"
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 12.0
        return max(1.0, min(200.0, value))

    def _dispatch_load(self, name: str) -> None:
        spacing = self._selected_spacing_m()
        result = self.sup.dispatch(
            "LOAD_MISSION", filename=name, line_spacing_m=spacing
        )
        if result.ok:
            self._set_mission_status(f"loading {name} (spacing {spacing:.0f} m)")
        else:
            messagebox.showwarning("Load refused", result.summary(), parent=self.root)

    def _maybe_finish_pending_load(self) -> None:
        """Load a boundary automatically after its upload is verified.

        The transfer runs on a worker thread, so this only inspects the store's
        thread-safe state from the UI tick; the command itself is dispatched
        here on the UI thread, as the supervisor requires.
        """
        name = self._pending_load
        if name is None:
            return
        if any(mission.name == name for mission in self.sup.app.missions.uploaded()):
            self._pending_load = None
            self._dispatch_load(name)
        elif self.sup.app.missions.state.value in ("FAILED", "CANCELLED"):
            self._pending_load = None

    def _set_mission_status(self, text: str) -> None:
        if self._mission_status is not None:
            self._mission_status.configure(text=text)

    def _sync_panel(self, panel: ViewPanel) -> None:
        colours = self.view.colours
        panel_bg = colours["panel"]
        entry = self._panel_frames.get(panel.title)
        if entry is None:
            frame = tk.Frame(self._left.inner, background=panel_bg, padx=8, pady=4)
            frame.pack(fill=tk.X, padx=3, pady=3)
            header = tk.Frame(frame, background=panel_bg)
            header.pack(fill=tk.X)
            title = tk.Label(
                header,
                text=panel.title,
                font=self._fonts["title"],
                background=panel_bg,
                foreground=self.view._get_colour(panel.severity),
                anchor="w",
            )
            title.pack(side=tk.LEFT)
            banner = tk.Label(
                header,
                text="",
                font=self._fonts["small"],
                background=panel_bg,
                foreground=colours["label"],
                anchor="e",
            )
            banner.pack(side=tk.RIGHT)
            body = tk.Frame(frame, background=panel_bg)
            body.pack(fill=tk.X, pady=(2, 0))
            entry = (frame, header, title, banner, body)
            self._panel_frames[panel.title] = entry

        _frame, header, title, banner, body = entry
        header.configure(background=panel_bg)
        title.configure(
            background=panel_bg,
            foreground=self.view._get_colour(panel.severity),
        )
        banner.configure(text=panel.banner, background=panel_bg, foreground=colours["label"])

        labels = tuple(label for label, _value in panel.rows)
        row_font = self._fonts["log"] if panel.title == "EVENTS" else self._fonts["row"]
        if self._panel_signatures.get(panel.title) != labels:
            for child in body.winfo_children():
                child.destroy()
            values: list[tk.Label] = []
            left_width = max(260, int(self._screen_w * 0.42))
            wrap = max(120, int(left_width * 0.55))
            for label, _value in panel.rows:
                row = tk.Frame(body, background=panel_bg)
                row.pack(fill=tk.X, pady=1)
                tk.Label(
                    row,
                    text=label,
                    font=row_font,
                    background=panel_bg,
                    foreground=colours["label"],
                    anchor="w",
                    width=12,
                ).pack(side=tk.LEFT)
                value = tk.Label(
                    row,
                    text="",
                    font=row_font,
                    background=panel_bg,
                    foreground=colours["text"],
                    anchor="w",
                    wraplength=wrap,
                    justify=tk.LEFT,
                )
                value.pack(side=tk.LEFT, fill=tk.X, expand=True)
                values.append(value)
            self._panel_values[panel.title] = values
            self._panel_signatures[panel.title] = labels

        for widget, row_data in zip(self._panel_values[panel.title], panel.rows):
            widget.configure(
                text=row_data[1], background=panel_bg, foreground=colours["text"]
            )

    def _build_status_bar(self) -> None:
        colours = self.view.colours
        status_frame = tk.Frame(self.root, background=colours["bg"])
        status_frame.pack(fill=tk.X, side=tk.TOP)
        status_frame.columnconfigure(0, weight=1)
        self._status_frame = status_frame

        self.headline = tk.Label(
            status_frame,
            text="STARTING",
            font=self._fonts["headline"],
            background=colours["bg"],
            foreground=self.view._get_colour("idle"),
            anchor="w",
            padx=10,
            pady=3,
        )
        self.headline.grid(row=0, column=0, sticky="ew")

        self.night_btn = tk.Button(
            status_frame,
            text="\u263e NIGHT",
            font=self._fonts["small"],
            background=colours["button"],
            foreground=colours["text"],
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=4,
            command=self._toggle_night_mode,
        )
        self.night_btn.grid(row=0, column=1, sticky="e", padx=(4, 8), pady=3)

        self.advisory = tk.Label(
            status_frame,
            text="",
            font=self._fonts["row"],
            background=colours["bg"],
            foreground=self.view._get_colour("warn"),
            anchor="w",
            padx=10,
            wraplength=max(200, self._screen_w - 40),
            justify=tk.LEFT,
        )
        self.advisory.grid(row=1, column=0, columnspan=2, sticky="ew")

    def _build_manual_panel(self) -> None:
        """Attended manual control, kept out of the six-button mission row."""
        colours = self.view.colours
        bar = tk.Frame(self.root, background=colours["panel"], pady=3)
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        self._manual_bar = bar
        bar.columnconfigure(5, weight=1)

        tk.Label(
            bar,
            text="MANUAL",
            font=self._fonts["title"],
            background=colours["panel"],
            foreground=colours["label"],
        ).grid(row=0, column=0, padx=(8, 4), sticky="w")

        self._manual_toggle = tk.Button(
            bar,
            text="TAKE MANUAL",
            font=self._fonts["small"],
            background=colours["button"],
            activebackground=colours["button"],
            foreground=colours["text"],
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=8,
            command=self._on_manual_toggle,
        )
        self._manual_toggle.grid(row=0, column=1, padx=4, pady=1, sticky="ns")

        self._manual_throttle_label = self._manual_group(
            bar,
            column=2,
            title="THR",
            on_minus=lambda: self._nudge_manual(-10, 0),
            on_plus=lambda: self._nudge_manual(10, 0),
        )
        self._manual_steering_label = self._manual_group(
            bar,
            column=3,
            title="STEER",
            on_minus=lambda: self._nudge_manual(0, -10),
            on_plus=lambda: self._nudge_manual(0, 10),
        )

        stop = tk.Button(
            bar,
            text="STOP",
            font=self._fonts["small"],
            background=self.view._get_colour("warn"),
            activebackground=self.view._get_colour("warn"),
            foreground="#ffffff",
            relief=tk.FLAT,
            bd=0,
            padx=10,
            pady=8,
            command=self._on_manual_stop,
        )
        stop.grid(row=0, column=4, padx=4, pady=1, sticky="ns")

        self._manual_status = tk.Label(
            bar,
            text="automatic control",
            font=self._fonts["small"],
            background=colours["panel"],
            foreground=colours["label"],
            anchor="w",
        )
        self._manual_status.grid(row=0, column=5, padx=(8, 8), sticky="ew")

    def _manual_group(
        self,
        parent: tk.Misc,
        *,
        column: int,
        title: str,
        on_minus: Any,
        on_plus: Any,
    ) -> tk.Label:
        colours = self.view.colours
        group = tk.Frame(parent, background=colours["panel"])
        group.grid(row=0, column=column, padx=4, pady=1, sticky="ns")
        tk.Label(
            group,
            text=title,
            font=self._fonts["small"],
            background=colours["panel"],
            foreground=colours["label"],
        ).pack(side=tk.LEFT, padx=(0, 3))
        for text, command in (("\u25c0", on_minus), ("\u25b6", on_plus)):
            tk.Button(
                group,
                text=text,
                font=self._fonts["small"],
                background=colours["button"],
                activebackground=colours["button"],
                foreground=colours["text"],
                relief=tk.FLAT,
                bd=0,
                padx=7,
                pady=8,
                command=command,
            ).pack(side=tk.LEFT, padx=1)
        value = tk.Label(
            group,
            text="0 %",
            font=self._fonts["row"],
            background=colours["panel"],
            foreground=colours["text"],
            width=5,
            anchor="center",
        )
        value.pack(side=tk.LEFT, padx=2)
        return value

    def _nudge_manual(self, d_throttle: float, d_steering: float) -> None:
        self._manual_throttle = max(
            -self.sup.cfg.manual_max_throttle_pct,
            min(
                self.sup.cfg.manual_max_throttle_pct,
                self._manual_throttle + d_throttle,
            ),
        )
        self._manual_steering = max(
            -self.sup.cfg.manual_max_steering_pct,
            min(
                self.sup.cfg.manual_max_steering_pct,
                self._manual_steering + d_steering,
            ),
        )
        self._paint_manual_values()
        self._send_manual_setpoint()

    def _on_manual_stop(self) -> None:
        self._manual_throttle = 0.0
        self._manual_steering = 0.0
        self._paint_manual_values()
        self._send_manual_setpoint()

    def _on_manual_toggle(self) -> None:
        active = bool(self.sup.app.snapshot.manual_active)
        # Never carry a stick position across a mode change. Leaving manual
        # and immediately returning must start from zero, not from whatever
        # was on the controls when the operator walked away.
        self._manual_throttle = 0.0
        self._manual_steering = 0.0
        self._paint_manual_values()
        if active:
            self.sup.request_command("AUTO")
        else:
            self.sup.request_command("MANUAL")

    def _paint_manual_values(self) -> None:
        if self._manual_throttle_label is not None:
            self._manual_throttle_label.configure(
                text=f"{self._manual_throttle:+.0f} %"
            )
        if self._manual_steering_label is not None:
            self._manual_steering_label.configure(
                text=f"{self._manual_steering:+.0f} %"
            )

    def _send_manual_setpoint(self) -> None:
        if self.sup.app.snapshot.manual_active:
            self.sup.request_manual_setpoint(
                self._manual_throttle, self._manual_steering
            )

    def _build_buttons(self) -> None:
        colours = self.view.colours
        bar = tk.Frame(self.root, background=colours["bg"], pady=4)
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        self._bottom_bar = bar

        # Six equal-width cells, left-to-right exactly as the operator asked:
        # START, PAUSE, RESUME, HOLD, RETURN_HOME, ABORT.
        names = (
            ("START", "START", self.view._get_colour("good")),
            ("PAUSE", "PAUSE", self.view._get_colour("warn")),
            ("RESUME", "RESUME", self.view._get_colour("good")),
            ("HOLD", "HOLD", self.view._get_colour("warn")),
            ("RETURN_HOME", "RETURN\nHOME", self.view._get_colour("warn")),
            ("ABORT", "ABORT", self.view._get_colour("bad")),
        )
        for col in range(len(names)):
            bar.columnconfigure(col, weight=1, uniform="buttons")
        wrap = max(70, int(self._screen_w / 6) - 16)

        self.start_button = tk.Button(
            bar,
            text="START",
            font=self._fonts["button"],
            height=2,
            wraplength=wrap,
            justify=tk.CENTER,
            background=colours["button"],
            activebackground=colours["button"],
            foreground=self.view._get_colour("good"),
            relief=tk.FLAT,
            bd=0,
        )
        self.start_button.grid(row=0, column=0, sticky="nsew", padx=3, pady=2)
        self.start_button.bind("<ButtonPress-1>", self._on_arm_press)
        self.start_button.bind("<ButtonRelease-1>", self._on_arm_release)
        # Compatibility with the refresh path and any external test that still
        # refers to the arm control by its old name.
        self.arm_button = self.start_button

        for col, (name, text, colour) in enumerate(names[1:], start=1):
            button = tk.Button(
                bar,
                text=text,
                font=self._fonts["button"],
                height=2,
                wraplength=wrap,
                justify=tk.CENTER,
                background=colour,
                activebackground=colour,
                foreground="#ffffff",
                relief=tk.FLAT,
                bd=0,
            )

            if name in ("PAUSE", "HOLD", "RETURN_HOME", "ABORT"):
                def _press(_event: Any, cmd: str = name) -> None:
                    # Any stop verb also leaves manual control on the boat;
                    # mirror that here so the sticks do not spring back to a
                    # non-zero value the next time manual is entered.
                    self._manual_throttle = 0.0
                    self._manual_steering = 0.0
                    self._paint_manual_values()
                    self.sup.request_safety(cmd)

                button.bind("<ButtonPress-1>", _press)
            else:  # RESUME is an ordinary command, not a safety bypass

                def _press_command(_event: Any, cmd: str = name) -> None:
                    self.sup.request_command(cmd)

                button.bind("<ButtonPress-1>", _press_command)
            button.grid(row=0, column=col, sticky="nsew", padx=3, pady=2)

    def _toggle_night_mode(self) -> None:
        self._night_mode = not self._night_mode
        self.view.set_night_mode(self._night_mode)
        # Widget colours are baked in at construction, so repaint by rebuilding
        # the shell instead of trying to walk every label and button.
        for child in self.root.winfo_children():
            child.destroy()
        self._map_canvas = None
        self._video_label = None
        self._video_image = None
        self._last_video_obj = None
        self._panel_frames.clear()
        self._panel_values.clear()
        self._panel_signatures.clear()
        self._mission_status = None
        self._status_frame = None
        self._mission_bar = None
        self._bottom_bar = None
        self._manual_bar = None
        self._manual_toggle = None
        self._manual_status = None
        self._manual_throttle_label = None
        self._manual_steering_label = None
        self._build()
        self.refresh()


    def _on_arm_press(self, _event: Any) -> None:
        if self.sup.screen.require_two_step_arm:
            self.sup.press_start()
        else:
            self.sup.dispatch("START_MISSION")

    def _on_arm_release(self, _event: Any) -> None:
        if self.sup.screen.require_two_step_arm:
            self.sup.release_start()

    def _update_map(self) -> None:
        """Paint the latest map frame; the app owns fitting and follow mode."""
        if self._map_canvas is None:
            return
        width = self._map_canvas.winfo_width()
        height = self._map_canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        try:
            from gs.mapview import draw_map

            frame = self.sup.app.map_frame(width, height)
            draw_map(self._map_canvas, frame, self.sup.app.view_state())
        except Exception as exc:  # noqa: BLE001 - draw the failure on the map
            self._map_canvas.delete("all")
            self._map_canvas.create_text(
                width / 2,
                height / 2,
                text=f"MAP UNAVAILABLE\n{exc}",
                fill=self.view._get_colour("warn"),
                font=self._fonts["small"],
                justify=tk.CENTER,
            )

    def _update_video(self) -> None:
        """Paint the latest camera frame, whichever decoder produced it."""
        if self._video_label is None:
            return
        try:
            image_obj, last_mono = self.sup.app.video_image()
        except Exception:  # noqa: BLE001 - a missing frame is not fatal
            image_obj, last_mono = None, 0.0

        if image_obj is None:
            if self._last_video_obj is not None or self._video_label.cget("image"):
                self._last_video_obj = None
                self._video_image = None
                self._video_label.configure(image="", text="NO CAMERA FEED")
            return

        if image_obj is self._last_video_obj:
            return

        try:
            from PIL import Image, ImageTk

            if isinstance(image_obj, (bytes, bytearray)):
                import io

                image: Image.Image = Image.open(io.BytesIO(image_obj))
            else:
                image = image_obj
            width = max(1, self._video_label.winfo_width())
            height = max(1, self._video_label.winfo_height())
            image = image.copy()
            # ``thumbnail`` only shrinks; upscaling a 320 px stream to fill a
            # 7" panel is all blur and no information, so keep it natural size
            # and let the black surround do the work.
            image.thumbnail((width, height), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(image)
            self._video_image = photo
            self._last_video_obj = image_obj
            self._video_label.configure(image=photo, text="")
        except Exception:  # noqa: BLE001 - keep the last good frame on screen
            if self._last_video_obj is None:
                age = time.monotonic() - last_mono if last_mono else -1.0
                note = "CAMERA FRAME ERROR" if age < 5.0 else "NO CAMERA FEED"
                self._video_label.configure(image="", text=note)

    def refresh(self) -> None:
        """Pull the supervisor's state onto the screen. Called on a timer."""
        self.sup.tick()
        self.sup.drain_pending()
        self._maybe_finish_pending_load()

        text, severity = self.view.headline()
        self.headline.configure(text=text, foreground=self.view._get_colour(severity))
        self.advisory.configure(text=self.view.advisory(), foreground=self.view._get_colour("warn"))

        for panel in self.view.panels():
            self._sync_panel(panel)

        snapshot = self.sup.app.snapshot
        mission_id = getattr(snapshot, "mission_id", "")
        if self._mission_status is not None:
            transfer_state, transfer_name, sent, total, detail = (
                self.sup.app.missions.progress()
            )
            gps = (
                f"GPS {snapshot.lat:.6f},{snapshot.lon:.6f}"
                if snapshot.has_fix
                else "GPS NO FIX"
            )
            home = (
                f"Home {snapshot.home_lat:.6f},{snapshot.home_lon:.6f}"
                if snapshot.home_lat is not None and snapshot.home_lon is not None
                else "Home -"
            )
            wp_summary = (
                f"WPs created {snapshot.waypoint_total} · "
                f"WP reached {snapshot.waypoint_index}/{snapshot.waypoint_total}"
            )
            live = f"{gps} · {home} · {wp_summary}"
            if transfer_state.value in ("VALIDATING", "UPLOADING", "VERIFYING"):
                pct = f" {100.0 * sent / total:.0f}%" if total else ""
                self._mission_status.configure(
                    text=f"{transfer_state.value.lower()} {transfer_name}{pct} — {detail} | {live}"
                )
            elif transfer_state.value == "FAILED" and detail:
                self._mission_status.configure(text=f"transfer failed: {detail} | {live}")
            elif mission_id and mission_id != "-":
                planned = len(self.sup.app.view_state().planned)
                plan = f" · plan {planned} pts" if planned else ""
                self._mission_status.configure(
                    text=f"mission {mission_id}{plan} | {live}"
                )
            else:
                self._mission_status.configure(text=live)

        # Update START button state. The label stays START; the progress is
        # appended so a hold looks like a hold rather than a different button.
        arm = self.sup.arm_status
        if arm.phase.value == "ARMING":
            self.start_button.configure(
                text=f"START {arm.hold_progress * 100.0:.0f} %",
                foreground=self.view._get_colour("warn"),
            )
        elif arm.phase.value == "READY":
            self.start_button.configure(
                text=f"START {arm.countdown_remaining_s:.0f}",
                foreground=self.view._get_colour("warn"),
            )
        else:
            self.start_button.configure(
                text="START",
                foreground=self.view._get_colour("good"),
            )

        # Manual panel: reflect the boat's mode. The setpoint heartbeat runs on
        # its own timer at ``manual_send_hz`` rather than on this slower screen
        # refresh, so the boat keeps receiving fresh values between repaints.
        manual_active = bool(snapshot.manual_active)
        if self._manual_toggle is not None:
            self._manual_toggle.configure(
                text="RELEASE (AUTO)" if manual_active else "TAKE MANUAL",
                background=(
                    self.view._get_colour("warn")
                    if manual_active
                    else self.view.colours["button"]
                ),
                foreground="#ffffff" if manual_active else self.view.colours["text"],
            )
        if self._manual_status is not None:
            if manual_active:
                text = (
                    f"MANUAL ACTIVE — thr {self._manual_throttle:+.0f}% "
                    f"steer {self._manual_steering:+.0f}%"
                )
                colour = self.view._get_colour("warn")
            elif snapshot.manual_timed_out:
                text = "manual timed out — press TAKE MANUAL to resume"
                colour = self.view._get_colour("bad")
            else:
                text = "automatic control"
                colour = self.view.colours["label"]
            self._manual_status.configure(text=text, foreground=colour)

        # Update map and video
        self._update_map()
        self._update_video()

    def _schedule(self) -> None:
        self._job = self.root.after(REFRESH_MS, self._on_timer)

    def _on_timer(self) -> None:
        try:
            self.refresh()
        except Exception:
            _LOGGER.exception("kiosk refresh failed")
        self._schedule()

    def _manual_interval_ms(self) -> int:
        """The heartbeat period the boat's manual timeout is sized against."""
        hz = float(self.sup.cfg.manual_send_hz)
        hz = max(1.0, min(50.0, hz))
        return max(20, int(1000.0 / hz))

    def _schedule_manual(self) -> None:
        self._manual_job = self.root.after(
            self._manual_interval_ms(), self._on_manual_timer
        )

    def _on_manual_timer(self) -> None:
        """Repeat the newest setpoint while manual control is active.

        Deliberately its own timer: the screen refresh redraws the map and
        video and is far slower than the 10 Hz stream the boat expects. If
        this heartbeat stops — a crashed kiosk, a killed process — the boat's
        own ``manual_command_timeout_s`` stops it.
        """
        try:
            if self.sup.app.snapshot.manual_active:
                self._send_manual_setpoint()
            # ``request_manual_setpoint`` only stores the value; draining is
            # what puts it (and any queued mode switch) on the wire.
            self.sup.drain_pending()
        except Exception:
            _LOGGER.exception("manual setpoint heartbeat failed")
        self._schedule_manual()

    def run(self) -> None:
        self.refresh()
        self._schedule()
        self._schedule_manual()
        self.root.mainloop()

    def close(self) -> None:
        for attr in ("_job", "_manual_job"):
            job = getattr(self, attr)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:  # noqa: BLE001 - shutting down anyway
                    pass
                setattr(self, attr, None)
        self.sup.stop()
        self.root.destroy()


def iter_rows(panels: Iterable[ViewPanel]) -> list[tuple[str, str]]:
    """Flatten panels for a terminal or a log line."""
    return [(p.title, f"{label}: {value}") for p in panels for label, value in p.rows]