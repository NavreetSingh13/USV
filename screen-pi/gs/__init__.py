"""Ground-station (screen Pi) operator console for the survey USV.

Layering, so each piece is testable on its own:

    gslink.protocol   vendored copy of the boat's wire protocol
    gs.config         config load + validation
    gs.events         bounded, thread-safe event log
    gs.link           UDP command/telemetry/ack/pong + retransmit
    gs.video          fragmented-JPEG reassembly
    gs.mission        local KML store + TCP upload to the boat
    gs.recorder       CSV telemetry logging
    gs.mapview        canvas map (boundary / planned / track / boat)
    gs.app            the model: state, commands, view models

``kiosk.ui`` supplies the touchscreen shell on top of this package. Everything
here is reachable without a display, which is what lets the test suite run
headless.
"""

from gs.config import GSConfig, GSConfigError, load_gs_config
from gs.events import EventLog, LogEvent, Severity

__version__ = "1.0.0"

__all__ = [
    "EventLog",
    "GSConfig",
    "GSConfigError",
    "LogEvent",
    "Severity",
    "__version__",
    "load_gs_config",
]
