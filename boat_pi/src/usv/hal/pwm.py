"""Pure math mapping thrust percent to servo-style ESC pulse width.

Many brushless ESCs accept a conventional RC servo PWM pulse (50 Hz carrier,
pulse width ~1-2 ms). The exact endpoints are ESC-model specific and MUST be
bench-validated (``TODO(HARDWARE_VALIDATION)`` in config/docs); this module
only maps a signed percent command to a pulse width given configured
endpoints, and tests that mapping exactly.
"""

from __future__ import annotations


def clamp_pct(pct: float) -> float:
    return max(-100.0, min(100.0, pct))


def thrust_pct_to_pulse_us(
    pct: float,
    min_pulse_us: int,
    neutral_pulse_us: int,
    max_pulse_us: int,
    invert: bool = False,
) -> int:
    """Map a signed percent thrust [-100, 100] to a pulse width in us.

    Mapping is piecewise-linear across neutral:
        +100% -> max_pulse_us, 0% -> neutral, -100% -> min_pulse_us.
    ``invert`` mirrors the sign (for mounting direction fixes on the bench).

    The result is clamped to [min_pulse_us, max_pulse_us] and rounded to the
    nearest integer microsecond.
    """
    pct = clamp_pct(pct)
    if invert:
        pct = -pct
    if pct >= 0.0:
        span = max_pulse_us - neutral_pulse_us
        pulse = neutral_pulse_us + span * (pct / 100.0)
    else:
        span = neutral_pulse_us - min_pulse_us
        pulse = neutral_pulse_us + span * (pct / 100.0)  # pct <= 0
    lo = min(min_pulse_us, neutral_pulse_us, max_pulse_us)
    hi = max(min_pulse_us, neutral_pulse_us, max_pulse_us)
    return round(max(lo, min(hi, pulse)))


def validate_endpoints(
    min_pulse_us: int, neutral_pulse_us: int, max_pulse_us: int
) -> None:
    """Reject nonsensical or degenerate endpoint configurations.

    Requires min < neutral < max so both a forward and a reverse control
    range actually exist (a zero-width span means the channel cannot steer).
    """
    if not (min_pulse_us < neutral_pulse_us < max_pulse_us):
        raise ValueError(
            "ESC pulse endpoints must satisfy min < neutral < max "
            f"(strict); got min={min_pulse_us} neutral={neutral_pulse_us} "
            f"max={max_pulse_us}"
        )
