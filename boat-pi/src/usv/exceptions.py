"""Exception hierarchy for the USV software stack."""


class USVError(Exception):
    """Base class for all USV software errors."""


class ConfigError(USVError):
    """Raised when configuration is missing, malformed, or fails validation."""


class GISError(USVError):
    """Raised on invalid/unsupported geometry, projection, or file format issues."""


class MissionValidationError(USVError):
    """Raised when a mission or survey boundary fails validation."""


class HardwareFaultError(USVError):
    """Raised when a hardware subsystem reports or is detected to be faulty."""

    def __init__(self, subsystem: str, message: str, fault_code: str = "UNKNOWN"):
        self.subsystem = subsystem
        self.fault_code = fault_code
        super().__init__(f"[{subsystem}:{fault_code}] {message}")
