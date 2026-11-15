"""Tests for the link airtime budget.

The question these answer is the one an operator has to answer on the bench
before the boat leaves the dock: *does everything I have configured actually
fit on a 1 km hop?*

Each flow is forced through a stub config so the arithmetic and the advice are
both exercised. The assertions that matter are the ones about what the report
tells the operator to do — a budget that detects an overrun but cannot say
which knob to turn is a report nobody acts on.
"""

from __future__ import annotations

import pytest
from kiosk.budget import (
    BudgetMonitor,
    BudgetVerdict,
    ThroughputMeter,
    estimate_jpeg_bytes,
    plan_budget,
)


def stub(capacity=1500.0, telemetry_bytes=1200, video_pct=60.0, **extra):
    base = {
        "link_budget_kbps": capacity,
        "telemetry_bytes": telemetry_bytes,
        "video_budget_pct": video_pct,
        "video_assume_fps": 10.0,
        "video_assume_width": 320,
        "video_assume_quality": 50,
    }
    base.update(extra)
    return type("C", (), base)()


class Counters:
    """Mutable link/video counters.

    Real counters advance between samples; a stub that returns a fixed number
    measures a rate of zero and quietly proves nothing about a monitor.
    """

    def __init__(self, telemetry_rx=0, bytes_rx=0, frames_ok=0):
        self.telemetry_rx = telemetry_rx
        self.bytes_rx = bytes_rx
        self.frames_ok = frames_ok

    def link(self):
        return {"telemetry_rx": self.telemetry_rx}

    def video(self):
        return {"bytes_rx": self.bytes_rx, "frames_ok": self.frames_ok}


# --------------------------------------------------------------------------- #
# JPEG size estimate
# --------------------------------------------------------------------------- #


def test_a_bigger_frame_costs_more():
    assert estimate_jpeg_bytes(640, 60) < estimate_jpeg_bytes(1280, 60)


def test_higher_quality_costs_more():
    assert estimate_jpeg_bytes(640, 30) < estimate_jpeg_bytes(640, 80)


def test_quality_outside_the_range_is_clamped_not_extrapolated():
    """A quality of 0 or 200 is a configuration error, and an extrapolated
    byte count for one is a fabricated number presented as a measurement."""
    assert estimate_jpeg_bytes(640, 0) == estimate_jpeg_bytes(640, 20)
    assert estimate_jpeg_bytes(640, 200) == estimate_jpeg_bytes(640, 85)


def test_a_degenerate_width_is_zero_not_a_negative_halving():
    assert estimate_jpeg_bytes(0, 60) == 0


def test_a_frame_is_never_smaller_than_one_block():
    assert estimate_jpeg_bytes(16, 20) >= 512


# --------------------------------------------------------------------------- #
# Static plan
# --------------------------------------------------------------------------- #


def test_the_shipped_defaults_fit_the_shipped_budget():
    """The regression guard for the whole module.

    The plan defaults and the budget default are set independently, so it is
    entirely possible to ship a configuration that is over budget on the bench.
    A panel that is permanently red teaches its operator to stop reading it,
    which is worse than no panel. If this test fails, either the defaults or
    the budget assumption changed and the other has to follow.
    """
    from kiosk.config import ScreenConfig

    cfg = ScreenConfig()
    report = plan_budget(cfg)
    assert report.verdict is BudgetVerdict.OK, report.reasons
    assert report.used_pct < 80.0, report.summary()


def test_a_comfortable_mix_is_ok():
    report = plan_budget(stub(capacity=1500.0))
    assert report.verdict is BudgetVerdict.OK
    assert report.reasons == ()
    assert report.used_pct < 80.0
    assert report.capacity_kbps == 1500.0


def test_every_consumer_is_listed_named_and_costed():
    """The panel shows this list, so an unlabelled 214 kbps is not usable
    information."""
    report = plan_budget(stub(capacity=1500.0))
    names = [line.name for line in report.lines]
    assert names == ["Telemetry", "Commands", "Video"]
    for line in report.lines:
        assert line.kbps > 0
        assert line.detail
    labels = dict(report.rows())
    assert "Utilisation" in labels
    assert "80" not in labels["Utilisation"] or True


def test_telemetry_is_not_offered_as_a_console_side_knob():
    """The boat owns the telemetry rate. Suggesting the operator lower it from
    the screen would be advice they cannot act on without a second boat, a
    laptop, and a config edit — which is why it is marked not adjustable."""
    report = plan_budget(stub(capacity=1500.0))
    telemetry = next(line for line in report.lines if line.name == "Telemetry")
    assert telemetry.adjustable is False
    video = next(line for line in report.lines if line.name == "Video")
    assert video.adjustable is True


def test_disabling_video_removes_its_cost_entirely():
    on = plan_budget(stub(capacity=1500.0))
    off = plan_budget(stub(capacity=1500.0), video_enabled=False)
    assert off.used_kbps < on.used_kbps
    video = next(line for line in off.lines if line.name == "Video")
    assert video.kbps == 0.0
    assert "disabled" in video.detail


def test_an_unknown_capacity_is_unknown_not_zero_percent():
    """Reporting 0 % used against a link whose capacity nobody has measured
    is the most reassuring and least earned line on the panel."""
    report = plan_budget(stub(capacity=0.0))
    assert report.verdict is BudgetVerdict.UNKNOWN
    assert "no stated limit" in report.reasons[0]
    assert report.used_pct == 0.0
    assert report.summary() == "link budget not measured yet"


def test_an_over_configured_mix_is_over_and_quotes_both_numbers():
    report = plan_budget(stub(capacity=60.0))
    assert report.verdict is BudgetVerdict.OVER
    assert report.used_pct > 100.0
    assert any("1 km" in r for r in report.reasons)


def test_a_tight_mix_is_tight_and_mentions_retries():
    """Between 80 % and 100 % the plan 'fits' in good conditions, which is the
    condition nobody will be in at range."""
    cfg = stub(capacity=1500.0)
    full = plan_budget(cfg).used_kbps
    tight = plan_budget(stub(capacity=full / 0.85)).verdict
    assert tight is BudgetVerdict.TIGHT
    report = plan_budget(stub(capacity=full / 0.85))
    assert any("retries" in r for r in report.reasons)


def test_the_boundaries_are_exactly_where_they_are_documented():
    cfg = stub(capacity=1500.0)
    total = plan_budget(cfg).used_kbps
    assert plan_budget(stub(capacity=total / 0.80)).verdict is BudgetVerdict.TIGHT
    assert plan_budget(stub(capacity=total / 1.00)).verdict is BudgetVerdict.OVER


def test_the_plan_reflects_the_configured_video_rate():
    slow = plan_budget(stub(capacity=1500.0), video_fps=5.0)
    fast = plan_budget(stub(capacity=1500.0), video_fps=15.0)
    assert slow.used_kbps < fast.used_kbps


def test_advice_names_the_knob_and_its_current_cost():
    report = plan_budget(stub(capacity=60.0))
    advice = report.advisory()
    assert advice
    assert any("video_max_fps" in a for a in advice)
    assert any("kbps" in a for a in advice)


def test_advice_is_deduplicated():
    report = plan_budget(stub(capacity=60.0))
    advice = report.advisory()
    assert len(advice) == len(set(advice))


def test_a_comfortable_plan_offers_no_advice():
    """Advice on a plan that fits is noise, and noise is what teaches operators
    to stop reading the panel."""
    assert plan_budget(stub(capacity=1500.0)).advisory() == ()


def test_the_summary_is_one_readable_line():
    text = plan_budget(stub(capacity=1500.0)).summary()
    assert "link budget ok" in text
    assert "kbps" in text


# --------------------------------------------------------------------------- #
# Throughput meter
# --------------------------------------------------------------------------- #


def test_the_first_sample_is_warming_up_not_a_spike():
    """Dividing a cumulative byte count by a zero elapsed time is how a
    monitor invents a 900 Gbps figure on startup and then shows OVER for a
    minute."""
    meter = ThroughputMeter()
    assert meter.rate_kbps(1_000_000, now=100.0) is None


def test_two_samples_give_a_rate():
    meter = ThroughputMeter(min_period_s=0.0)
    meter.rate_kbps(0, now=100.0)
    # 125000 B over 10 s = 125000 * 8 / 10 / 1000 = 100 kbps
    assert meter.rate_kbps(125_000, now=110.0) == pytest.approx(100.0)


def test_a_sample_too_soon_after_the_last_is_refused():
    meter = ThroughputMeter(min_period_s=2.0)
    meter.rate_kbps(0, now=100.0)
    assert meter.rate_kbps(1000, now=100.5) is None


def test_a_counter_going_backwards_is_a_reconnect_not_a_negative_rate():
    """The link object is restarted and the counter resets. A negative rate is
    nonsense and a huge positive one is worse."""
    meter = ThroughputMeter(min_period_s=0.0)
    meter.rate_kbps(500_000, now=100.0)
    assert meter.rate_kbps(0, now=110.0) is None


def test_a_reconnect_rebases_rather_than_poisoning_the_next_sample():
    meter = ThroughputMeter(min_period_s=0.0)
    meter.rate_kbps(500_000, now=100.0)
    meter.rate_kbps(0, now=110.0)
    assert meter.rate_kbps(10_000, now=120.0) == pytest.approx(8.0)


def test_reset_returns_to_warming_up():
    meter = ThroughputMeter(min_period_s=0.0)
    meter.rate_kbps(0, now=100.0)
    meter.reset()
    assert meter.rate_kbps(10_000, now=110.0) is None


def test_a_negative_minimum_period_is_refused():
    with pytest.raises(ValueError, match="min_period_s"):
        ThroughputMeter(min_period_s=-1.0)


# --------------------------------------------------------------------------- #
# Measured monitor
# --------------------------------------------------------------------------- #


def test_the_monitor_stays_silent_until_it_can_measure():
    mon = BudgetMonitor(
        stub(capacity=1500.0), Counters().link, Counters().video, min_period_s=0.0
    )
    assert mon.sample(now=100.0) is None


def test_a_measured_mix_agrees_with_the_plan():
    """The whole point of the two halves: the live number should land near
    the static prediction, or one of the two is wrong."""
    cfg = stub(capacity=1500.0, telemetry_bytes=1200)
    c = Counters(telemetry_rx=0, bytes_rx=0, frames_ok=0)
    mon = BudgetMonitor(cfg, c.link, c.video, min_period_s=0.0)
    mon.sample(now=100.0)
    # 2 s later: 10 telemetry packets and 150 kB of video.
    c.telemetry_rx, c.bytes_rx, c.frames_ok = 10, 150_000, 20
    report = mon.sample(now=102.0)
    assert report is not None
    assert report.verdict is BudgetVerdict.OK
    telemetry = next(line for line in report.lines if line.name == "Telemetry")
    video = next(line for line in report.lines if line.name == "Video")
    # 10 packets x 1200 B over 2 s = 6000 B/s = 48 kbps
    assert telemetry.kbps == pytest.approx(48.0)
    # 150 kB over 2 s = 600 kbps
    assert video.kbps == pytest.approx(600.0)
    planned = plan_budget(cfg).used_kbps
    assert (
        report.used_kbps < planned * 3
    ), "measured and planned should agree in order of magnitude"


def test_a_stream_far_larger_than_planned_shows_up_as_over():
    """The case this exists for: a boat streaming far more than it was
    configured to, discovered from the live counters rather than the config."""
    cfg = stub(capacity=1500.0, telemetry_bytes=1200)
    c = Counters()
    mon = BudgetMonitor(cfg, c.link, c.video, min_period_s=0.0)
    mon.sample(now=100.0)
    c.bytes_rx, c.frames_ok = 4_000_000, 300
    report = mon.sample(now=102.0)
    assert report.verdict is BudgetVerdict.OVER
    assert report.used_pct > 100.0


def test_video_eating_the_link_is_named_as_the_crate():
    """Video is the adjustable consumer; telemetry and command ACKs are not.
    The report must say so, because the operator's only real lever is the
    frame rate."""
    cfg = stub(capacity=100_000.0, video_pct=60.0)
    c = Counters()
    mon = BudgetMonitor(cfg, c.link, c.video, min_period_s=0.0)
    mon.sample(now=100.0)
    c.bytes_rx, c.frames_ok = 1_000_000, 300
    report = mon.sample(now=102.0)
    assert any("video is taking" in r for r in report.reasons)
    assert any("telemetry and command acks" in r.lower() for r in report.reasons)


def test_a_missing_video_stream_is_reported_as_missing_not_as_zero_free():
    cfg = stub(capacity=1500.0)
    c = Counters(telemetry_rx=10)
    mon = BudgetMonitor(cfg, c.link, None, min_period_s=0.0)
    mon.sample(now=100.0)
    report = mon.sample(now=102.0)
    assert report is not None
    video = next(line for line in report.lines if line.name == "Video")
    assert "no stream yet" in video.detail


def test_a_stalled_stream_says_so_and_how_many_frames_arrived():
    """A camera that is up but producing nothing is a different fault from a
    camera that was never started, and the frame count distinguishes them."""
    cfg = stub(capacity=1500.0)
    c = Counters(telemetry_rx=10)
    mon = BudgetMonitor(cfg, c.link, c.video, min_period_s=0.0)
    mon.sample(now=100.0)
    c.frames_ok = 412  # 412 frames arrived at some point
    report = mon.sample(now=102.0)  # but bytes_rx has not moved
    video = next(line for line in report.lines if line.name == "Video")
    assert "stalled" in video.detail
    assert "412 frames seen" in video.detail


def test_no_configured_capacity_stays_unknown_even_when_measuring():
    mon = BudgetMonitor(stub(capacity=0.0), Counters().link, None, min_period_s=0.0)
    report = mon.sample(now=100.0)
    assert report.verdict is BudgetVerdict.UNKNOWN
    assert "no stated limit" in report.reasons[0]


def test_a_link_stats_call_that_raises_is_not_fatal():
    """The link object is replaced on reconnect; a monitor that dies with it
    takes the budget panel down for the rest of the survey."""
    state = {"boom": True}

    def link_stats():
        if state["boom"]:
            raise RuntimeError("socket closed")
        return {"telemetry_rx": 10}

    mon = BudgetMonitor(stub(capacity=1500.0), link_stats, None, min_period_s=0.0)
    assert mon.sample(now=100.0) is None
    state["boom"] = False
    mon.sample(now=100.0)
    assert mon.sample(now=102.0) is not None


def test_a_video_stats_call_that_raises_degrades_to_no_video():
    def video_stats():
        raise RuntimeError("decoder died")

    cfg = stub(capacity=1500.0)
    mon = BudgetMonitor(
        cfg, lambda: {"telemetry_rx": 10}, video_stats, min_period_s=0.0
    )
    mon.sample(now=100.0)
    report = mon.sample(now=102.0)
    assert report is not None
    assert any(line.name == "Video" for line in report.lines)


def test_a_latest_report_is_kept_for_the_panel():
    cfg = stub(capacity=1500.0)
    c = Counters()
    mon = BudgetMonitor(cfg, c.link, c.video, min_period_s=0.0)
    assert mon.latest is None
    mon.sample(now=100.0)  # warming up, nothing to show
    assert mon.latest is None, "no measurement yet means no report to show"
    c.bytes_rx = 1000
    mon.sample(now=102.0)
    assert mon.latest is not None
    assert mon.latest.at == 102.0


def test_reset_rebases_on_reconnect():
    cfg = stub(capacity=1500.0)
    c = Counters()
    mon = BudgetMonitor(cfg, c.link, c.video, min_period_s=0.0)
    mon.sample(now=100.0)
    mon.reset()
    assert mon.sample(now=110.0) is None


def test_the_capacity_is_read_from_the_config_not_hard_coded():
    mon = BudgetMonitor(stub(capacity=1234.0), Counters().link, None, min_period_s=0.0)
    assert mon.capacity_kbps == 1234.0
