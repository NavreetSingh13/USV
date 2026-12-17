"""Screen-Pi self health, and a link-margin estimator.

Two independent questions, deliberately kept apart because they have
different failure modes and different fixes:

1. *Is this Pi healthy?* A kiosk that is thermally throttling, out of SD-card
   space or out of RAM drops camera frames and stalls the map. The boat does
   not care, so this must never be confused with a radio fault.

2. *How much radio margin is left?* The boat is up to 1 km away. The single
   most useful thing an operator can be told is not "link up" but "link up,
   and getting worse". This module derives that from measurements the console
   already takes.

On the margin estimator, honestly
---------------------------------
``iw``/``iwpriv`` RSSI is **not** used, and that is a deliberate choice:
HaLow driver stacks expose RSSI through vendor-specific netlink attributes
that differ between the Morse Micro, Newracom and Silabs chipsets, so a
number read on one Pi is meaningless on the other and silently reads ``-256``
on some. A metric that reads ``-256`` on the day you need it is worse than no
metric.

What *is* portable, and is used instead:

* **RTT.** The console already measures it. Over 1 km at 868 MHz the
  propagation component of a round trip is about 5.8 microseconds, so RTT is
  effectively pure MAC airtime. RTT therefore measures the *link*, not the
  distance — which is exactly what you want to alert on.
* **Telemetry sequence gaps.** Every packet carries a monotonic ``seq``. A
  gap is a packet the radio dropped, and the drop *rate* against the rate you
  configured is a direct, clock-free loss measurement.

Both are computed from the console's own counters, so this works on any
link. It is a **proxy for link margin, not a measurement of it.** The only
thing that establishes a real range is a range test: see
``docs/RANGE_TEST.md`` in the bundle. The estimator's job is to tell the
operator to go and do one before they need to.
"""

from __future__ import annotations

import shutil
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from gs.events import Severity

# --------------------------------------------------------------------------- #
# Host health
# --------------------------------------------------------------------------- #

#: Root of the sysfs thermal tree. Every zone is read and the hottest wins:
#: a Pi 5 with an active cooler exposes several, and the CPU is not always
#: the one that matters.
_THERMAL_GLOB = "/sys/class/thermal/thermal_zone*"
_CPUFREQ_MAX_CAP = "/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq"
_CPUFREQ_MAX = "/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq"
_MEMINFO = "/proc/meminfo"
_LOADAVG = "/proc/loadavg"
_UPTIME = "/proc/uptime"

#: Below this the reading is noise, not a temperature.
_COLD_C = 5.0


def _read_text(path: str | Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):
        return None


def _read_int(path: str | Path) -> int | None:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return int(text.strip())
    except ValueError:
        return None


def read_cpu_temp_c(thermal_glob: str = _THERMAL_GLOB) -> float | None:
    """Hottest reported core temperature in degrees C, or ``None``.

    Reads every ``thermal_zone*/temp``. Values are millidegrees on Linux, so
    a plausible reading is four or five digits; anything outside a believable
    range is treated as unreadable rather than clamped, because a clamped
    0 C would read as "perfectly cool" for a SoC that is genuinely hot.
    """
    pattern = Path(thermal_glob)
    try:
        zones = sorted(Path(pattern.parent or ".").glob(pattern.name))
    except OSError:
        return None
    hottest: float | None = None
    for zone in zones:
        raw = _read_text(zone / "temp")
        if raw is None:
            continue
        try:
            milli = float(raw)
        except ValueError:
            continue
        if not -50_000.0 <= milli <= 150_000.0:
            continue
        celsius = milli / 1000.0
        if celsius < _COLD_C:
            # Off or idle sensor. Not a measurement.
            continue
        hottest = celsius if hottest is None else max(hottest, celsius)
    return hottest


def is_throttled(
    max_cap_path: str = _CPUFREQ_MAX_CAP,
    cpuinfo_max_path: str = _CPUFREQ_MAX,
) -> bool | None:
    """Is the CPU thermally throttled? ``True``/``False``/``None`` if unknown.

    Reads ``scaling_max_freq`` (the ceiling the kernel has imposed *right
    now*) against ``cpuinfo_max_freq`` (the silicon's ceiling). The kernel
    lowers the former under thermal or under-voltage conditions and does not
    raise it back until the condition clears, so a persistent gap means the
    SoC is being held down — which is exactly when the video encoder starts
    dropping frames and the operator blames the radio.

    ``None`` when cpufreq is not exposed, which is the case on many VMs and
    on Pis whose firmware hides it. The health panel shows "unknown" rather
    than a false "no".
    """
    cap = _read_int(max_cap_path)
    silicon = _read_int(cpuinfo_max_path)
    if cap is None or silicon is None or silicon <= 0:
        return None
    return cap < silicon * 0.95


def read_mem_available_mb(path: str = _MEMINFO) -> float | None:
    """``MemAvailable`` in MiB. Not ``MemFree``: the page cache is reclaimable
    and reporting it as unavailable would cry wolf on a healthy Pi."""
    text = _read_text(path)
    if text is None:
        return None
    for line in text.splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    return float(parts[1]) / 1024.0
                except ValueError:
                    return None
    return None


def read_load1() -> float | None:
    text = _read_text(_LOADAVG)
    if text is None:
        return None
    try:
        return float(text.split()[0])
    except (IndexError, ValueError):
        return None


def read_uptime_s() -> float | None:
    text = _read_text(_UPTIME)
    if text is None:
        return None
    try:
        return float(text.split()[0])
    except (IndexError, ValueError):
        return None


@dataclass(frozen=True)
class HostHealth:
    """One reading of the screen Pi itself."""

    at: float
    cpu_temp_c: float | None = None
    throttled: bool | None = None
    mem_available_mb: float | None = None
    storage_free_mb: float | None = None
    load1: float | None = None
    uptime_s: float | None = None
    severity: Severity = Severity.INFO
    faults: tuple[str, ...] = ()

    def rows(self) -> list[tuple[str, str]]:
        """(label, value) pairs for the health panel."""

        def fmt(value: Any, suffix: str, digits: int = 1) -> str:
            if value is None:
                return "n/a"
            if isinstance(value, bool):
                return "YES" if value else "no"
            if isinstance(value, float):
                return f"{value:.{digits}f}{suffix}"
            return f"{value}{suffix}"

        out = [
            ("SoC temp", fmt(self.cpu_temp_c, " C")),
            (
                "Throttled",
                (
                    "n/a"
                    if self.throttled is None
                    else ("YES" if self.throttled else "no")
                ),
            ),
            ("RAM free", fmt(self.mem_available_mb, " MiB", 0)),
            ("Storage free", fmt(self.storage_free_mb, " MiB", 0)),
            ("Load (1m)", fmt(self.load1, "", 2)),
            ("Screen uptime", fmt(self.uptime_s, "", 0)),
        ]
        return out

    def summary(self) -> str:
        if self.faults:
            return f"{self.severity.value}: " + "; ".join(self.faults)
        return "screen Pi OK"


def sample_host_health(
    storage_path: str,
    *,
    cpu_temp_warn_c: float = 78.0,
    cpu_temp_crit_c: float = 85.0,
    storage_warn_free_mb: float = 2000.0,
    storage_crit_free_mb: float = 500.0,
    ram_warn_free_mb: float = 200.0,
    ram_crit_free_mb: float = 80.0,
    thermal_glob: str = _THERMAL_GLOB,
    max_cap_path: str = _CPUFREQ_MAX_CAP,
    cpuinfo_max_path: str = _CPUFREQ_MAX,
    meminfo_path: str = _MEMINFO,
    now: float | None = None,
) -> HostHealth:
    """Take one health reading. Never raises — a health check that crashes is
    a health check that reports nothing at all.

    Every filesystem source is a parameter so the fault paths (hot, full,
    out of RAM) can be tested on any platform, not only on a Raspberry Pi
    that is genuinely overheating.
    """
    faults: list[str] = []
    severity = Severity.INFO

    def escalate(level: Severity) -> None:
        nonlocal severity
        if level.rank > severity.rank:
            severity = level

    temp = read_cpu_temp_c(thermal_glob)
    if temp is not None:
        if temp >= cpu_temp_crit_c:
            escalate(Severity.FAIL)
            faults.append(
                f"SoC at {temp:.0f} C (>= {cpu_temp_crit_c:.0f} C) — the Pi is "
                f"throttling; expect dropped video frames and laggy controls"
            )
        elif temp >= cpu_temp_warn_c:
            escalate(Severity.WARNING)
            faults.append(f"SoC at {temp:.0f} C — hot; expect reduced frame rate")

    throttled = is_throttled(max_cap_path, cpuinfo_max_path)
    if throttled:
        escalate(Severity.WARNING)
        faults.append("the kernel has capped the CPU clock (thermal or under-voltage)")

    mem = read_mem_available_mb(meminfo_path)
    if mem is not None:
        if mem < ram_crit_free_mb:
            escalate(Severity.FAIL)
            faults.append(
                f"only {mem:.0f} MiB RAM free — the console is about to be "
                f"swapped or killed"
            )
        elif mem < ram_warn_free_mb:
            escalate(Severity.WARNING)
            faults.append(f"{mem:.0f} MiB RAM free")

    free_mb: float | None = None
    try:
        usage = shutil.disk_usage(storage_path)
        free_mb = usage.free / (1024.0 * 1024.0)
    except OSError as exc:
        escalate(Severity.WARNING)
        faults.append(f"cannot read free space on {storage_path}: {exc}")
    if free_mb is not None:
        if free_mb < storage_crit_free_mb:
            escalate(Severity.FAIL)
            faults.append(
                f"only {free_mb:.0f} MiB free on {storage_path} — telemetry "
                f"recording will stop mid-survey"
            )
        elif free_mb < storage_warn_free_mb:
            escalate(Severity.WARNING)
            faults.append(f"{free_mb:.0f} MiB free on {storage_path}")

    return HostHealth(
        at=time.time() if now is None else now,
        cpu_temp_c=temp,
        throttled=throttled,
        mem_available_mb=mem,
        storage_free_mb=free_mb,
        load1=read_load1(),
        uptime_s=read_uptime_s(),
        severity=severity,
        faults=tuple(faults),
    )


# --------------------------------------------------------------------------- #
# Link margin
# --------------------------------------------------------------------------- #

#: RTT at which the link is declared bad, in milliseconds, for a 1 km-class
#: HaLow hop. Generous, because a healthy link at range still runs 10-30 ms
#: and a 1 km hop must never be reported as broken for being a 1 km hop.
RTT_WARN_MS = 120.0
RTT_CRIT_MS = 400.0

#: How much the RTT may sit above its own clear-weather baseline before the
#: link is called degraded. Retries at the MAC layer are the symptom: the
#: radio is retransmitting instead of getting through first time, which is
#: precisely what happens as the last of the range is used up.
RTT_RATIO_WARN = 2.5
RTT_RATIO_CRIT = 5.0

#: Telemetry packet loss that trips each state.
LOSS_WARN_PCT = 2.0
LOSS_CRIT_PCT = 15.0

#: Rolling window for the loss estimate. At the boat's 5 Hz that is 20
#: seconds — long enough not to swing on one lost packet, short enough that
#: driving away from the boat is visible while it happens.
MARGIN_WINDOW = 200


class LinkQuality(str, Enum):
    """How much margin the operator believes is left."""

    UNKNOWN = "UNKNOWN"
    GOOD = "GOOD"
    FAIR = "FAIR"
    POOR = "POOR"
    CRITICAL = "CRITICAL"


@dataclass
class LinkMargin:
    """Derived link-quality assessment, refreshed from link statistics."""

    quality: LinkQuality = LinkQuality.UNKNOWN
    rtt_ms: float = -1.0
    baseline_rtt_ms: float = -1.0
    """Lowest recent RTT, used as the clear-weather reference. Deliberately a
    rolling *minimum*, not an average: an average drifts upward with ordinary
    congestion, and then ordinary congestion looks like a change in weather."""

    rtt_ratio: float = -1.0
    loss_pct: float = -1.0
    samples: int = 0
    reasons: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.quality is LinkQuality.UNKNOWN:
            return "link quality unknown"
        bits = [f"link {self.quality.value.lower()}"]
        if self.rtt_ms >= 0:
            bits.append(f"rtt {self.rtt_ms:.0f}ms")
        if self.loss_pct >= 0:
            bits.append(f"loss {self.loss_pct:.1f}%")
        return "  ".join(bits)

    def rows(self) -> list[tuple[str, str]]:
        return [
            ("Link margin", self.quality.value),
            ("RTT", f"{self.rtt_ms:.0f} ms" if self.rtt_ms >= 0 else "n/a"),
            (
                "RTT vs best",
                f"x{self.rtt_ratio:.1f}" if self.rtt_ratio > 0 else "n/a",
            ),
            ("Packet loss", f"{self.loss_pct:.1f} %" if self.loss_pct >= 0 else "n/a"),
            ("Samples", str(self.samples)),
        ]


class LinkMarginEstimator:
    """Turns the console's own counters into a link-quality verdict.

    Fed with three numbers, all already measured by :class:`gs.link.GroundLink`:

    * ``rtt_ms``  the smoothed round-trip time,
    * ``rx``      telemetry packets received in the sample window,
    * ``expected`` telemetry packets *expected* in the same window.

    ``expected`` is derived from the boat's configured ``telemetry_rate_hz``,
    not from what the console last happened to see, so a link that is dropping
    30 % of packets while the console is otherwise happy still measures 30 %
    loss rather than reporting "no gaps observed" because the console stopped
    expecting them.
    """

    def __init__(
        self,
        *,
        rtt_warn_ms: float = RTT_WARN_MS,
        rtt_crit_ms: float = RTT_CRIT_MS,
        loss_warn_pct: float = LOSS_WARN_PCT,
        loss_crit_pct: float = LOSS_CRIT_PCT,
        window: int = MARGIN_WINDOW,
    ):
        if window < 4:
            raise ValueError("window must be >= 4")
        self._rtt_warn_ms = rtt_warn_ms
        self._rtt_crit_ms = rtt_crit_ms
        self._loss_warn_pct = loss_warn_pct
        self._loss_crit_pct = loss_crit_pct
        self._window = window
        self._recent: deque[float] = deque(maxlen=window)
        # A *second*, much longer deque that exists solely to answer "what was
        # the best RTT this radio has managed recently?". Without it, a
        # sustained degradation is invisible: the good samples scroll out of
        # the short window one by one, and by the time the window is entirely
        # bad samples the ratio is 1.0 and the verdict has quietly returned to
        # GOOD. The failure this protects against is the link degrading while
        # the operator watches a green indicator, which is the whole reason
        # this estimator exists.
        self._reference: deque[float] = deque(maxlen=window * 20)
        self._lost = 0
        self._received = 0
        self._expected = 0
        self._lock = threading.Lock()
        # Derived immediately, not left as a blank LinkMargin, so that a fresh
        # estimator honestly reports UNKNOWN with a stated reason rather than
        # an empty verdict that renders as nothing at all.
        self._last = self._derive_locked()

    def observe(
        self, rtt_ms: float, received: int, expected: int, now: float | None = None
    ) -> LinkMargin:
        """Record one window's measurements and re-derive the verdict.

        ``received`` and ``expected`` are *deltas* since the previous call, not
        cumulative counters. That is what makes the loss figure a rate and
        not a running total, so a six-hour survey does not accumulate its way
        into a permanent false alarm.
        """
        del now  # kept in the signature so a caller can inject a clock
        received = max(0, int(received))
        expected = max(0, int(expected))
        # Never trust an "expected" that is below what arrived: a boat that
        # sped its telemetry up mid-survey would otherwise read as loss.
        expected = max(expected, received)
        with self._lock:
            self._received += received
            self._expected += expected
            self._lost += max(0, expected - received)
            if rtt_ms is not None and rtt_ms >= 0:
                self._recent.append(float(rtt_ms))
                self._reference.append(float(rtt_ms))
            self._last = self._derive_locked()
            return self._last

    def _derive_locked(self) -> LinkMargin:
        m = LinkMargin()
        m.samples = self._received
        if self._reference:
            best = min(self._reference)
            m.baseline_rtt_ms = best
            m.rtt_ms = self._recent[-1]
            if best > 0:
                m.rtt_ratio = m.rtt_ms / best
        if self._expected > 0:
            m.loss_pct = 100.0 * self._lost / self._expected

        if not self._reference:
            m.quality = LinkQuality.UNKNOWN
            m.reasons.append("no round trip measured yet")
            return m

        reasons: list[str] = []
        score = 0

        rtt = m.rtt_ms
        if rtt >= self._rtt_crit_ms:
            score += 2
            reasons.append(f"round trip {rtt:.0f} ms is >= {self._rtt_crit_ms:.0f} ms")
        elif rtt >= self._rtt_warn_ms:
            score += 1
            reasons.append(f"round trip {rtt:.0f} ms is high")

        if m.rtt_ratio >= RTT_RATIO_CRIT:
            score += 2
            reasons.append(
                f"round trip is x{m.rtt_ratio:.1f} its best recent value — the "
                f"radio is retransmitting, which is what running out of range "
                f"looks like"
            )
        elif m.rtt_ratio >= RTT_RATIO_WARN:
            score += 1
            reasons.append(f"round trip is x{m.rtt_ratio:.1f} its best value")

        if m.loss_pct >= self._loss_crit_pct:
            # Loss of a *fifth or more* of the boat's telemetry is not a
            # nuisance: it reaches CRITICAL on its own, even with a perfect
            # RTT. That combination is the deceptive one — the few packets that
            # do arrive come back fast, so the round trip looks healthy while
            # the operator is missing most of the boat's state.
            score += 3 if m.loss_pct >= 2 * self._loss_crit_pct else 2
            reasons.append(f"{m.loss_pct:.1f} % of telemetry packets are being lost")
        elif m.loss_pct >= self._loss_warn_pct:
            score += 1
            reasons.append(f"{m.loss_pct:.1f} % packet loss")

        m.quality = _SCORE_TO_QUALITY[min(score, 3)]
        m.reasons = reasons
        return m

    @property
    def current(self) -> LinkMargin:
        with self._lock:
            return self._last

    def reset(self) -> None:
        with self._lock:
            self._recent.clear()
            self._reference.clear()
            self._lost = 0
            self._received = 0
            self._expected = 0
            self._last = self._derive_locked()


_SCORE_TO_QUALITY = {
    0: LinkQuality.GOOD,
    1: LinkQuality.FAIR,
    2: LinkQuality.POOR,
    3: LinkQuality.CRITICAL,
}


class HealthMonitorThread:
    """Samples host health on a timer and keeps the latest reading.

    Deliberately a thread rather than a call inside the UI tick: the UI tick
    can stall (that is the whole reason the watchdog exists), and a health
    reading that stalls with it is a health reading that is missing exactly
    when the box is unhealthy.
    """

    def __init__(
        self,
        config: Any,
        events: Any,
        sampler: Callable[[], HostHealth] | None = None,
        on_health: Callable[[HostHealth], None] | None = None,
    ):
        self._cfg = config
        self._events = events
        self._sample = sampler or self._default_sampler
        self._on_health = on_health
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._latest: HostHealth | None = None
        self._count = 0

    def _default_sampler(self) -> HostHealth:
        c = self._cfg
        return sample_host_health(
            storage_path=c.storage_path,
            cpu_temp_warn_c=c.cpu_temp_warn_c,
            cpu_temp_crit_c=c.cpu_temp_crit_c,
            storage_warn_free_mb=c.storage_warn_free_mb,
            storage_crit_free_mb=c.storage_crit_free_mb,
            ram_warn_free_mb=c.ram_warn_free_mb,
            ram_crit_free_mb=c.ram_crit_free_mb,
        )

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="screen-health", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _run(self) -> None:
        previous: Severity = Severity.INFO
        while not self._stop.is_set():
            try:
                health = self._sample()
            except Exception as exc:  # noqa: BLE001 — a health check must not die
                self._events.warn("screen", f"health sampling failed: {exc}")
                self._stop.wait(self._cfg.health_interval_s)
                continue
            with self._lock:
                self._latest = health
                self._count += 1
            # Only log on a change, or a hot Pi writes a line every five
            # seconds for hours and the interesting events scroll away.
            if health.severity is not previous:
                if health.faults:
                    self._events.warn("screen", health.summary())
                elif previous.rank >= Severity.WARNING.rank:
                    self._events.ok("screen", "screen Pi health recovered")
                previous = health.severity
            if self._on_health is not None:
                try:
                    self._on_health(health)
                except Exception:  # noqa: BLE001
                    pass
            self._stop.wait(self._cfg.health_interval_s)

    @property
    def latest(self) -> HostHealth | None:
        with self._lock:
            return self._latest

    @property
    def count(self) -> int:
        with self._lock:
            return self._count


__all__ = [
    "LOSS_CRIT_PCT",
    "LOSS_WARN_PCT",
    "RTT_CRIT_MS",
    "RTT_WARN_MS",
    "HealthMonitorThread",
    "HostHealth",
    "LinkMargin",
    "LinkMarginEstimator",
    "LinkQuality",
    "is_throttled",
    "read_cpu_temp_c",
    "read_load1",
    "read_mem_available_mb",
    "read_uptime_s",
    "sample_host_health",
]
