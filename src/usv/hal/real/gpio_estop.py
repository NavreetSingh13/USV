"""Real emergency-stop driver: debounced GPIO input.

The E-stop is read by the control loop every iteration. Two protection layers
apply the same istate:

1. Software: this driver + ``MissionExecutor.step`` zero thrust and enter
   ``SAFE_HOLD`` when the input asserts.
2. Hardware (NOT IMPLEMENTED here): a hard-wired power cut that works
   INDEPENDENTLY of software. No software E-stop is a substitute for it —
   wire the physical cut before any powered thruster test (SAFETY.md §4).

Polarity is configurable (``active_low``) and a short debounce filters switch
bounce. Assumptions (``TODO(HARDWARE_VALIDATION)``): pin number, polarity,
and pull direction match the fitted switch wiring.
"""

from __future__ import annotations

from collections.abc import Callable

from usv.config.schema import EStopConfig
from usv.hal.ports import DigitalInput

NowFn = Callable[[], float]


class GPIOToggleEStop:
    """Debounced GPIO E-stop implementing EStopInterface."""

    def __init__(
        self,
        pin: DigitalInput,
        config: EStopConfig,
        now_fn: NowFn | None = None,
    ):
        import time as _time

        self._pin = pin
        self._config = config
        self._now = now_fn or _time.monotonic
        # The latched "released" level: high for active-low, low for active-high.
        self._level = config.active_low
        self._pending: bool | None = None
        self._pending_since = 0.0

    def is_triggered(self) -> bool:
        raw = self._pin.read()
        if self._pending != raw:
            self._pending = raw
            self._pending_since = self._now()
        if self._now() - self._pending_since >= self._config.debounce_s:
            self._level = self._pending
        level = bool(self._level)

        if self._config.active_low:
            return not level
        return level
