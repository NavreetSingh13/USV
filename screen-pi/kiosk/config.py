"""Screen-Pi kiosk configuration.

This is the *second* config object on the screen Pi, alongside the console's
own :class:`gs.config.GSConfig`. The split is deliberate:

``GSConfig``
    Everything about the radio link to the boat: addresses, ports, retry
    budgets, video, recording. It must agree with the boat's
    ``config/link.yaml``.

``ScreenConfig`` (this module)
    Everything about the *display and the box it is bolted to*: fullscreen,
    touch ergonomics, physical buttons, the arming interlock, the health
    thresholds for the Pi itself, the link airtime budget, and crash
    recovery.

Keeping them apart means a screen-Pi problem (a wedged display, a thermal
throttle, a fat-fingered START) can never be caused by, or misdiagnosed as,
a radio problem, and each file can be reviewed by whoever owns that concern.

Validation is deliberately unforgiving. A kiosk that boots with a subtly wrong
arming interlock or a 60 ms button debounce is a kiosk that arms a boat from
a fingerprint, so bad values fail at startup with a message that names the
consequence rather than the type error.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import yaml

SCREEN_CONFIG_VERSION = 1

DEFAULT_SCREEN_CONFIG_PATH = Path("config/screen.yaml")

#: Physical buttons the kiosk knows how to bind to a BCM GPIO. Restricted to
#: the actions that must be reachable without looking at the screen.
BINDABLE_BUTTONS = ("ABORT", "HOLD", "RETURN_HOME", "PAUSE", "RESUME", "START")

#: Buttons whose press is a deliberate, non-accidental act. A hold gesture is
#: required for these so a sleeve, a splash or a knocked cable cannot stop a
#: survey. ABORT is deliberately NOT here: it must be the fastest action.
HOLD_REQUIRED_BUTTONS = ("HOLD", "RETURN_HOME", "PAUSE", "RESUME", "START")

#: Minimum touch target in pixels. 48 px is the smallest reliably hittable
#: target for a wet finger on a 7" 800x480 panel at arm's length; below ~44
#: the mis-touch rate on a moving boat is unacceptable for a control that
#: arms a thruster.
MIN_TOUCH_TARGET_PX = 44

#: Shortest acceptable deliberate hold. Under 600 ms a press is a tap by any
#: human measurement, so anything below that cannot be what the operator
#: thinks it is.
MIN_ARM_HOLD_MS = 600

#: Shortest acceptable button debounce. Mechanical buttons on a boat bounce
#: for 5-20 ms; a GPIO on a Pi can also pick up noise from the ESC PWM lines.
#: Under 15 ms a single press can produce several.
MIN_DEBOUNCE_MS = 15


class ScreenConfigError(ValueError):
    """Raised for a missing, malformed or unsafe screen-Pi config."""


@dataclass
class ScreenConfig:
    """Display, input, health and recovery policy for the screen Pi."""

    # -- what this kiosk is supervising ------------------------------------- #
    ground_config: str = ""
    """Path to the console/boat configuration this kiosk is paired with.

    A dependency rather than a duplicate, on purpose. The boat's own config
    says what the boat sends; a kiosk that kept its own copy would plan its
    link budget against settings the boat stopped using, and the first sign
    of it would be a survey that loses video at 800 m.

    Empty means "work it out": the loader searches the config file's own
    directory, then the usual places in this repository, and reports every
    place it looked if it finds nothing. A single baked-in relative path would
    be wrong in at least one of the two layouts this software runs in — the
    repository and the deployed bundle.
    """

    # -- display ----------------------------------------------------------- #
    fullscreen: bool = False
    """Run the console undecorated and full-screen.

    Default is windowed so the operator can access the taskbar on startup
    (for Wi-Fi/network setup and desktop access). Set true for a dedicated
    kiosk deployment once the station is configured.
    """

    cursor_hide_ms: int = 3000
    """Hide the pointer after this long without movement. 0 disables."""

    min_width: int = 800
    min_height: int = 480
    """Floor the window will not go below.

    The console's own layout assumes room for a map, a camera pane and a
    telemetry column at once. On a smaller panel than this those three compete
    and the map — the thing the operator steers by — is what gets squeezed.
    """

    text_scale: float = 1.0
    """Multiplier on every font size. Raise it for sunlight readability or a
    long-sighted operator; the console measures its own layout from these
    numbers, so it stays legible rather than merely large."""

    touch_target_px: int = 48
    """Minimum edge length of a command button."""

    show_log_panel: bool = True
    """The event log is how the operator audits what the boat did. It is
    hidden by default on very small panels only, never by default."""

    log_panel_rows: int = 8

    # -- physical buttons ---------------------------------------------------- #
    gpio_buttons: str = ""
    """``"ABORT=17,HOLD=27,RETURN_HOME=22"``.

    Empty means the kiosk is touch-only. This is the feature that makes the
    screen Pi usable as a real remote: ABORT, HOLD and RETURN_HOME reachable
    without looking at the display, which is the situation they exist for.
    """

    button_debounce_ms: int = 40
    button_pullup: bool = True
    """BCM GPIO idle level. A momentary button to GND is active-low, which is
    how every marine push-button is actually wired."""

    safety_hold_ms: int = 1200
    """How long a HOLD/RETURN/PAUSE button must be held before it fires."""

    abort_immediate: bool = True
    """ABORT fires on press, with no hold and no confirmation.

    Never turn this off. It is the one control where every millisecond of
    gate is a millisecond the boat keeps thrusting, and the protocol's
    critical-retry path already makes the packet itself reliable.
    """

    # -- arming interlock ----------------------------------------------------- #
    require_two_step_arm: bool = True
    """Require a deliberate arm gesture before START is sent.

    On a touchscreen there is no F5-to-undo and no chance to notice a
    mis-press, and START is the command that arms two 50 A thrusters. A
    two-step gesture costs one second and removes an entire class of accident.
    """

    arm_hold_ms: int = 1500
    """How long the operator must hold the arm control."""

    arm_countdown_s: float = 3.0
    """Unarmed countdown shown after the hold completes.

    A last look at the survey area before the boat moves, and a window in
    which letting go of a physical button or tapping CANCEL aborts the whole
    thing. Set to 0 to start immediately on a confirmed hold.
    """

    # -- UI liveness / crash recovery ---------------------------------------- #
    ui_watchdog_s: float = 8.0
    """The UI must tick at least this often or the kiosk declares itself
    frozen and restarts. Covers the failure a Python-level try/except cannot:
    a Tk call that blocks forever inside the event loop."""

    ui_restart_max: int = 5
    """Restarts allowed inside ``restart_window_s`` before the kiosk gives up
    and stays down loudly. A crash loop that silently respawns forever is how
    you end up with a boat that is supervised by a box that is not running."""

    restart_backoff_s: float = 3.0
    restart_window_s: float = 300.0

    # -- screen-Pi health ------------------------------------------------------ #
    health_interval_s: float = 5.0
    cpu_temp_warn_c: float = 78.0
    cpu_temp_crit_c: float = 85.0
    """Raspberry Pi 5 throttles at 80 C and shuts down near 90 C. A kiosk in
    a sunlit boat console is a thermal problem waiting to happen, and a
    throttled Pi drops video frames exactly when the operator needs them."""

    storage_path: str = "/"
    storage_warn_free_mb: int = 2000
    storage_crit_free_mb: int = 500
    """Free space on the card holding the telemetry CSV. A full SD card stops
    the recording mid-survey, which loses the survey."""

    ram_warn_free_mb: int = 200
    ram_crit_free_mb: int = 80

    # -- link airtime budget ---------------------------------------------------- #
    link_budget_kbps: float = 1500.0
    """Usable payload rate assumed for the HaLow hop, in kbit/s.

    Deliberately far below the 802.11ah PHY maximum. The PHY rate is
    negotiated per-frame and collapses at range; what matters for a 1 km link
    is the rate you still hold at 1 km, which must be measured. Until it is,
    assume the pessimistic figure and treat the budget as a real constraint.
    """

    telemetry_bytes: int = 1200
    """Measured or estimated size of one telemetry envelope. Used only for
    the airtime budget and the stats line, never to limit the protocol."""

    video_budget_pct: float = 60.0
    """Maximum share of the budget video may take. The remaining 40 % is
    headroom for telemetry, ACKs, file transfers and MAC retries — and MAC
    retries are the item that grows fastest exactly when you are at range."""

    video_assume_fps: float = 10.0
    video_assume_width: int = 320
    video_assume_quality: int = 50
    """What we *assume* the boat is configured to send, used only by the
    startup airtime plan.

    These are a prediction, not a setting: the boat's own config is the truth
    and lives in the boat's repository, so when it changes these must change
    with it. ``BudgetMonitor`` cross-checks the assumption against measured
    throughput and says so when the boat is sending more than this.

    The defaults are deliberately modest — 320 px at 10 fps. A 1500 kbps
    usable hop is not much, and on a link where the operator may be a kilometre
    from the boat, command and telemetry integrity outrank picture quality. A
    blurry picture that never drops a telemetry packet is worth more than a
    sharp one that makes the boat's position stale. Raise these only once a
    range test has shown the link really holds more than the assumed figure.
    """

    # -- session ----------------------------------------------------------------- #
    auto_start: bool = True
    """Bring the link up without waiting for a button press, so a rebooted
    Pi resumes supervising the boat instead of leaving it unsupervised while
    someone stares at a splash screen."""

    idle_lock_s: float = 0.0
    """Dim the console after this long with no touch. 0 disables. Dimming, not
    locking: the screen must still show the boat's state to anyone who walks
    up to it."""

    idle_lock_dim: float = 0.4

    # -- video recording to disk -------------------------------------------------- #
    record_video: bool = False
    video_dir: str = "./output/video"
    video_max_minutes: int = 120
    video_max_mb: int = 2048
    """Both caps enforced, and the smaller one wins. An SD card filled by an
    unbounded recording takes the telemetry log with it."""

    # -- logging ------------------------------------------------------------------- #
    log_to_file: bool = True
    event_log_dir: str = "./logs"
    log_max_mb: int = 8

    # ---------------------------------------------------------------------- #
    # Derived helpers
    # ---------------------------------------------------------------------- #
    def button_map(self) -> dict[str, int]:
        """Parse ``gpio_buttons`` into ``{ACTION: bcm_gpio}``.

        Raises on a malformed entry rather than ignoring it. A typo that
        silently binds nothing means the operator discovers the missing
        ABORT button at the moment they need it.
        """
        out: dict[str, int] = {}
        for chunk in self.gpio_buttons.split(","):
            item = chunk.strip()
            if not item:
                continue
            if "=" not in item:
                raise ScreenConfigError(
                    f"gpio_buttons entry {item!r} must be ACTION=GPIO, e.g. ABORT=17"
                )
            name, _, raw = item.partition("=")
            name = name.strip().upper()
            if name not in BINDABLE_BUTTONS:
                raise ScreenConfigError(
                    f"unknown button {name!r} in gpio_buttons; bindable: "
                    f"{', '.join(BINDABLE_BUTTONS)}"
                )
            try:
                pin = int(raw)
            except ValueError as exc:
                raise ScreenConfigError(
                    f"gpio_buttons entry {item!r} has a non-integer GPIO: {raw!r}"
                ) from exc
            if not 0 <= pin <= 27:
                raise ScreenConfigError(
                    f"gpio_buttons entry {item!r} uses BCM GPIO {pin}, which is "
                    f"not a valid user GPIO (0-27)"
                )
            if pin in out.values():
                raise ScreenConfigError(
                    f"BCM GPIO {pin} is bound to more than one button in "
                    f"gpio_buttons"
                )
            out[name] = pin
        return out

    def validate(self) -> None:
        """Raise :class:`ScreenConfigError` on anything unsafe or impossible."""
        # -- display ------------------------------------------------------- #
        if self.min_width < 480 or self.min_height < 320:
            raise ScreenConfigError(
                f"min_width/min_height must be at least 480x320, got "
                f"{self.min_width}x{self.min_height} — below that the console "
                f"cannot show the map and the telemetry at the same time"
            )
        if not 0.5 <= self.text_scale <= 3.0:
            raise ScreenConfigError(
                f"text_scale must be between 0.5 and 3.0, got {self.text_scale}"
            )
        if self.touch_target_px < MIN_TOUCH_TARGET_PX:
            raise ScreenConfigError(
                f"touch_target_px must be >= {MIN_TOUCH_TARGET_PX}, got "
                f"{self.touch_target_px}. Smaller targets get missed by a wet "
                f"finger on a moving boat."
            )
        if self.log_panel_rows < 3:
            raise ScreenConfigError("log_panel_rows must be >= 3")
        if self.cursor_hide_ms < 0:
            raise ScreenConfigError("cursor_hide_ms must be >= 0")

        # -- buttons -------------------------------------------------------- #
        try:
            buttons = self.button_map()
        except ScreenConfigError as exc:
            raise ScreenConfigError(str(exc)) from exc
        for name, pin in buttons.items():
            if self.button_pullup and pin in (0, 2):
                raise ScreenConfigError(
                    f"{name} is bound to BCM GPIO {pin}, which is reserved "
                    f"(HWDW / ID_SD) and cannot be used as a button input"
                )
        if self.button_debounce_ms < MIN_DEBOUNCE_MS:
            raise ScreenConfigError(
                f"button_debounce_ms must be >= {MIN_DEBOUNCE_MS}, got "
                f"{self.button_debounce_ms} — GPIO noise from the ESC PWM "
                f"lines will fire buttons twice"
            )
        if self.safety_hold_ms < MIN_ARM_HOLD_MS:
            raise ScreenConfigError(
                f"safety_hold_ms must be >= {MIN_ARM_HOLD_MS}, got "
                f"{self.safety_hold_ms}. Below that a hold is a tap, and the "
                f"interlock it belongs to would not be an interlock."
            )
        if not self.abort_immediate:
            raise ScreenConfigError(
                "abort_immediate must stay true. ABORT is the last-resort "
                "control; gating it behind a hold or a confirmation adds "
                "delay to the one command that must never be delayed."
            )

        # -- arming ---------------------------------------------------------- #
        if self.arm_hold_ms < MIN_ARM_HOLD_MS:
            raise ScreenConfigError(
                f"arm_hold_ms must be >= {MIN_ARM_HOLD_MS}, got "
                f"{self.arm_hold_ms} — a shorter gesture is indistinguishable "
                f"from a mis-tap"
            )
        if self.arm_countdown_s < 0 or self.arm_countdown_s > 30:
            raise ScreenConfigError(
                f"arm_countdown_s must be between 0 and 30, got "
                f"{self.arm_countdown_s}"
            )
        if not self.require_two_step_arm and not self.gpio_buttons:
            raise ScreenConfigError(
                "require_two_step_arm is off AND no physical buttons are "
                "bound: a single tap on a touchscreen would arm the boat"
            )

        # -- recovery ---------------------------------------------------------- #
        if self.ui_watchdog_s <= 0:
            raise ScreenConfigError("ui_watchdog_s must be > 0")
        if self.ui_restart_max < 0:
            raise ScreenConfigError("ui_restart_max must be >= 0")
        if self.restart_backoff_s < 0:
            raise ScreenConfigError("restart_backoff_s must be >= 0")
        if self.restart_window_s <= 0:
            raise ScreenConfigError("restart_window_s must be > 0")
        if self.ui_watchdog_s > self.restart_window_s:
            raise ScreenConfigError(
                f"ui_watchdog_s ({self.ui_watchdog_s}s) exceeds "
                f"restart_window_s ({self.restart_window_s}s), so a kiosk that "
                f"freezes would be restarted inside the window that defines "
                f"what counts as a crash loop"
            )

        # -- health -------------------------------------------------------------- #
        if self.health_interval_s <= 0:
            raise ScreenConfigError("health_interval_s must be > 0")
        if not 30.0 <= self.cpu_temp_warn_c <= self.cpu_temp_crit_c <= 100.0:
            raise ScreenConfigError(
                f"cpu temperatures must satisfy 30 <= warn ({self.cpu_temp_warn_c}) "
                f"<= crit ({self.cpu_temp_crit_c}) <= 100"
            )
        if self.storage_warn_free_mb <= 0:
            raise ScreenConfigError("storage_warn_free_mb must be > 0")
        if not 0 < self.storage_crit_free_mb <= self.storage_warn_free_mb:
            raise ScreenConfigError(
                f"storage_crit_free_mb ({self.storage_crit_free_mb}) must be > 0 "
                f"and <= storage_warn_free_mb ({self.storage_warn_free_mb})"
            )
        if not 0 < self.ram_crit_free_mb <= self.ram_warn_free_mb:
            raise ScreenConfigError(
                f"ram_crit_free_mb ({self.ram_crit_free_mb}) must be > 0 and "
                f"<= ram_warn_free_mb ({self.ram_warn_free_mb})"
            )
        if not self.storage_path.startswith("/"):
            raise ScreenConfigError(
                f"storage_path must be an absolute path, got "
                f"{self.storage_path!r} — a relative path would be measured "
                f"against whatever directory the kiosk happened to start in"
            )

        # -- airtime budget -------------------------------------------------------- #
        if self.link_budget_kbps <= 0:
            raise ScreenConfigError("link_budget_kbps must be > 0")
        if not 5.0 <= self.video_budget_pct <= 95.0:
            raise ScreenConfigError(
                f"video_budget_pct must be between 5 and 95, got "
                f"{self.video_budget_pct} — above 95 there is no airtime left "
                f"for telemetry, ACKs and MAC retries"
            )
        if self.telemetry_bytes < 100 or self.telemetry_bytes > 60_000:
            raise ScreenConfigError(
                f"telemetry_bytes must be between 100 and 60000, got "
                f"{self.telemetry_bytes}"
            )

        # -- session ------------------------------------------------------------------ #
        if self.idle_lock_s < 0:
            raise ScreenConfigError("idle_lock_s must be >= 0")
        if not 0.1 <= self.idle_lock_dim <= 1.0:
            raise ScreenConfigError(
                f"idle_lock_dim must be between 0.1 and 1.0, got "
                f"{self.idle_lock_dim} — dimming to near-black hides the boat"
            )

        # -- recording -------------------------------------------------------------------- #
        if self.video_max_minutes <= 0:
            raise ScreenConfigError("video_max_minutes must be > 0")
        if self.video_max_mb < 16:
            raise ScreenConfigError("video_max_mb must be >= 16")
        if self.record_video and not self.video_dir:
            raise ScreenConfigError("record_video is on but video_dir is empty")
        if self.log_max_mb < 1:
            raise ScreenConfigError("log_max_mb must be >= 1")


def _coerce(name: str, value: Any, target: Any) -> Any:
    try:
        if target is bool:
            if isinstance(value, bool):
                return value
            # Only the exact strings YAML would produce for a boolean. Being
            # lax here would let "no" become True and quietly turn a safety
            # interlock off.
            if isinstance(value, str):
                low = value.strip().lower()
                if low in ("true", "yes", "on"):
                    return True
                if low in ("false", "no", "off"):
                    return False
            raise TypeError("not a bool")
        if target is int:
            if isinstance(value, bool):
                raise TypeError("bool is not an int here")
            return int(value)
        if target is float:
            if isinstance(value, bool):
                raise TypeError("bool is not a float here")
            return float(value)
        return str(value)
    except (TypeError, ValueError) as exc:
        raise ScreenConfigError(
            f"{name}: cannot read {value!r} as {getattr(target, '__name__', target)}"
        ) from exc


def load_screen_config(
    path: str | Path | None = None, *, base: ScreenConfig | None = None
) -> ScreenConfig:
    """Load, coerce and validate the screen-Pi YAML config.

    A missing file is not an error: the built-in defaults are a working
    kiosk. A file that exists but is wrong **is** an error, and an unknown
    key is never silently ignored — a typo that leaves ``arm_hold_ms`` at its
    default looks configured and is not.
    """
    cfg = base or ScreenConfig()
    p = Path(path) if path is not None else DEFAULT_SCREEN_CONFIG_PATH
    if not p.is_file():
        cfg.validate()
        return cfg

    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ScreenConfigError(f"malformed YAML in {p}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ScreenConfigError(f"config root must be a mapping in {p}")

    version = raw.get("config_version", SCREEN_CONFIG_VERSION)
    if version != SCREEN_CONFIG_VERSION:
        raise ScreenConfigError(
            f"unsupported config_version {version!r} in {p}; expected "
            f"{SCREEN_CONFIG_VERSION}"
        )

    section = raw.get("screen", raw)
    if not isinstance(section, dict):
        raise ScreenConfigError(f"'screen' must be a mapping in {p}")

    types = {f.name: f.type for f in fields(ScreenConfig)}
    for key, value in section.items():
        if key in ("config_version", "screen"):
            continue
        if key not in types:
            close = difflib.get_close_matches(key, sorted(types), n=1, cutoff=0.6)
            hint = f"; did you mean {close[0]!r}?" if close else ""
            raise ScreenConfigError(
                f"unknown config key {key!r} in {p}{hint}. "
                f"Valid keys: {', '.join(sorted(types))}"
            )
        target = types[key]
        if isinstance(target, str):  # postponed annotations
            target = {"str": str, "int": int, "float": float, "bool": bool}.get(
                target, str
            )
        setattr(cfg, key, _coerce(key, value, target))

    cfg.validate()
    return cfg


__all__ = [
    "BINDABLE_BUTTONS",
    "DEFAULT_SCREEN_CONFIG_PATH",
    "HOLD_REQUIRED_BUTTONS",
    "MIN_ARM_HOLD_MS",
    "MIN_DEBOUNCE_MS",
    "MIN_TOUCH_TARGET_PX",
    "SCREEN_CONFIG_VERSION",
    "ScreenConfig",
    "ScreenConfigError",
    "load_screen_config",
]
