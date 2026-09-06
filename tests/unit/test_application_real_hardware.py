"""Startup-path tests for real-hardware mode (``--no-simulate``).

The real driver factory is monkeypatched out so the whole Application
boot sequence — bundle construction, driver start, startup self-test,
and shutdown — can be exercised on any machine. This guards the
`simulate=False` path that a Raspberry Pi will actually run.

The self-test grace period is shortened to zero so these stay fast and
deterministic; the health/stream verdicts are exercised explicitly.
"""

import pytest
import yaml

from tests.unit.hal_fakes import (
    FakeBattery,
    FakeEchoSounder,
    FakeGNSS,
    FakeRealHardwareBundle,
    FakeThrusters,
)
from usv.application import Application, ApplicationPaths, AppLifecycleState
from usv.exceptions import USVError


def _write_config(tmp_path) -> str:
    config = {
        "schema_version": 3,
        "ui": {"enabled": False},
        "database": {"enabled": False},
        "camera": {"enabled": False},
        "telemetry": {"enabled": False},
    }
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(config))
    return str(p)


def _paths(tmp_path) -> ApplicationPaths:
    _write_config(tmp_path)
    return ApplicationPaths(
        config_path=tmp_path / "config.yaml",
        missions_dir=tmp_path / "missions",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
    )


def _build(monkeypatch, bundle):
    monkeypatch.setattr("usv.hal.real.factory.build_real_hardware", lambda _cfg: bundle)


def test_real_hardware_startup_reads_ready(monkeypatch, tmp_path):
    bundle = FakeRealHardwareBundle()
    _build(monkeypatch, bundle)

    app = Application(_paths(tmp_path), simulate=False)
    app._selftest_grace_s = 0.0
    try:
        app.initialize()
        assert app.state == AppLifecycleState.READY
        assert app.real_hw is bundle
        assert app.thrusters is bundle.thrusters
        assert app.gnss is bundle.gnss
    finally:
        app.shutdown()
    assert bundle._closed


def test_real_hardware_startup_aborts_on_dead_battery(monkeypatch, tmp_path):
    bundle = FakeRealHardwareBundle(battery=FakeBattery(healthy=False, voltage_v=0.0))
    _build(monkeypatch, bundle)

    app = Application(_paths(tmp_path), simulate=False)
    app._selftest_grace_s = 0.0
    with pytest.raises(USVError):
        app.initialize()
    assert app.state == AppLifecycleState.ABORTED


def test_real_hardware_startup_aborts_on_unhealthy_thrusters(monkeypatch, tmp_path):
    bundle = FakeRealHardwareBundle(thrusters=FakeThrusters(healthy=False))
    _build(monkeypatch, bundle)

    app = Application(_paths(tmp_path), simulate=False)
    app._selftest_grace_s = 0.0
    with pytest.raises(USVError):
        app.initialize()


class _StreamingColdStartGNSS:
    """Sentences flowing but no qualifying fix yet (cold-start receiver)."""

    def is_healthy(self) -> bool:
        return False

    def has_stream(self) -> bool:
        return True

    def read(self):
        return None


class _SilentDeadGNSS:
    """No sentences at all — equivalent to a dead serial line."""

    def is_healthy(self) -> bool:
        return False

    def has_stream(self) -> bool:
        return False

    def read(self):
        return None


def test_real_hardware_startup_allows_cold_start_gnss(monkeypatch, tmp_path):
    bundle = FakeRealHardwareBundle(gnss=_StreamingColdStartGNSS())
    _build(monkeypatch, bundle)

    app = Application(_paths(tmp_path), simulate=False)
    app._selftest_grace_s = 0.0
    try:
        app.initialize()
        assert app.state == AppLifecycleState.READY
    finally:
        app.shutdown()


def test_real_hardware_startup_aborts_on_silent_gnss(monkeypatch, tmp_path):
    bundle = FakeRealHardwareBundle(gnss=_SilentDeadGNSS())
    _build(monkeypatch, bundle)

    app = Application(_paths(tmp_path), simulate=False)
    app._selftest_grace_s = 0.0
    with pytest.raises(USVError):
        app.initialize()


def test_real_hardware_startup_aborts_on_dead_echo(monkeypatch, tmp_path):
    bundle = FakeRealHardwareBundle(echo=FakeEchoSounder(healthy=False))
    _build(monkeypatch, bundle)

    app = Application(_paths(tmp_path), simulate=False)
    app._selftest_grace_s = 0.0
    with pytest.raises(USVError):
        app.initialize()


def test_real_hardware_startup_allows_healthy_gnss_fake(monkeypatch, tmp_path):
    bundle = FakeRealHardwareBundle(
        gnss=FakeGNSS(healthy=True),
        echo=FakeEchoSounder(healthy=True),
    )
    _build(monkeypatch, bundle)

    app = Application(_paths(tmp_path), simulate=False)
    app._selftest_grace_s = 0.0
    try:
        app.initialize()
        assert app.state == AppLifecycleState.READY
    finally:
        app.shutdown()
