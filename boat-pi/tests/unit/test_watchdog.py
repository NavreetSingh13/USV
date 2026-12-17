from usv.safety.watchdog import Watchdog


def test_no_heartbeat_is_fault():
    clock = {"t": 0.0}
    wd = Watchdog({"gnss": 1.0}, now_fn=lambda: clock["t"])
    faults = wd.check()
    assert len(faults) == 1
    assert faults[0].subsystem == "gnss"


def test_heartbeat_within_timeout_is_ok():
    clock = {"t": 0.0}
    wd = Watchdog({"gnss": 1.0}, now_fn=lambda: clock["t"])
    wd.heartbeat("gnss")
    clock["t"] = 0.5
    assert wd.check() == []


def test_heartbeat_expires_after_timeout():
    clock = {"t": 0.0}
    wd = Watchdog({"gnss": 1.0}, now_fn=lambda: clock["t"])
    wd.heartbeat("gnss")
    clock["t"] = 2.0
    faults = wd.check()
    assert len(faults) == 1
