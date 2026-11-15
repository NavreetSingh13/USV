"""The supervisor: everything the kiosk is made of, wired together.

This is the layer that decides *when* the other layers get to act, and it is
the only module that knows about all of them. The split is deliberate —
:mod:`~kiosk.config`, :mod:`~kiosk.health`, :mod:`~kiosk.budget`,
:mod:`~kiosk.armgate`, :mod:`~kiosk.inputmap` and :mod:`~kiosk.watchdog` each
know nothing about each other and are testable alone; the supervisor is where
they meet, and it is the one place to look when the question is "why didn't
the arm go through".

The one rule this module exists to enforce
------------------------------------------
**Only START_MISSION passes through the arm gate.** ABORT, HOLD,
RETURN_HOME and PAUSE are never gated, and neither is LOAD_MISSION or
RESUME: loading and resuming are not the same act as arming a boat.
:meth:`Supervisor.dispatch` is the single place that distinction is made, and
it is made in one readable table rather than scattered across call sites
where one of them will eventually be wrong.

Threading
---------
Four threads, each with one job, none of which touch tkinter:

* link / video receivers — owned by :class:`gs.app.GroundStationApp`
* health sampler — :class:`~kiosk.health.HealthMonitorThread`
* liveness watchdog — :class:`~kiosk.watchdog.LivenessThread`
* button poll — :class:`~kiosk.inputmap.ButtonPanel`

The UI thread reads state through properties that take a lock and return
immutable snapshots, and it is the only thread that calls into
:class:`gs.app.GroundStationApp`'s command methods. Tk is not thread-safe and
"mostly works" from a worker thread is how a kiosk dies intermittently at
1 km from the boat.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from gs.app import GroundStationApp
from gs.config import GSConfig
from gs.events import EventLog, Severity

from . import budget as budget_mod
from . import health as health_mod
from .armgate import ArmBlock, ArmGate, ArmPhase, ArmStatus
from .config import ScreenConfig
from .inputmap import (
    DEFAULT_LABELS,
    Button,
    ButtonEvent,
    ButtonPanel,
    ButtonSpec,
    GpioButtonPanel,
    specs_from_config,
)
from .watchdog import (
    Heartbeat,
    Liveness,
    LivenessThread,
    LivenessWatchdog,
    RestartPolicy,
)

#: Commands that are never gated by the arm interlock. The operator's ability
#: to stop the boat does not depend on the interlock being in a good state.
SAFETY_COMMANDS = frozenset({"ABORT", "HOLD", "RETURN_HOME", "PAUSE", "REQUEST_STATUS"})

#: Commands that require the two-step arm gesture. Only starting the mission
#: is gated: loading a plan, resuming a paused mission and every stop command
#: must work while the gate is idle.
GATED_COMMANDS = frozenset({"START_MISSION"})

#: Link states that count as "we can see the boat" for arming purposes.
_LINK_OK = frozenset({"UP"})

#: Link states that still count as "not safe to arm", but for a different
#: reason, so the operator gets a different message.
_LINK_DEGRADED = frozenset({"DEGRADED"})

#: Link states where the boat is not reachable at all.
_LINK_DOWN = frozenset({"DOWN", "UNKNOWN"})

#: How long a console-side failure keeps blocking the arm interlock. Long
#: enough that a failure raised while the operator is looking at the panel is
#: still in front of them; short enough that clearing the cause is enough to
#: re-arm without restarting the kiosk.
ALARM_WINDOW_S = 60.0


@dataclass(frozen=True)
class DispatchResult:
    """What happened when the operator asked for something."""

    ok: bool
    command: str
    detail: str = ""
    ticket: Any = None

    def summary(self) -> str:
        if self.ok:
            return f"{self.command} sent"
        return f"{self.command} refused: {self.detail}"


@dataclass
class SupervisorStats:
    commands_sent: int = 0
    commands_refused: int = 0
    safety_commands: int = 0
    by_command: dict[str, int] = field(default_factory=dict)

    def rows(self) -> list[tuple[str, str]]:
        return [
            ("Commands sent", str(self.commands_sent)),
            ("Refused by interlock", str(self.commands_refused)),
            ("Safety commands", str(self.safety_commands)),
        ]


class Supervisor:
    """Owns the kiosk's moving parts and the policy between them."""

    def __init__(
        self,
        gs_cfg: GSConfig,
        screen_cfg: ScreenConfig,
        *,
        app: GroundStationApp | None = None,
        events: EventLog | None = None,
        panel: ButtonPanel | None = None,
        clock: Callable[[], float] | None = None,
        now_fn: Callable[[], float] | None = None,
        use_gpio: bool = False,
    ):
        self.cfg = gs_cfg
        self.screen = screen_cfg
        self.events = events or (app.events if app is not None else EventLog(500))
        self._clock = clock or time.monotonic
        #: Wall-clock time, for the timestamps the operator reads. Kept
        #: separate from ``_clock`` because they answer different questions —
        #: elapsed-time arithmetic must not be affected by NTP stepping the
        #: system clock mid-survey — and injectable for the same reason
        #: ``clock`` is.
        self._now = now_fn or time.time

        # -- console model --------------------------------------------------- #
        self.app = app or GroundStationApp(gs_cfg, self.events, now_fn=self._clock)

        # -- interlock --------------------------------------------------------- #
        self.arm = ArmGate(
            arm_hold_ms=screen_cfg.arm_hold_ms,
            countdown_s=screen_cfg.arm_countdown_s,
            enabled=screen_cfg.require_two_step_arm,
            clock=self._clock,
            on_fire=self._on_arm_fire,
        )

        # -- link margin and airtime -------------------------------------------- #
        self.margin = health_mod.LinkMarginEstimator()
        self.budget = budget_mod.BudgetMonitor(
            screen_cfg,
            self.app.link.stats,
            self.app.video.stats,
        )
        self._plan = budget_mod.plan_budget(
            screen_cfg,
            telemetry_rate_hz=_telemetry_rate_hint(gs_cfg),
            video_fps=gs_cfg.video_max_fps,
            video_width=gs_cfg.video_requested_width,
            video_quality=gs_cfg.video_requested_quality,
            video_enabled=gs_cfg.video_enabled,
            now=self._now(),
        )

        # -- host health and UI liveness ------------------------------------------ #
        self.health = health_mod.HealthMonitorThread(
            screen_cfg, self.events, on_health=self._on_health
        )
        self.heartbeat = Heartbeat(clock=self._clock)
        # Named *_watchdog, not ``liveness``: ``liveness`` is the read-only
        # status view the UI polls, and assigning to it here would raise at
        # construction.
        self.liveness_watchdog = LivenessWatchdog(
            self.heartbeat,
            timeout_s=screen_cfg.ui_watchdog_s,
            restart_max=screen_cfg.ui_restart_max,
            window_s=screen_cfg.restart_window_s,
            clock=self._clock,
            on_stall=self._on_ui_stall,
            on_budget_exhausted=self._on_restart_budget_exhausted,
        )
        self.liveness_thread = LivenessThread(self.liveness_watchdog)
        self.restart_policy = RestartPolicy(
            self.liveness_watchdog, backoff_s=screen_cfg.restart_backoff_s
        )

        # -- physical buttons -------------------------------------------------------- #
        self.panel = panel or self._build_panel(use_gpio=use_gpio)

        self._lock = threading.Lock()
        self._running = False
        self._last_budget: budget_mod.BudgetReport | None = self._plan
        self._last_health: health_mod.HostHealth | None = None
        self._prev_rx = 0
        self._margin_reset_at: float | None = None
        self._pending_cmds: list[tuple[str, dict[str, Any]]] = []
        #: Latest manual setpoint, not a queue: only the newest stick position
        #: matters, and a backlog of stale throttles is exactly what the
        #: non-retransmitted design exists to avoid.
        self._pending_manual: tuple[float, float] | None = None
        self._stats = SupervisorStats()
        self._on_restart_request: Callable[[str], None] | None = None

    # ------------------------------------------------------------------ #
    # Construction helpers
    # ------------------------------------------------------------------ #

    def _build_panel(self, *, use_gpio: bool) -> ButtonPanel | None:
        """A GPIO panel, or ``None`` for a touch-only kiosk.

        Two legitimate reasons to end up with ``None``, and both are ordinary
        rather than exceptional:

        * No button map configured. Plenty of installs are a tablet in a
          housing with no switch panel.
        * A button map is configured but ``use_gpio`` is false — the test
          environment, or a bench dry-run. Returning the abstract base class
          here would be wrong: it has no pin access, so its poll thread would
          throw on every cycle forever. Tests inject a real panel through the
          ``panel`` argument instead.
        """
        try:
            buttons = self.screen.button_map()
        except Exception:  # noqa: BLE001 — validate() already rejected bad ones
            return None
        if not buttons or not use_gpio:
            return None
        specs: list[ButtonSpec] = specs_from_config(
            buttons, hold_ms=self.screen.safety_hold_ms, labels=DEFAULT_LABELS
        )
        try:
            return GpioButtonPanel(
                specs,
                debounce_ms=self.screen.button_debounce_ms,
                pullup=self.screen.button_pullup,
                on_event=self._on_button,
            )
        except Exception as exc:  # noqa: BLE001
            self.events.warn(
                "screen",
                f"physical button panel disabled: {exc}. The kiosk still works "
                f"from the touchscreen, but ABORT is no longer reachable by feel.",
            )
            return None

    def set_restart_handler(self, handler: Callable[[str], None] | None) -> None:
        """Tell the supervisor who restarts the process.

        Injected rather than assumed so this module never imports ``os`` and
        never kills anything by surprise. The production wiring is
        ``os.execv`` in ``screen_pi/main.py``, and tests pass a recorder.
        """
        self._on_restart_request = handler

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self.app.start()
        self.health.start()
        self.liveness_thread.start()
        if self.panel is not None:
            self.panel.start()
        self._log_plan()

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        if self.panel is not None:
            self.panel.stop()
        self.liveness_thread.stop()
        self.health.stop()
        self.app.stop()

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def _log_plan(self) -> None:
        plan = self._plan
        if plan.verdict is budget_mod.BudgetVerdict.OVER:
            self.events.fail("budget", plan.summary())
            for reason in plan.reasons:
                self.events.fail("budget", reason)
        elif plan.verdict is budget_mod.BudgetVerdict.TIGHT:
            self.events.warn("budget", plan.summary())
            for reason in plan.reasons:
                self.events.warn("budget", reason)
        else:
            self.events.info("budget", plan.summary())
        for advice in plan.advisory():
            self.events.info("budget", advice)

    # ------------------------------------------------------------------ #
    # Periodic tick — called from the UI timer
    # ------------------------------------------------------------------ #

    def tick(self) -> None:
        """One cycle of derived state. Must be called from the UI thread.

        Order matters and is not alphabetical:

        1. ``app.refresh()`` recomputes ``snapshot.updated_age_s``, which the
           staleness check below depends on.
        2. Sample margin and budget, so this tick's block list is computed
           from this tick's numbers.
        3. Publish the block list.
        4. *Then* let the arm gate evaluate its hold — it re-checks the blocks
           as it completes, so a link that died during a 1.5 s hold is caught
           at the moment of firing rather than 1.5 s earlier.

        This is the only place that reads the link counters and updates the
        margin estimator, so the estimator's inputs are always a consistent
        pair of samples rather than whatever the last two call sites happened
        to pass.
        """
        self.heartbeat.beat()
        self.app.refresh()
        self._sample_margin()
        self._sample_budget()
        self._publish_blocks()
        self.arm.tick()

    def _sample_margin(self) -> None:
        stats = self.app.link.stats()
        rx = int(stats.get("telemetry_rx", 0) or 0)
        delta_rx = max(0, rx - self._prev_rx)
        self._prev_rx = rx
        rtt = float(stats.get("rtt_ms", -1.0))
        state = str(self.app.link.state.value)

        # Expected packets, derived from the boat's configured rate rather than
        # from what arrived, so a link dropping half its telemetry measures as
        # 50 % loss rather than reporting a clean bill of health.
        rate = _telemetry_rate_hint(self.cfg)
        elapsed = self._budget_elapsed()
        expected = round(rate * elapsed)

        if state in _LINK_DOWN or elapsed <= 0:
            # No link: measuring loss against a link that is not there just
            # produces a meaningless number. Reset the baseline instead, and
            # let UNKNOWN be the honest answer.
            self.margin.reset()
            return
        self.margin.observe(rtt, delta_rx, expected, now=self._now())

    def _budget_elapsed(self) -> float:
        """Seconds since the last margin sample, clamped to something sane."""
        now = self._now()
        if self._margin_reset_at is None:
            self._margin_reset_at = now
            return 0.0
        elapsed = now - self._margin_reset_at
        if elapsed < 0 or elapsed > 60.0:
            # Clock jumped, or the UI was blocked for a minute. Either way the
            # previous baseline is meaningless.
            self._margin_reset_at = now
            return 0.0
        self._margin_reset_at = now
        return elapsed

    def _sample_budget(self) -> None:
        report = self.budget.sample(now=self._now())
        if report is None:
            return
        previous = self._last_budget
        self._last_budget = report
        if previous is None or previous.verdict is not report.verdict:
            sev = {
                budget_mod.BudgetVerdict.OK: Severity.INFO,
                budget_mod.BudgetVerdict.UNKNOWN: Severity.WARNING,
                budget_mod.BudgetVerdict.TIGHT: Severity.WARNING,
                budget_mod.BudgetVerdict.OVER: Severity.FAIL,
            }[report.verdict]
            for reason in report.reasons or (report.summary(),):
                self.events.emit(sev, "budget", reason)

    def _publish_blocks(self) -> None:
        """Tell the arm gate what is currently wrong, in priority order.

        Every condition here is derived from something the *boat* has said or
        something the *radio* has demonstrably failed to deliver. Nothing is
        guessed, and nothing is invented to make the operator's life harder:
        if the boat has a mission and the link is clean, the arm proceeds.
        """
        blocks: list[str] = []
        link_state = str(self.app.link.state.value)
        if link_state in _LINK_DOWN:
            blocks.append(ArmBlock.NO_LINK.value)
        elif link_state in _LINK_DEGRADED:
            blocks.append(ArmBlock.LINK_STALE.value)

        snap = self.app.snapshot
        if link_state not in _LINK_DOWN:
            age = snap.updated_age_s
            if age > self.cfg.stale_telemetry_s:
                blocks.append(ArmBlock.TELEMETRY_STALE.value)

        if self._recent_alarm():
            blocks.append(ArmBlock.ALARM.value)

        if not self._has_loaded_mission():
            blocks.append(ArmBlock.NO_MISSION.value)

        if self.margin.current.quality in (
            health_mod.LinkQuality.POOR,
            health_mod.LinkQuality.CRITICAL,
        ):
            blocks.append(ArmBlock.LINK_MARGIN.value)

        self.arm.set_blocks(*blocks)
        # The gate shows the mission it is arming, so it needs to be told.
        self.arm.set_mission(self.app.snapshot.mission_id)

    def _recent_alarm(self) -> bool:
        """Is there a *current* failure, as opposed to one that ever happened?

        ``EventLog.worst_since_start()`` is the obvious call here and it is the
        wrong one. It is monotonic: a single failure ten minutes ago — a UI
        stall, a budget overrun the operator has since fixed by turning the
        frame rate down — would block arming for the rest of the survey with
        no way to clear it except restarting the kiosk. An interlock the
        operator cannot clear is an interlock they learn to work around, and
        the workaround is to turn the interlock off.

        So the window is bounded. A failure the operator can still see and act
        on blocks; one that has aged out does not.
        """
        # ``time.monotonic()`` and not ``self._clock``: ``LogEvent.mono_time``
        # is stamped by EventLog with the real monotonic clock, so that is the
        # only clock its timestamps are comparable with. Substituting the
        # injectable clock here would make the window depend on whichever
        # clock the caller happened to supply.
        cutoff = time.monotonic() - ALARM_WINDOW_S
        for ev in reversed(self.events.recent(200)):
            if ev.mono_time < cutoff:
                break
            if ev.severity is Severity.FAIL:
                return True
        return False

    def _has_loaded_mission(self) -> bool:
        """Does the boat currently have a mission? Best effort, never raises.

        The boat reports its ``mission_id`` in every telemetry envelope, so
        this is the boat's own answer rather than a guess from the console's
        transfer state. ``"-"`` is the console's placeholder for "none", and
        must not be treated as a loaded mission.
        """
        try:
            mission_id = self.app.snapshot.mission_id
        except Exception:  # noqa: BLE001
            return False
        return bool(mission_id) and mission_id != "-"

    # ------------------------------------------------------------------ #
    # Command dispatch — the one place gating is decided
    # ------------------------------------------------------------------ #

    def dispatch(self, command: str, **kwargs: Any) -> DispatchResult:
        """Send a command to the boat, honouring the interlock.

        This is the single choke point. Anything that can reach the boat from
        the kiosk goes through here, which is what makes the rule
        "start is gated, stop is not" auditable in one place instead of
        trusted to be respected at a dozen call sites.
        """
        name = str(command).upper()
        # Resolve the handler *first*. A name that does not exist cannot be
        # gated, and reporting "hold the arm control" for a typo would send the
        # operator to perform a gesture that cannot possibly help.
        handler = self._handler_for(name)
        if handler is None:
            detail = f"unknown command {name!r}"
            with self._lock:
                self._stats.commands_refused += 1
            self.events.warn("arm", detail)
            return DispatchResult(ok=False, command=name, detail=detail)

        if name in GATED_COMMANDS:
            status = self.arm.status
            if self.screen.require_two_step_arm and not status.can_start():
                if status.phase is ArmPhase.BLOCKED:
                    detail = status.block_advice or "preconditions not met"
                elif status.phase is ArmPhase.ARMED:
                    detail = "already armed"
                else:
                    detail = (
                        "hold the arm control for "
                        f"{self.screen.arm_hold_ms / 1000:.1f} s first"
                    )
                with self._lock:
                    self._stats.commands_refused += 1
                self.events.warn("arm", f"{name} refused: {detail}")
                return DispatchResult(ok=False, command=name, detail=detail)

        with self._lock:
            self._stats.commands_sent += 1
            self._stats.by_command[name] = self._stats.by_command.get(name, 0) + 1
            if name in SAFETY_COMMANDS and name != "REQUEST_STATUS":
                self._stats.safety_commands += 1

        ticket = handler(**kwargs)
        self.events.info("cmd", f"{name} -> boat")
        return DispatchResult(ok=True, command=name, ticket=ticket)

    def _handler_for(self, name: str) -> Callable[..., Any] | None:
        table: dict[str, Callable[..., Any]] = {
            "START_MISSION": self.app.start_mission,
            "PAUSE": self.app.pause,
            "RESUME": self.app.resume,
            "HOLD": self.app.hold,
            "RETURN_HOME": self.app.return_home,
            "ABORT": self.app.abort,
            "REQUEST_STATUS": self.app.request_status,
            "LOAD_MISSION": self.app.load_mission,
            "MANUAL": self.app.manual,
            "AUTO": self.app.auto,
        }
        return table.get(name)

    def send_safety(self, command: str, **kwargs: Any) -> DispatchResult:
        """Bypass the interlock explicitly, for stop commands only.

        Provided so the intent is legible at the call site. If this ever grows
        an arm in it, the bypass becomes the vulnerability.
        """
        name = str(command).upper()
        if name not in SAFETY_COMMANDS:
            return DispatchResult(
                ok=False,
                command=name,
                detail=f"{name} is not a safety command and cannot bypass the interlock",
            )
        return self.dispatch(name, **kwargs)

    def _on_arm_fire(self) -> None:
        """The interlock completed its gesture. The only place START is sent.

        Deliberately does *not* go through :meth:`dispatch`. By the time the
        gate fires, its own phase is ARMED, and ``dispatch`` refuses anything
        that is not READY — so routing START back through the gate that just
        approved it would refuse every arm. The interlock and the dispatch
        check are the same rule applied once, not twice.

        The arm is released immediately afterwards: the gesture is one-shot,
        so a held button cannot relaunch the boat every few seconds.
        """
        self.events.ok("arm", "arm gesture confirmed — sending START_MISSION")
        handler = self._handler_for("START_MISSION")
        if handler is None:
            self.arm.disarm()
            return
        with self._lock:
            self._stats.commands_sent += 1
            self._stats.by_command["START_MISSION"] = (
                self._stats.by_command.get("START_MISSION", 0) + 1
            )
        try:
            handler()
        except Exception as exc:  # noqa: BLE001 — never leave the gate latched
            self.events.fail("arm", f"START_MISSION could not be sent: {exc}")
        finally:
            self.arm.disarm()

    # ------------------------------------------------------------------ #
    # Physical buttons
    # ------------------------------------------------------------------ #

    def _on_button(self, event: ButtonEvent) -> None:
        """Called from the button poll thread on every debounced event.

        Only the *decision* happens here. The actual send is handed to the UI
        thread via :meth:`request_safety`, because
        :class:`gs.app.GroundStationApp`'s command methods touch shared
        console state that the UI also reads.
        """
        self.events.info("panel", event.summary())
        name = event.button.value
        kind = event.kind.value

        if name == Button.START.value:
            if kind == "PRESS":
                self._press_start()
            elif kind == "RELEASE":
                # Releasing a half-completed hold abandons it. Without this the
                # operator who starts pressing the button, changes their mind,
                # and lets go would still arm the boat later.
                self.arm.release()
            return

        if kind not in ("PRESS", "HOLD_COMPLETE"):
            return

        # Any safety control cancels an arm in progress. Half a gesture towards
        # "run the boat" followed by an operator who then hits ABORT must not
        # leave the interlock counting down to a launch.
        self.arm.disengage("safety control pressed")
        if name == Button.ABORT.value:
            self.request_safety("ABORT")
        elif name in (Button.HOLD.value, Button.RETURN_HOME.value, Button.PAUSE.value):
            self.request_safety(name)

    def _press_start(self) -> None:
        """A physical START press. Feeds the interlock, or goes straight out.

        With the two-step arm required, this starts the hold gesture. With it
        disabled — a deliberate configuration for a supervised bench — the
        button is the operator's only start control, so it sends directly. A
        start button that silently does nothing is the worst possible outcome
        for a control whose whole purpose is to work.
        """
        if self.screen.require_two_step_arm:
            self.arm.press()
        else:
            self._queue("START_MISSION")

    def request_safety(self, command: str) -> None:
        """Queue a safety command for the UI thread to send."""
        self._queue(command)

    def request_command(self, command: str) -> None:
        """Queue an ordinary command for the UI thread to send."""
        self._queue(command)

    def request_manual_setpoint(self, throttle_pct: float, steering_pct: float) -> None:
        """Remember the newest manual stick position for the UI thread.

        Overwrites rather than queues: at 10 Hz a queue would drain slower
        than it fills and the boat would drive on a throttle the operator
        released seconds ago.
        """
        with self._lock:
            self._pending_manual = (float(throttle_pct), float(steering_pct))

    def press_start(self) -> ArmStatus:
        """The on-screen ARM control went down.

        The same entry point the physical START button uses, so a touchscreen
        hold and a button hold are one gesture with one interlock rather than
        two that can disagree. Returns the resulting status so a caller can
        paint the progress.
        """
        self._press_start()
        return self.arm_status

    def release_start(self) -> ArmStatus:
        """The on-screen ARM control came up. Abandoning a half-gesture."""
        return self.arm.release()

    def _queue(self, command: str, **kwargs: Any) -> None:
        with self._lock:
            self._pending_cmds.append((str(command).upper(), dict(kwargs)))

    def drain_pending(self) -> list[DispatchResult]:
        """Send anything the button thread queued. UI thread only.

        Queued rather than sent inline because the console's command methods
        are not documented as thread-safe and the UI reads the same state five
        times a second. Safety commands go through :meth:`send_safety` so the
        intent stays legible; ordinary ones go through :meth:`dispatch`, which
        applies the interlock.
        """
        with self._lock:
            queued = list(self._pending_cmds)
            self._pending_cmds.clear()
            manual = self._pending_manual
            self._pending_manual = None
        out: list[DispatchResult] = []
        for name, kwargs in queued:
            if name in SAFETY_COMMANDS:
                out.append(self.send_safety(name, **kwargs))
            else:
                out.append(self.dispatch(name, **kwargs))
        if manual is not None:
            # Setpoints go straight to the console model: they are not a
            # mission command, must not be counted as one, and must never be
            # retried. ``request_manual_setpoint`` already replaced any older
            # value, so at most one datagram leaves per UI tick.
            try:
                self.app.manual_control(manual[0], manual[1])
            except Exception as exc:  # noqa: BLE001 — a bad tick must not kill the UI
                self.events.fail("cmd", f"manual setpoint not sent: {exc}")
        return out

    # ------------------------------------------------------------------ #
    # Health and liveness callbacks
    # ------------------------------------------------------------------ #

    def _on_health(self, health: health_mod.HostHealth) -> None:
        with self._lock:
            self._last_health = health

    def _on_ui_stall(self, reason: str, liveness: Liveness) -> None:
        self.events.fail("ui", f"UI stalled — {reason}")
        decision = self.restart_policy.decide(liveness)
        if not decision.should_restart:
            return
        self.liveness_watchdog.record_restart()
        self.events.warn(
            "ui",
            f"restarting the UI (attempt "
            f"{self.liveness_watchdog.restarts_in_window} of "
            f"{self.screen.ui_restart_max}) after {decision.waited_s:.0f} s",
        )
        if self._on_restart_request is not None:
            self._on_restart_request(reason)

    def _on_restart_budget_exhausted(self, reason: str) -> None:
        self.events.critical(
            "ui",
            f"{reason}. The kiosk is NOT self-healing any more — this display "
            f"is not showing live boat state. Do not trust it; use the boat's "
            f"own failsafe.",
        )

    # ------------------------------------------------------------------ #
    # Read-only views for the UI
    # ------------------------------------------------------------------ #

    @property
    def arm_status(self) -> ArmStatus:
        return self.arm.status

    @property
    def link_margin(self) -> health_mod.LinkMargin:
        return self.margin.current

    @property
    def budget_report(self) -> budget_mod.BudgetReport:
        with self._lock:
            return self._last_budget or self._plan

    @property
    def host_health(self) -> health_mod.HostHealth | None:
        with self._lock:
            return self._last_health

    @property
    def liveness(self) -> Liveness:
        return self.liveness_watchdog.status

    def stats(self) -> SupervisorStats:
        with self._lock:
            return SupervisorStats(
                commands_sent=self._stats.commands_sent,
                commands_refused=self._stats.commands_refused,
                safety_commands=self._stats.safety_commands,
                by_command=dict(self._stats.by_command),
            )


def _telemetry_rate_hint(gs_cfg: GSConfig) -> float:
    """Best guess at the boat's telemetry rate.

    The screen Pi cannot read the boat's config over the link, so this is an
    assumption stated as a default. It is used only to compute *expected*
    packet counts for the loss figure, so being wrong shows up as a
    consistently wrong loss percentage, not as a safety decision. The arm gate
    never consults it.
    """
    del gs_cfg
    return 5.0


__all__ = [
    "GATED_COMMANDS",
    "SAFETY_COMMANDS",
    "DispatchResult",
    "Supervisor",
    "SupervisorStats",
]
