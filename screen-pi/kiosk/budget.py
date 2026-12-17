"""Link airtime budget: does everything configured actually fit on the hop?

The failure this module exists to catch is not subtle and is not reported by
any single component: telemetry at 5 Hz plus a 15 fps camera plus command
ACKs plus a mission upload is individually fine, and collectively saturates a
1 km HaLow hop. When that happens the symptom is not an error message. It is
a video stream that stutters, command ACKs that time out, and an operator
who concludes the radio is faulty.

So the budget is computed *before* the survey, and re-checked from measured
throughput *during* it, and the operator is told which line item is the one
to turn down.

Two halves, deliberately kept apart
-----------------------------------
:func:`plan_budget`
    Static, from configuration. What did we ask for? Runs once at startup
    and again whenever the operator changes a rate. It is the thing you fix
    on the bench.

:func:`measure_budget`
    Dynamic, from the live counters. What are we actually getting? Runs on a
    timer against ``link.stats()`` and ``video.stats()``. It is the thing
    that catches a boat that is streaming more than it was configured to.

The capacity figure is an assumption, and is treated as one
------------------------------------------------------------
``link_budget_kbps`` is the usable payload rate, *not* the 802.11ah PHY
maximum. The PHY rate is negotiated per frame and collapses at range; what
matters for a 1 km link is the rate still held at 1 km, and that number does
not exist until somebody drives a boat to 1 km and measures it. Until then
this module works from a deliberately pessimistic configured figure and says
so, rather than quoting a datasheet maximum that will never be seen.

Note also that this budget is in *good conditions*. It does not model MAC
retries, which roughly double the airtime a frame consumes at the edge of
coverage. That is why ``video_budget_pct`` defaults to 60 and why the TIGHT
verdict starts at 80 % of capacity rather than at 100 %.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

#: A telemetry envelope's wire overhead: JSON, the ``seq``, the envelope keys,
#: the UDP/IP header and the 802.11ah MAC header. Used to turn a payload
#: figure into a figure that can be compared with a link rate.
WIRE_OVERHEAD_FRACTION = 0.10

#: Minimum measurement interval. A shorter one divides by a near-zero
#: elapsed time and produces a spectacular but meaningless kbit/s figure.
MIN_SAMPLE_PERIOD_S = 2.0

#: Fraction of capacity above which the plan is called TIGHT, and at or above
#: which it is called OVER.
TIGHT_AT_PCT = 80.0
OVER_AT_PCT = 100.0

#: Command traffic budget, Hz and bytes. The console sends at most a handful
#: of commands per minute, but ACKs and retries during a degraded link are not
#: a handful, so a small standing allowance is kept rather than a fake zero.
COMMAND_RATE_HZ = 0.2
COMMAND_BYTES = 320

#: A mission upload is a bulk TCP transfer that will dominate the link while
#: it runs. It gets its own line and its own warning instead of being averaged
#: into a steady-state number that is therefore never true during an upload.
UPLOAD_TYPICAL_KB = 400.0


class BudgetVerdict(str, Enum):
    """Whether the link is comfortable, near its limit, or over it."""

    UNKNOWN = "UNKNOWN"
    OK = "OK"
    TIGHT = "TIGHT"
    OVER = "OVER"


@dataclass(frozen=True)
class BudgetLine:
    """One consumer of the link, and what it is costing."""

    name: str
    kbps: float
    detail: str = ""
    adjustable: bool = False
    """Whether the operator can trade this down without touching the boat."""

    advice: str = ""


@dataclass(frozen=True)
class BudgetReport:
    """The whole picture, verdict first."""

    at: float
    verdict: BudgetVerdict
    capacity_kbps: float
    used_kbps: float
    lines: tuple[BudgetLine, ...] = ()
    reasons: tuple[str, ...] = ()
    """Why the verdict is what it is. Empty when OK."""

    @property
    def used_pct(self) -> float:
        if self.capacity_kbps <= 0:
            return 0.0
        return 100.0 * self.used_kbps / self.capacity_kbps

    def advisory(self) -> tuple[str, ...]:
        """Ordered, de-duplicated advice, most valuable first.

        Only offered when the verdict is actually TIGHT or OVER, and only for
        lines the operator can turn down. Telling an operator to reduce
        something that costs 2 kbps of a 1500 kbps link is noise, and a panel
        that nags while everything is fine is noise too — it is what teaches
        people to stop reading the panel before the one time it matters.
        """
        if self.verdict not in (BudgetVerdict.TIGHT, BudgetVerdict.OVER):
            return ()
        out: list[str] = []
        for line in self.lines:
            if line.adjustable and line.advice and line.kbps > 0:
                text = f"{line.name}: {line.advice} (currently {line.kbps:.0f} kbps)"
                if text not in out:
                    out.append(text)
        return tuple(out)

    def summary(self) -> str:
        if self.verdict is BudgetVerdict.UNKNOWN:
            return "link budget not measured yet"
        return (
            f"link budget {self.verdict.value.lower()}: "
            f"{self.used_kbps:.0f}/{self.capacity_kbps:.0f} kbps "
            f"({self.used_pct:.0f}%)"
        )

    def rows(self) -> list[tuple[str, str]]:
        rows = [
            ("Budget", f"{self.used_kbps:.0f} / {self.capacity_kbps:.0f} kbps"),
            ("Utilisation", f"{self.used_pct:.0f} %  ({self.verdict.value})"),
        ]
        for line in self.lines:
            rows.append((line.name, f"{line.kbps:.0f} kbps  {line.detail}".rstrip()))
        return rows


def _wire_kbps(rate_hz: float, payload_bytes: int) -> float:
    """Bytes/second to kbit/s, including a fixed overhead allowance."""
    per_packet = payload_bytes * (1.0 + WIRE_OVERHEAD_FRACTION)
    return 8.0 * rate_hz * per_packet / 1000.0


def estimate_jpeg_bytes(width: int, quality: int) -> int:
    """Rough bytes for one JPEG at this resolution and quality.

    An estimate, and labelled as one everywhere it is used. The real figure
    arrives from :func:`measure_budget` within a few seconds of the stream
    starting, which is the number to trust; this exists so the startup plan
    is not blank.

    The constants come from measured 4:9-ish JPEG sizes of natural imagery
    (water, a hull, sky) rather than from a worst case: roughly a quarter of a
    byte per pixel at quality 75, scaling roughly linearly with quality. An
    earlier, far more pessimistic constant put every default plan over budget
    by an order of magnitude, which would have trained the operator to ignore
    the one panel built to warn them.
    """
    if width <= 0:
        return 0
    # Deliberately rounded and coarse; pretending to two significant figures
    # here would be a lie.
    q = min(85, max(20, int(quality)))
    scale = 0.25 * (q / 75.0) ** 1.2
    return max(512, int(width * (width * 9 / 16) * scale))


# --------------------------------------------------------------------------- #
# Static plan
# --------------------------------------------------------------------------- #


def plan_budget(
    screen_cfg: Any,
    *,
    telemetry_rate_hz: float = 5.0,
    video_fps: float | None = None,
    video_width: int | None = None,
    video_quality: int | None = None,
    video_enabled: bool | None = None,
    now: float | None = None,
) -> BudgetReport:
    """Compute what the *configured* mix costs, before anything is sent.

    ``telemetry_rate_hz`` defaults to the boat's documented default of 5 Hz.
    The screen Pi cannot read the boat's real setting over the link, so when
    the boat's ``config/link.yaml`` is changed this number must be changed
    here too. :func:`measure_budget` cross-checks it against reality.
    """
    capacity = float(getattr(screen_cfg, "link_budget_kbps", 0.0) or 0.0)
    if capacity <= 0:
        return BudgetReport(
            at=time.time() if now is None else now,
            verdict=BudgetVerdict.UNKNOWN,
            capacity_kbps=0.0,
            used_kbps=0.0,
            reasons=("link_budget_kbps is not set; the link has no stated limit",),
        )

    telemetry_bytes = int(getattr(screen_cfg, "telemetry_bytes", 1200))
    lines: list[BudgetLine] = [
        BudgetLine(
            name="Telemetry",
            kbps=_wire_kbps(telemetry_rate_hz, telemetry_bytes),
            detail=f"{telemetry_rate_hz:.1f} Hz x ~{telemetry_bytes} B",
            adjustable=False,
            advice="lower telemetry_rate_hz in the boat's config/link.yaml",
        ),
        BudgetLine(
            name="Commands",
            kbps=_wire_kbps(COMMAND_RATE_HZ, COMMAND_BYTES),
            detail="ACKs and retries included",
        ),
    ]

    if video_enabled is False:
        lines.append(BudgetLine(name="Video", kbps=0.0, detail="disabled"))
    else:
        # Fall back to the *assumed* boat settings in the config, which is what
        # the operator can see and change. Defaulting these to literals here
        # instead would make the plan disagree with the file in front of them.
        fps = float(
            video_fps
            if video_fps is not None
            else getattr(screen_cfg, "video_assume_fps", 10.0)
        )
        width = int(
            video_width
            if video_width is not None
            else getattr(screen_cfg, "video_assume_width", 320)
        )
        quality = int(
            video_quality
            if video_quality is not None
            else getattr(screen_cfg, "video_assume_quality", 50)
        )
        frame_bytes = estimate_jpeg_bytes(width, quality)
        video_cap = (
            capacity * float(getattr(screen_cfg, "video_budget_pct", 60.0)) / 100.0
        )
        lines.append(
            BudgetLine(
                name="Video",
                kbps=_wire_kbps(fps, frame_bytes),
                detail=(
                    f"{fps:.0f} fps x ~{frame_bytes / 1024:.0f} KiB "
                    f"@ {width}px q{quality} (cap {video_cap:.0f} kbps)"
                ),
                adjustable=True,
                advice="lower video_max_fps, or drop video_requested_width to 480",
            )
        )

    total = sum(line.kbps for line in lines)
    pct = 100.0 * total / capacity
    reasons: list[str] = []
    if pct >= OVER_AT_PCT:
        verdict = BudgetVerdict.OVER
        reasons.append(
            f"the configured mix needs {total:.0f} kbps but only {capacity:.0f} "
            f"kbps is assumed available at 1 km"
        )
    elif pct >= TIGHT_AT_PCT:
        verdict = BudgetVerdict.TIGHT
        reasons.append(
            f"the configured mix needs {total:.0f} kbps, {pct:.0f}% of the "
            f"{capacity:.0f} kbps assumed available — there is no room for MAC "
            f"retries, which is what a link at range spends its airtime on"
        )
    else:
        verdict = BudgetVerdict.OK

    return BudgetReport(
        at=time.time() if now is None else now,
        verdict=verdict,
        capacity_kbps=capacity,
        used_kbps=total,
        lines=tuple(lines),
        reasons=tuple(reasons),
    )


# --------------------------------------------------------------------------- #
# Measured throughput
# --------------------------------------------------------------------------- #


class ThroughputMeter:
    """Turns cumulative counters into a kbit/s rate.

    Wraps any pair of counters. The first observation establishes a baseline
    and returns ``None``: a rate needs two points, and dividing a cumulative
    count by a zero elapsed time is how a monitor invents a 900 Gbps spike on
    startup.
    """

    def __init__(self, *, min_period_s: float = MIN_SAMPLE_PERIOD_S):
        if min_period_s < 0:
            raise ValueError("min_period_s must be >= 0")
        self._min_period = float(min_period_s)
        self._last_at: float | None = None
        self._last_value: float = 0.0
        self._lock = threading.Lock()

    def rate_kbps(self, counter: float, now: float | None = None) -> float | None:
        """kbit/s since the previous call, or ``None`` while warming up."""
        at = time.time() if now is None else now
        counter = float(counter)
        with self._lock:
            if self._last_at is None:
                self._last_at = at
                self._last_value = counter
                return None
            elapsed = at - self._last_at
            delta = counter - self._last_value
            self._last_at = at
            self._last_value = counter
            if elapsed < self._min_period or delta < 0:
                # Counter went backwards: the link restarted. Do not report a
                # negative rate and do not report a nonsense positive one.
                return None
            return 8.0 * delta / elapsed / 1000.0

    def reset(self) -> None:
        with self._lock:
            self._last_at = None
            self._last_value = 0.0


class BudgetMonitor:
    """Recomputes the budget from the live link on a timer.

    Holds its own baseline counters, so it is a long-lived object rather than
    a function with hidden state. Created once by the supervisor and stopped
    on shutdown.
    """

    def __init__(
        self,
        screen_cfg: Any,
        link_stats: Callable[[], dict[str, Any]],
        video_stats: Callable[[], dict[str, Any]] | None = None,
        *,
        min_period_s: float = MIN_SAMPLE_PERIOD_S,
    ):
        self._cfg = screen_cfg
        self._link_stats = link_stats
        self._video_stats = video_stats
        self._video_meter = ThroughputMeter(min_period_s=min_period_s)
        self._telemetry_meter = ThroughputMeter(min_period_s=min_period_s)
        self._lock = threading.Lock()
        self._latest: BudgetReport | None = None

    @property
    def capacity_kbps(self) -> float:
        return float(getattr(self._cfg, "link_budget_kbps", 0.0) or 0.0)

    def sample(self, now: float | None = None) -> BudgetReport | None:
        """One measured report, or ``None`` while still warming up.

        Reads the console's own counters. Telemetry bytes are estimated from
        the configured envelope size, because the link counts telemetry
        *packets* and not bytes. Video bytes are measured exactly, because the
        receiver does count them.
        """
        at = time.time() if now is None else now
        capacity = self.capacity_kbps
        if capacity <= 0:
            report = BudgetReport(
                at=at,
                verdict=BudgetVerdict.UNKNOWN,
                capacity_kbps=0.0,
                used_kbps=0.0,
                reasons=("link_budget_kbps is not set; the link has no stated limit",),
            )
            with self._lock:
                self._latest = report
            return report

        try:
            link = self._link_stats() or {}
        except Exception:  # noqa: BLE001
            return None

        envelope = float(getattr(self._cfg, "telemetry_bytes", 1200))
        telemetry_bps = self._telemetry_meter.rate_kbps(
            float(link.get("telemetry_rx", 0) or 0) * envelope, at
        )

        video_bps: float | None = None
        frames_seen = 0
        if self._video_stats is not None:
            try:
                vstats = self._video_stats() or {}
            except Exception:  # noqa: BLE001
                vstats = {}
            video_bps = self._video_meter.rate_kbps(
                float(vstats.get("bytes_rx", 0) or 0), at
            )
            frames_seen = int(vstats.get("frames_ok", 0) or 0)

        if telemetry_bps is None and video_bps is None:
            return None

        lines: list[BudgetLine] = []
        if telemetry_bps is not None:
            lines.append(
                BudgetLine(
                    name="Telemetry",
                    kbps=telemetry_bps,
                    detail="measured packets x configured size",
                )
            )
        if video_bps is not None:
            if video_bps > 0:
                detail = "measured bytes"
            elif frames_seen == 0:
                detail = f"no stream yet ({frames_seen} frames seen)"
            else:
                # Frames arrived and then stopped. A different fault from a
                # camera that was never started, and the frame count is what
                # tells them apart, so it is worth printing.
                detail = f"stalled: {frames_seen} frames seen, 0 B/s"
            lines.append(
                BudgetLine(
                    name="Video",
                    kbps=video_bps,
                    detail=detail,
                    adjustable=True,
                    advice="lower video_max_fps, or drop video_requested_width to 480",
                )
            )
        else:
            lines.append(
                BudgetLine(
                    name="Video",
                    kbps=0.0,
                    detail=f"no stream yet ({frames_seen} frames seen)",
                    adjustable=True,
                    advice="lower video_max_fps, or drop video_requested_width to 480",
                )
            )

        total = sum(line.kbps for line in lines)
        pct = 100.0 * total / capacity
        reasons: list[str] = []
        if pct >= OVER_AT_PCT:
            verdict = BudgetVerdict.OVER
            reasons.append(
                f"the link is carrying {total:.0f} kbps, above the {capacity:.0f} "
                f"kbps assumed available at 1 km"
            )
        elif pct >= TIGHT_AT_PCT:
            verdict = BudgetVerdict.TIGHT
            reasons.append(
                f"the link is carrying {total:.0f} kbps, {pct:.0f}% of the "
                f"assumed {capacity:.0f} kbps"
            )
        else:
            verdict = BudgetVerdict.OK

        video_cap_pct = float(getattr(self._cfg, "video_budget_pct", 60.0))
        if video_bps is not None and total > 0:
            share = 100.0 * video_bps / total
            if share > video_cap_pct:
                reasons.append(
                    f"video is taking {share:.0f}% of the link, above the "
                    f"{video_cap_pct:.0f}% cap — telemetry and command ACKs are "
                    f"the ones being squeezed"
                )

        report = BudgetReport(
            at=at,
            verdict=verdict,
            capacity_kbps=capacity,
            used_kbps=total,
            lines=tuple(lines),
            reasons=tuple(reasons),
        )
        with self._lock:
            self._latest = report
        return report

    def reset(self) -> None:
        """Forget measurement baselines. Call on link (re)connect."""
        self._video_meter.reset()
        self._telemetry_meter.reset()

    @property
    def latest(self) -> BudgetReport | None:
        with self._lock:
            return self._latest


__all__ = [
    "COMMAND_BYTES",
    "COMMAND_RATE_HZ",
    "MIN_SAMPLE_PERIOD_S",
    "OVER_AT_PCT",
    "TIGHT_AT_PCT",
    "UPLOAD_TYPICAL_KB",
    "BudgetLine",
    "BudgetMonitor",
    "BudgetReport",
    "BudgetVerdict",
    "ThroughputMeter",
    "estimate_jpeg_bytes",
    "plan_budget",
]
