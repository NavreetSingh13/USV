"""Differential-thrust mixing: turns (forward_pct, turn_pct) into
independent left/right thruster commands, clamped to [-100, 100].
"""
from __future__ import annotations

from typing import Tuple


def differential_mix(forward_pct: float, turn_pct: float) -> Tuple[float, float]:
    """Mix forward speed command and turn command into left/right thrust.

    forward_pct: desired forward thrust, [-100, 100]
    turn_pct: desired turn authority, positive = turn right, [-100, 100]
    Returns (left_pct, right_pct), each clamped to [-100, 100].
    """
    left = forward_pct - turn_pct
    right = forward_pct + turn_pct
    scale = max(1.0, abs(left) / 100.0, abs(right) / 100.0)
    return (left / scale, right / scale)
