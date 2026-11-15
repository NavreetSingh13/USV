"""Generic PID controller with anti-windup clamping.

Pure logic, no hardware/time-of-day dependency beyond an injected dt,
which makes this trivially unit-testable and reusable for heading,
speed, or any other closed-loop control variable.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PIDController:
    kp: float
    ki: float
    kd: float
    output_min: float = -100.0
    output_max: float = 100.0
    integral_limit: float = 50.0

    _integral: float = 0.0
    _prev_error: float | None = None

    def reset(self) -> None:
        self._integral = 0.0
        self._prev_error = None

    def update(self, error: float, dt: float) -> float:
        if dt <= 0:
            raise ValueError("dt must be > 0")

        self._integral += error * dt
        self._integral = max(
            -self.integral_limit, min(self.integral_limit, self._integral)
        )

        derivative = (
            0.0 if self._prev_error is None else (error - self._prev_error) / dt
        )
        self._prev_error = error

        output = self.kp * error + self.ki * self._integral + self.kd * derivative
        return max(self.output_min, min(self.output_max, output))
