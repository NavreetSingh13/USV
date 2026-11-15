import time


def test_telemetry_disabled_is_noop():
    from usv.telemetry import TelemetrySender

    s = TelemetrySender("127.0.0.1", 0, send_rate_hz=10.0, enabled=False)
    assert not s.enabled
    s.set_provider(lambda: {"state": "RUNNING"})
    s.start()
    time.sleep(0.1)
    s.stop()
    assert s.packets_sent == 0


def test_telemetry_requires_provider():
    from usv.telemetry import TelemetrySender

    s = TelemetrySender("127.0.0.1", 9, enabled=True)
    s.start()  # no provider -> no thread
    time.sleep(0.05)
    s.stop()
    assert s.packets_sent == 0


def test_telemetry_empty_host_disables():
    from usv.telemetry import TelemetrySender

    s = TelemetrySender("", 9, enabled=True)
    assert not s.enabled
