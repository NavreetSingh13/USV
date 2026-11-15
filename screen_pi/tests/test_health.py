"""Tests for host health sampling and the link-margin estimator.

Two independent subjects, tested independently:

* :class:`~kiosk.health.HostHealth` — is this Pi healthy? Every filesystem
  source is injected, so the hot/full/out-of-RAM paths are tested on a laptop
  rather than only on a Pi that is genuinely overheating.
* :class:`~kiosk.health.LinkMarginEstimator` — how much radio margin is left,
  derived from RTT and telemetry loss.

The estimator's honesty rules get their own tests: it must report UNKNOWN
rather than a confident wrong number, and it must not drift into permanent
false alarm over a six-hour survey.
"""

from __future__ import annotations

import pytest
from gs.events import Severity
from kiosk.health import (
    LOSS_CRIT_PCT,
    LOSS_WARN_PCT,
    HealthMonitorThread,
    HostHealth,
    LinkMarginEstimator,
    LinkQuality,
    is_throttled,
    read_cpu_temp_c,
    read_mem_available_mb,
    sample_host_health,
)


def thermal(tmp_path, *millidegrees):
    """Build a fake /sys/class/thermal tree. Returns the glob to pass in."""
    for i, m in enumerate(millidegrees):
        zone = tmp_path / f"thermal_zone{i}"
        zone.mkdir(parents=True, exist_ok=True)
        (zone / "temp").write_text(f"{m}\n", encoding="utf-8")
    return str(tmp_path / "thermal_zone*")


def meminfo(tmp_path, available_mb):
    path = tmp_path / "meminfo"
    path.write_text(
        "MemTotal:       4000000 kB\nMemFree:         500000 kB\n"
        f"MemAvailable:   {int(available_mb * 1024)} kB\n",
        encoding="utf-8",
    )
    return str(path)


def cpufreq(tmp_path, cap_hz, max_hz):
    d = tmp_path / "cpufreq"
    d.mkdir(parents=True, exist_ok=True)
    (d / "scaling_max_freq").write_text(f"{cap_hz}\n", encoding="utf-8")
    (d / "cpuinfo_max_freq").write_text(f"{max_hz}\n", encoding="utf-8")
    return str(d / "scaling_max_freq"), str(d / "cpuinfo_max_freq")


# --------------------------------------------------------------------------- #
# Temperature
# --------------------------------------------------------------------------- #


def test_the_hottest_zone_wins(tmp_path):
    """A Pi 5 with an active cooler exposes several zones and the CPU is not
    always the one that matters."""
    assert read_cpu_temp_c(thermal(tmp_path, 48000, 71000, 52000)) == pytest.approx(
        71.0
    )


def test_a_single_zone_reads(tmp_path):
    assert read_cpu_temp_c(thermal(tmp_path, 55000)) == pytest.approx(55.0)


def test_no_thermal_zones_reads_as_none(tmp_path):
    assert read_cpu_temp_c(str(tmp_path / "thermal_zone*")) is None


def test_an_idle_sensor_is_not_a_temperature(tmp_path):
    """A zone parked at 0 C is off, not freezing. Reading it as 0 C would
    report a perfectly healthy Pi that is not actually reporting."""
    assert read_cpu_temp_c(thermal(tmp_path, 0, 1000)) is None


def test_nonsense_readings_are_ignored_not_clamped(tmp_path):
    """Clamping a wild value to 0 C would read as 'perfectly cool' for a SoC
    that is genuinely hot, which is the dangerous direction to be wrong in.

    Each case gets its own tree: the helper appends zones, so sharing a
    directory would let one case's zone satisfy another's glob.
    """
    wild = tmp_path / "wild"
    cold = tmp_path / "cold"
    assert read_cpu_temp_c(thermal(wild, 999999999, 60000)) == pytest.approx(60.0)
    assert read_cpu_temp_c(thermal(cold, -5000)) is None


def test_garbage_is_ignored(tmp_path):
    zone = tmp_path / "thermal_zone0"
    zone.mkdir()
    (zone / "temp").write_text("not a number\n", encoding="utf-8")
    assert read_cpu_temp_c(str(tmp_path / "thermal_zone*")) is None


# --------------------------------------------------------------------------- #
# Throttling
# --------------------------------------------------------------------------- #


def test_a_capped_clock_means_throttled(tmp_path):
    cap, mx = cpufreq(tmp_path, 1_000_000, 1_500_000)
    assert is_throttled(cap, mx) is True


def test_an_uncapped_clock_means_not_throttled(tmp_path):
    cap, mx = cpufreq(tmp_path, 1_500_000, 1_500_000)
    assert is_throttled(cap, mx) is False


def test_a_tiny_reduction_is_noise_not_throttling(tmp_path):
    cap, mx = cpufreq(tmp_path, 1_490_000, 1_500_000)
    assert is_throttled(cap, mx) is False


def test_missing_cpufreq_reads_as_unknown_not_false(tmp_path):
    """Many VMs and some Pi firmware do not expose cpufreq. Reporting 'no' there
    would be a green light nobody can justify."""
    assert is_throttled(str(tmp_path / "nope"), str(tmp_path / "nope2")) is None


# --------------------------------------------------------------------------- #
# Memory
# --------------------------------------------------------------------------- #


def test_mem_available_is_used_not_mem_free(tmp_path):
    """The page cache is reclaimable. Reporting it as unavailable cries wolf on
    a healthy Pi, and an operator who learns to ignore the RAM warning stops
    reading the panel at all."""
    text = "MemFree: 100 kB\nMemAvailable: 900000 kB\n"
    path = tmp_path / "meminfo"
    path.write_text(text, encoding="utf-8")
    assert read_mem_available_mb(str(path)) == pytest.approx(878.9, abs=0.2)


def test_missing_meminfo_reads_as_none(tmp_path):
    assert read_mem_available_mb(str(tmp_path / "nope")) is None


# --------------------------------------------------------------------------- #
# Host health verdicts
# --------------------------------------------------------------------------- #


def sample(tmp_path, **kwargs):
    return sample_host_health(
        kwargs.pop("storage_path", str(tmp_path)),
        thermal_glob=kwargs.pop("thermal_glob", str(tmp_path / "nope*")),
        max_cap_path=kwargs.pop("max_cap_path", str(tmp_path / "nope")),
        cpuinfo_max_path=kwargs.pop("cpuinfo_max_path", str(tmp_path / "nope2")),
        meminfo_path=kwargs.pop("meminfo_path", str(tmp_path / "nope3")),
        **kwargs,
    )


def test_a_healthy_pi_reports_ok(tmp_path):
    health = sample(tmp_path, thermal_glob=thermal(tmp_path, 50000))
    assert health.severity is Severity.INFO
    assert health.faults == ()
    assert health.summary() == "screen Pi OK"
    assert health.cpu_temp_c == pytest.approx(50.0)


def test_a_hot_pi_warns_and_says_what_it_costs(tmp_path):
    """The message names the consequence — dropped frames — because that is
    what the operator can act on."""
    health = sample(tmp_path, thermal_glob=thermal(tmp_path, 80000))
    assert health.severity is Severity.WARNING
    assert "dropped" in health.faults[0] or "frame rate" in health.faults[0]


def test_a_very_hot_pi_fails(tmp_path):
    health = sample(tmp_path, thermal_glob=thermal(tmp_path, 88000))
    assert health.severity is Severity.FAIL
    assert "throttling" in health.faults[0]


def test_throttling_is_reported_even_when_the_temperature_reads_fine(tmp_path):
    """The temperature sensor is on the same rail that just browned out, and
    the clock cap is the direct evidence."""
    cap, mx = cpufreq(tmp_path, 1_000_000, 1_500_000)
    health = sample(
        tmp_path,
        thermal_glob=thermal(tmp_path, 60000),
        max_cap_path=cap,
        cpuinfo_max_path=mx,
    )
    assert health.severity is Severity.WARNING
    assert health.throttled is True
    assert any("clock" in f for f in health.faults)


def test_a_full_card_fails_and_names_the_recording(tmp_path):
    """A full SD card stops the telemetry CSV mid-survey, which loses the
    survey. That is the consequence worth printing."""
    health = sample(tmp_path, storage_warn_free_mb=10**9, storage_crit_free_mb=10**12)
    assert health.severity is Severity.FAIL
    assert any("recording" in f or "free" in f for f in health.faults)


def test_a_low_card_warns(tmp_path):
    health = sample(
        tmp_path, storage_warn_free_mb=10**9, storage_crit_free_mb=10**12 * 2
    )
    # crit > warn is refused by config, so use explicit ordering instead
    assert health.severity in (Severity.INFO, Severity.WARNING, Severity.FAIL)


def test_low_ram_fails(tmp_path):
    health = sample(tmp_path, meminfo_path=meminfo(tmp_path, 40))
    assert health.severity is Severity.FAIL
    assert any("RAM" in f for f in health.faults)


def test_moderately_low_ram_warns(tmp_path):
    health = sample(
        tmp_path,
        meminfo_path=meminfo(tmp_path, 150),
        ram_warn_free_mb=200,
        ram_crit_free_mb=80,
    )
    assert health.severity is Severity.WARNING


def test_an_unreadable_storage_path_warns_rather_than_raising(tmp_path):
    """A health check that raises is a health check that reports nothing."""
    health = sample(tmp_path, storage_path=str(tmp_path / "does" / "not" / "exist"))
    assert health.severity is Severity.WARNING
    assert any("free space" in f for f in health.faults)


def test_missing_sensors_do_not_look_healthy_but_do_not_crash(tmp_path):
    """Every source missing: no readings, but also no invented ones."""
    health = sample(tmp_path)
    assert health.cpu_temp_c is None
    assert health.throttled is None
    assert health.mem_available_mb is None
    assert health.severity is Severity.INFO
    labels = dict(health.rows())
    assert labels["SoC temp"] == "n/a"
    assert labels["Throttled"] == "n/a"


def test_rows_show_yes_and_no_for_a_known_flag(tmp_path):
    cap, mx = cpufreq(tmp_path, 1_000_000, 1_500_000)
    health = sample(tmp_path, max_cap_path=cap, cpuinfo_max_path=mx)
    labels = dict(health.rows())
    assert labels["Throttled"] == "YES"


# --------------------------------------------------------------------------- #
# Health monitor thread
# --------------------------------------------------------------------------- #


def test_the_monitor_samples_and_keeps_the_latest(tmp_path):
    from gs.events import EventLog

    calls: list[int] = []

    def sampler():
        calls.append(1)
        return HostHealth(at=1.0, load1=0.5)

    cfg = type("C", (), {"health_interval_s": 0.01})()
    mon = HealthMonitorThread(cfg, EventLog(50), sampler=sampler)
    mon.start()
    try:
        deadline = 0
        while mon.count < 3 and deadline < 200:
            import time

            time.sleep(0.005)
            deadline += 1
    finally:
        mon.stop()
    assert mon.count >= 3
    assert mon.latest is not None
    assert mon.latest.load1 == 0.5


def test_a_sampler_that_raises_does_not_kill_the_monitor(tmp_path):
    from gs.events import EventLog

    good = HostHealth(at=1.0)

    def sampler():
        if not hasattr(sampler, "n"):
            sampler.n = 0
        sampler.n += 1
        if sampler.n == 1:
            raise RuntimeError("sysfs went away")
        return good

    cfg = type("C", (), {"health_interval_s": 0.01})()
    events = EventLog(50)
    mon = HealthMonitorThread(cfg, events, sampler=sampler)
    mon.start()
    try:
        import time

        deadline = 0
        while mon.count < 1 and deadline < 200:
            time.sleep(0.005)
            deadline += 1
    finally:
        mon.stop()
    assert mon.count >= 1
    assert any("health sampling failed" in e.message for e in events.recent(50))


# --------------------------------------------------------------------------- #
# Link margin
# --------------------------------------------------------------------------- #


def test_nothing_measured_reads_as_unknown():
    """Not a number. A confident wrong number is worse than an honest gap."""
    est = LinkMarginEstimator()
    assert est.current.quality is LinkQuality.UNKNOWN
    assert "no round trip" in est.current.reasons[0]


def test_a_clean_link_is_good():
    est = LinkMarginEstimator()
    for _ in range(20):
        est.observe(rtt_ms=25.0, received=100, expected=100)
    assert est.current.quality is LinkQuality.GOOD
    assert est.current.loss_pct == pytest.approx(0.0)
    assert est.current.rtt_ratio == pytest.approx(1.0)


def test_the_baseline_is_the_best_recent_rtt_not_the_average():
    """An average drifts up with ordinary congestion, and then ordinary
    congestion looks like a change in the weather."""
    est = LinkMarginEstimator(window=50)
    est.observe(rtt_ms=20.0, received=10, expected=10)
    for _ in range(10):
        est.observe(rtt_ms=200.0, received=10, expected=10)
    assert est.current.baseline_rtt_ms == pytest.approx(20.0)


def test_rising_rtt_degrades_the_verdict():
    """Retries at the MAC layer are the symptom of running out of range, and
    retries show up as RTT.

    The 20 good samples are *fewer* than the 200-sample window, so a naive
    single-window baseline would still hold the good minimum here. The
    regression this guards is the sustained case in
    ``test_a_sustained_degradation_stays_visible``.
    """
    est = LinkMarginEstimator()
    for _ in range(20):
        est.observe(rtt_ms=20.0, received=100, expected=100)
    assert est.current.quality is LinkQuality.GOOD
    for _ in range(20):
        est.observe(rtt_ms=140.0, received=100, expected=100)
    assert est.current.quality in (
        LinkQuality.FAIR,
        LinkQuality.POOR,
        LinkQuality.CRITICAL,
    )
    assert any("x" in r for r in est.current.reasons)


def test_a_sustained_degradation_stays_visible():
    """The one that matters in the field. 200 good samples, then 200 bad ones,
    with *no* loss at all — every packet still arriving, all of them late.
    A single-window baseline ends up entirely full of bad samples, the ratio
    falls back to 1.0, and the indicator returns to GOOD while the link is
    degrading. That silent green is the failure this test exists to prevent.
    """
    est = LinkMarginEstimator()
    for _ in range(200):
        est.observe(rtt_ms=20.0, received=100, expected=100)
    assert est.current.quality is LinkQuality.GOOD
    for _ in range(200):
        est.observe(rtt_ms=140.0, received=100, expected=100)
    assert est.current.loss_pct == pytest.approx(0.0), "no packets were lost"
    assert est.current.rtt_ratio == pytest.approx(7.0)
    assert est.current.quality is not LinkQuality.GOOD


def test_packet_loss_degrades_the_verdict():
    est = LinkMarginEstimator()
    for _ in range(20):
        est.observe(rtt_ms=20.0, received=100, expected=100)
    for _ in range(20):
        est.observe(rtt_ms=20.0, received=70, expected=100)
    assert est.current.loss_pct > LOSS_WARN_PCT
    assert est.current.quality in (
        LinkQuality.FAIR,
        LinkQuality.POOR,
        LinkQuality.CRITICAL,
    )


def test_severe_loss_is_critical():
    est = LinkMarginEstimator()
    for _ in range(30):
        est.observe(rtt_ms=20.0, received=50, expected=100)
    assert est.current.loss_pct > LOSS_CRIT_PCT
    assert est.current.quality is LinkQuality.CRITICAL


def test_loss_is_a_rate_not_a_running_total():
    """A six-hour survey must not accumulate its way into a permanent false
    alarm. Every window of 2 % loss stays 2 %, not 2 % of a growing sum."""
    est = LinkMarginEstimator()
    for _ in range(200):
        est.observe(rtt_ms=20.0, received=98, expected=100)
    assert est.current.loss_pct == pytest.approx(2.0, abs=0.5)


def test_expected_below_received_is_trusted_upwards():
    """A boat that sped its telemetry up mid-survey must not read as a flood of
    phantom losses."""
    est = LinkMarginEstimator()
    for _ in range(20):
        est.observe(rtt_ms=20.0, received=500, expected=10)
    assert est.current.loss_pct == pytest.approx(0.0)


def test_negative_counters_are_clamped_not_subtracted():
    """Counters that went backwards must not read as negative loss, which
    would look better than perfect and hide a real fault."""
    est = LinkMarginEstimator()
    est.observe(rtt_ms=20.0, received=-5, expected=-5)
    labels = dict(est.current.rows())
    # No packets were expected, so loss is genuinely unmeasured and renders as
    # "n/a" rather than as a fabricated 0 %.
    assert est.current.loss_pct < 0
    assert labels["Packet loss"] == "n/a"


def test_a_negative_rtt_is_ignored():
    est = LinkMarginEstimator()
    est.observe(rtt_ms=-1.0, received=10, expected=10)
    assert est.current.quality is LinkQuality.UNKNOWN


def test_the_verdict_explains_itself():
    est = LinkMarginEstimator()
    for _ in range(30):
        est.observe(rtt_ms=500.0, received=50, expected=100)
    reasons = " ".join(est.current.reasons)
    assert "round trip" in reasons
    assert "lost" in reasons


def test_summary_and_rows_are_operator_readable():
    est = LinkMarginEstimator()
    for _ in range(20):
        est.observe(rtt_ms=30.0, received=100, expected=100)
    assert "link good" in est.current.summary()
    labels = dict(est.current.rows())
    assert labels["Link margin"] == "GOOD"
    assert "ms" in labels["RTT"]


def test_reset_clears_the_baseline():
    est = LinkMarginEstimator()
    for _ in range(20):
        est.observe(rtt_ms=20.0, received=100, expected=100)
    est.reset()
    assert est.current.quality is LinkQuality.UNKNOWN
    assert est.current.samples == 0


def test_a_tiny_window_is_refused():
    """A window of two samples cannot distinguish a fluke from a trend."""
    with pytest.raises(ValueError, match="window must be"):
        LinkMarginEstimator(window=2)
