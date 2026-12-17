from usv.models import FaultSeverity
from usv.safety.safety_manager import SafetyManager, SafetyRuleResult


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


def test_rule_fires_after_debounce():
    clock = FakeClock()
    sm = SafetyManager(now_fn=clock)
    events = []
    sm.subscribe(events.append)

    def rule():
        return SafetyRuleResult(True, "CRITICAL", "voltage low", "BAT_LOW")

    sm.register_rule("battery", rule, debounce_s=2.0)
    assert sm.evaluate() == []  # before debounce
    clock.advance(2.0)
    fired = sm.evaluate()
    assert len(fired) == 1
    assert fired[0].status == "FAULT"
    assert fired[0].severity == FaultSeverity.CRITICAL
    assert events and events[0].status == "FAULT"


def test_rule_does_not_refire_while_latched():
    clock = FakeClock()
    sm = SafetyManager(now_fn=clock)

    def rule():
        return SafetyRuleResult(True, "WARNING", "x", "X")

    sm.register_rule("r", rule, debounce_s=0.0)
    sm.evaluate()
    clock.advance(10.0)
    assert sm.evaluate() == []  # still latched, no duplicate


def test_rule_clears_after_hysteresis():
    clock = FakeClock()
    sm = SafetyManager(now_fn=clock)
    flag = {"v": True}

    def rule():
        if flag["v"]:
            return SafetyRuleResult(True, "WARNING", "hot", "TEMP")
        return None

    sm.register_rule("temp", rule, debounce_s=0.0, hys_clear_s=5.0)
    sm.evaluate()
    assert sm.has_warning_or_critical()
    flag["v"] = False
    assert sm.evaluate() == []  # held by hysteresis
    clock.advance(5.0)
    cleared = sm.evaluate()
    assert cleared and cleared[0].status == "OK"


def test_has_critical():
    clock = FakeClock()
    sm = SafetyManager(now_fn=clock)

    def rule():
        return SafetyRuleResult(True, "CRITICAL", "loss", "GNSS_LOST")

    sm.register_rule("gnss", rule, debounce_s=0.0)
    sm.evaluate()
    assert sm.has_critical()


def test_snapshot_contains_current_faults():
    clock = FakeClock()
    sm = SafetyManager(now_fn=clock)

    def rule():
        return SafetyRuleResult(True, "WARNING", "low battery", "BATT")

    sm.register_rule("b", rule, debounce_s=0.0)
    sm.evaluate()
    snap = sm.snapshot()
    assert len(snap) == 1
    assert snap[0].status == "FAULT"


def test_evaluator_returns_none_no_event():
    sm = SafetyManager()

    def rule():
        return None

    sm.register_rule("ok", rule, debounce_s=0.0)
    assert sm.evaluate() == []
    assert sm.snapshot() == []
