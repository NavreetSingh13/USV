"""Wire protocol shared by the boat computer and the ground station.

This module is the single source of truth for everything that crosses the
Wi-Fi HaLow link. It is deliberately **pure and dependency-free** (stdlib
only, no ``usv.*`` imports) so that:

  * it can be vendored byte-for-byte into the ground-station bundle
    (``ground_station/gslink/protocol.py``) and the two copies are held
    identical by a parity test, and
  * it can be unit-tested without any hardware, sockets or UI.

Transport map
-------------
===========================  ======  =========================================
Stream                       Proto   Notes
===========================  ======  =========================================
Telemetry  (boat -> ground)  UDP     JSON envelope, unicast, 2-10 Hz
Commands  (ground -> boat)   UDP     JSON envelope + application-level ACK
                               and retransmit from the ground station
Events    (boat -> ground)   UDP     JSON envelope, on state/fault changes
Video     (boat -> ground)   UDP     binary, JPEG split into fragments;
                               incomplete frames are dropped, never
                               half-decoded, so video degrades by dropping
                               frames instead of stalling
File xfer (ground -> boat)   TCP     ASCII header line + raw bytes, with
                               SHA-256 verification (KML upload, planned
                               KML download)
===========================  ======  =========================================

Design rules encoded here
--------------------------
1. Every control message is **idempotent**. The ground station retransmits
   un-ACKed commands, so a duplicate ``START`` must be a no-op, not a
   second mission.
2. Every control message carries a monotonic-ish ``seq`` so the boat can
   reject stale duplicates and the ground can match ACKs.
3. Autonomous motion is commanded only through mission-level verbs. The one
   deliberate exception is ``MANUAL_CONTROL``, which carries a *bounded*
   throttle/steering setpoint for attended manual driving. It is:
     * only honoured after an explicit ``MANUAL`` takeover,
     * clamped to the boat's manual limits,
     * never retransmitted (a stale throttle is dangerous, so the ground
       sends fresh setpoints continuously and the boat stops if they stop),
     * dropped by the boat on link loss / timeout.
   There is still no raw per-motor/PWM command.
4. Filenames are validated strictly (no traversal) because the boat writes
   them to disk on an unauthenticated link.
"""

from __future__ import annotations

import json
import math
import re
import struct
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any

PROTOCOL_VERSION = 1

#: Hard cap on a JSON envelope so a malformed/hostile peer cannot force an
#: unbounded allocation on the receiving side.
MAX_ENVELOPE_BYTES = 60_000

# --------------------------------------------------------------------------- #
# Roles
# --------------------------------------------------------------------------- #


class Role(str, Enum):
    """Identity of a peer, echoed in every envelope for logging."""

    BOAT = "boat"
    GROUND = "gs"


# --------------------------------------------------------------------------- #
# Message types
# --------------------------------------------------------------------------- #


class MsgType(str, Enum):
    COMMAND = "cmd"
    TELEMETRY = "tlm"
    ACK = "ack"
    EVENT = "evt"
    PONG = "pong"


# --------------------------------------------------------------------------- #
# Commands (ground station -> boat)
# --------------------------------------------------------------------------- #


class Command(str, Enum):
    """Mission-level verbs only.

    There is deliberately no ``SET_THRUST``/``SET_MOTOR`` command: the boat
    computer owns propulsion control at all times. See ``docs/SAFETY.md``.
    """

    PING = "PING"
    """Liveness + round-trip-time probe. Answered with ``PONG`` by the boat."""

    REQUEST_STATUS = "REQUEST_STATUS"
    """Ask the boat to emit a telemetry packet immediately."""

    LOAD_MISSION = "LOAD_MISSION"
    """Load an uploaded boundary KML. ``args: {"filename": str}``."""

    START = "START"
    """Acquire home, run pre-arm checks, arm, and execute the loaded mission."""

    PAUSE = "PAUSE"
    """Stop thrust and hold position; resumable."""

    RESUME = "RESUME"
    """Resume a paused mission."""

    HOLD = "HOLD"
    """Unconditional stop-in-place. Not resumable; the operator must RTH or abort."""

    RETURN_HOME = "RETURN_HOME"
    """Navigate to the acquired home position."""

    ABORT = "ABORT"
    """Zero thrust and terminate the mission permanently."""

    SET_PARAM = "SET_PARAM"
    """Adjust an allow-listed runtime parameter. ``args: {"key", "value"}``."""

    MANUAL = "MANUAL"
    """Take manual control. The boat stops the mission and hands propulsion to
    bounded operator setpoints. ``args: {"confirm": true}``.

    Refused unless a ground station is in contact. The operator must send
    ``AUTO`` (or any stop command) to leave manual control.
    """

    MANUAL_CONTROL = "MANUAL_CONTROL"
    """A bounded manual setpoint. ``args: {"throttle_pct", "steering_pct"}``.

    ``throttle_pct`` is -100..100 (negative = astern) and ``steering_pct`` is
    -100..100 (positive = starboard). Deliberately *not* retransmitted: the
    ground sends a fresh setpoint several times a second, and the boat stops
    if they stop arriving.
    """

    AUTO = "AUTO"
    """Leave manual control and stop thrust. ``args: {}``."""


#: Commands the ground station retransmits aggressively (they change the
#: boat's physical behaviour and losing one is a safety problem, not a
#: cosmetic one).
CRITICAL_COMMANDS = frozenset(
    {
        Command.ABORT,
        Command.HOLD,
        Command.RETURN_HOME,
        Command.PAUSE,
        Command.MANUAL,
        Command.AUTO,
    }
)

#: Commands that make the boat move. The boat refuses these unless the link
#: watchdog says a ground station is present.
MOTION_COMMANDS = frozenset(
    {
        Command.START,
        Command.RESUME,
        Command.RETURN_HOME,
        Command.PAUSE,
        Command.MANUAL,
        Command.MANUAL_CONTROL,
    }
)

#: Bounds for a manual setpoint. Kept here so the sender and receiver clamp to
#: exactly the same numbers.
MANUAL_PCT_MIN = -100.0
MANUAL_PCT_MAX = 100.0


class AckStatus(str, Enum):
    OK = "ok"
    REJECTED = "rejected"
    ERROR = "error"
    BUSY = "busy"
    STALE = "stale"


class EventLevel(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class ProtocolError(ValueError):
    """Raised when a datagram/line does not conform to the protocol."""


# --------------------------------------------------------------------------- #
# Timestamp helper
# --------------------------------------------------------------------------- #


def now_ts() -> float:
    """Wall-clock Unix timestamp used in the ``ts`` field.

    This is a *display/diagnostic* stamp only. Age and round-trip measurement
    always use ``time.monotonic()`` so that an NTP step on either Pi can
    never break the link watchdog.
    """
    return time.time()


# --------------------------------------------------------------------------- #
# Envelope constructors
# --------------------------------------------------------------------------- #


def _envelope(
    mtype: MsgType,
    role: Role,
    seq: int,
    ts: float | None = None,
) -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION,
        "t": mtype.value,
        "src": role.value,
        "seq": int(seq),
        "ts": float(now_ts() if ts is None else ts),
    }


def _command_value(command: Command | str) -> str:
    """``Command(x).value`` but raising ``ProtocolError``, never ``ValueError``.

    Every caller in the link wraps protocol work in ``except
    ProtocolError``; a bare enum ``ValueError`` would escape those handlers
    and kill a receive thread over a typo in a command name.
    """
    try:
        return Command(command).value
    except ValueError as exc:
        raise ProtocolError(f"unknown command {command!r}: {exc}") from exc


def _bounded_pct(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError(f"manual {name} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ProtocolError(f"manual {name} must be finite, got {value!r}")
    if not MANUAL_PCT_MIN <= number <= MANUAL_PCT_MAX:
        raise ProtocolError(
            f"manual {name} must be in [{MANUAL_PCT_MIN}, {MANUAL_PCT_MAX}], "
            f"got {number}"
        )
    return number


def validate_manual_args(args: dict[str, Any]) -> tuple[float, float]:
    """Validate a ``MANUAL_CONTROL`` payload and return its two numbers.

    Out-of-range values are **rejected**, not clamped: a sender asking for
    more than the protocol allows is a bug (or an attack), and silently
    reducing it hides that. The boat's :class:`ManualController` separately
    clamps to its configured envelope, which may be tighter than these
    protocol bounds.

    Shared by :func:`validate_envelope` (so the ground cannot put a malformed
    setpoint on the wire) and the boat's command handler (which must still
    defend itself against an older/other peer).
    """
    if not isinstance(args, dict):
        raise ProtocolError("MANUAL_CONTROL args must be an object")
    if "throttle_pct" not in args or "steering_pct" not in args:
        raise ProtocolError(
            "MANUAL_CONTROL requires args.throttle_pct and args.steering_pct"
        )
    throttle = _bounded_pct("throttle_pct", args["throttle_pct"])
    steering = _bounded_pct("steering_pct", args["steering_pct"])
    return throttle, steering


def make_command(
    command: Command | str,
    args: dict[str, Any] | None = None,
    seq: int = 0,
    ts: float | None = None,
) -> dict[str, Any]:
    env = _envelope(MsgType.COMMAND, Role.GROUND, seq, ts)
    env["cmd"] = _command_value(command)
    if args:
        env["args"] = dict(args)
    return env


def make_telemetry(
    payload: dict[str, Any],
    seq: int = 0,
    ts: float | None = None,
) -> dict[str, Any]:
    """``payload`` is the boat's display-state snapshot plus a comms block."""
    env = _envelope(MsgType.TELEMETRY, Role.BOAT, seq, ts)
    env["d"] = dict(payload)
    return env


def make_ack(
    ack_seq: int,
    command: Command | str,
    status: AckStatus | str,
    detail: str = "",
    seq: int = 0,
    ts: float | None = None,
) -> dict[str, Any]:
    env = _envelope(MsgType.ACK, Role.BOAT, seq, ts)
    env["ack_seq"] = int(ack_seq)
    env["cmd"] = _command_value(command)
    try:
        env["status"] = AckStatus(status).value
    except ValueError as exc:
        raise ProtocolError(f"unknown ack status {status!r}: {exc}") from exc
    env["detail"] = str(detail)[:200]
    return env


def make_event(
    level: EventLevel | str,
    subsystem: str,
    message: str,
    data: dict[str, Any] | None = None,
    seq: int = 0,
    ts: float | None = None,
) -> dict[str, Any]:
    env = _envelope(MsgType.EVENT, Role.BOAT, seq, ts)
    env["level"] = EventLevel(level).value
    env["sub"] = str(subsystem)[:32]
    env["msg"] = str(message)[:300]
    if data:
        env["data"] = dict(data)
    return env


def make_pong(
    ping_seq: int,
    ground_ts: float,
    seq: int = 0,
    ts: float | None = None,
) -> dict[str, Any]:
    """Echo the ground's ``PING`` back so it can compute a one-way-corrected RTT.

    The ground station records ``t_send`` locally, receives ``ts`` (the
    moment the boat *received* the ping) and computes
    ``rtt = t_recv_local - t_send_local`` using only its own clock; the
    echoed ``ground_ts`` is used only as a cross-check against clock skew.
    """
    env = _envelope(MsgType.PONG, Role.BOAT, seq, ts)
    env["ping_seq"] = int(ping_seq)
    env["echo_ts"] = float(ground_ts)
    return env


# --------------------------------------------------------------------------- #
# Envelope codec
# --------------------------------------------------------------------------- #


def encode(message: dict[str, Any]) -> bytes:
    """Serialise an envelope to compact UTF-8 JSON.

    The envelope is structurally validated first (see
    :func:`validate_envelope`), so this raises ``ProtocolError`` rather than
    putting a message on the wire that the far end would only reject — or,
    worse, misinterpret. It also raises if the result would exceed
    ``MAX_ENVELOPE_BYTES``: a silent truncation would corrupt the stream.
    """
    validate_envelope(message)
    try:
        raw = json.dumps(message, separators=(",", ":"), allow_nan=False).encode(
            "utf-8"
        )
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"envelope is not JSON-serialisable: {exc}") from exc
    if len(raw) > MAX_ENVELOPE_BYTES:
        raise ProtocolError(
            f"envelope too large: {len(raw)} bytes > {MAX_ENVELOPE_BYTES}"
        )
    return raw


def validate_envelope(msg: dict[str, Any]) -> dict[str, Any]:
    """Structurally check an envelope. Returns it unchanged, or raises.

    Shared by :func:`encode` and :func:`decode` on purpose. A sender that
    can emit a message the receiver will reject has a bug, and the cheaper
    place to find it is here: a locally-raised ``ProtocolError`` beats a
    command that goes 1 km and comes back as silence.

    Unknown extra keys are allowed (forward compatibility).
    """
    if not isinstance(msg, dict):
        raise ProtocolError(f"envelope must be a JSON object, got {type(msg).__name__}")

    version = msg.get("v")
    if version != PROTOCOL_VERSION:
        raise ProtocolError(
            f"unsupported protocol version {version!r} (expected {PROTOCOL_VERSION})"
        )

    mtype = msg.get("t")
    if not isinstance(mtype, str) or mtype not in {m.value for m in MsgType}:
        raise ProtocolError(f"unknown message type {mtype!r}")

    seq = msg.get("seq", 0)
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ProtocolError(f"invalid seq {seq!r}")

    if mtype == MsgType.COMMAND.value:
        cmd = msg.get("cmd")
        if not isinstance(cmd, str):
            raise ProtocolError("command envelope missing 'cmd'")
        try:
            Command(cmd)
        except ValueError as exc:
            raise ProtocolError(f"unknown command {cmd!r}") from exc
        args = msg.get("args", {})
        if args is not None and not isinstance(args, dict):
            raise ProtocolError("command 'args' must be an object")
        if cmd == Command.MANUAL_CONTROL.value:
            validate_manual_args(args or {})

    elif mtype == MsgType.TELEMETRY.value:
        if not isinstance(msg.get("d"), dict):
            raise ProtocolError("telemetry envelope missing object 'd'")

    elif mtype == MsgType.EVENT.value:
        if not isinstance(msg.get("msg"), str):
            raise ProtocolError("event envelope missing 'msg'")

    elif mtype == MsgType.ACK.value:
        if not isinstance(msg.get("ack_seq"), int):
            raise ProtocolError("ack envelope missing integer 'ack_seq'")
        if not isinstance(msg.get("status"), str):
            raise ProtocolError("ack envelope missing 'status'")

    elif mtype == MsgType.PONG.value:
        if not isinstance(msg.get("ping_seq"), int):
            raise ProtocolError("pong envelope missing integer 'ping_seq'")

    return msg


def decode(raw: bytes | bytearray | str) -> dict[str, Any]:
    """Parse and validate a datagram into an envelope dict.

    Unknown extra keys are preserved (forward compatibility); anything that
    is structurally wrong raises ``ProtocolError`` so the caller can count
    and log a malformed-packet event instead of acting on garbage.
    """
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > MAX_ENVELOPE_BYTES:
            raise ProtocolError(
                f"datagram too large: {len(raw)} bytes > {MAX_ENVELOPE_BYTES}"
            )
        try:
            text = bytes(raw).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("datagram is not valid UTF-8") from exc
    else:
        text = raw
        if len(text.encode("utf-8")) > MAX_ENVELOPE_BYTES:
            raise ProtocolError("envelope too large")

    try:
        msg = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"malformed JSON: {exc}") from exc

    return validate_envelope(msg)


# --------------------------------------------------------------------------- #
# Video framing
# --------------------------------------------------------------------------- #
#
# One JPEG is split into ``frag_count`` datagrams. Any fragment loss
# invalidates the whole frame, so the receiver discards an incomplete
# buffer when a newer frame id arrives. This trades latency for integrity,
# which is the right trade for a live view: a stale or torn JPEG is worse
# than a skipped one.
#
#   0..2   magic  b"USV"
#   3      version (1 byte)
#   4..7   frame_id   uint32 big-endian, wraps
#   8..11  frag_index uint32 big-endian
#   12..15 frag_count uint32 big-endian
#   16..   payload

VIDEO_MAGIC = b"USV"
VIDEO_VERSION = 1
_VIDEO_HDR = struct.Struct("!3sBIII")
VIDEO_HEADER_SIZE = _VIDEO_HDR.size  # 16

#: A JPEG payload larger than this is split; single-frame video (tiny
#: thumbnails) still works because the header alone is 16 bytes.
MAX_VIDEO_FRAGMENTS = 4096


@dataclass(frozen=True)
class VideoFragment:
    frame_id: int
    index: int
    count: int
    payload: bytes

    @property
    def is_last(self) -> bool:
        return self.index == self.count - 1


def fragment_count(nbytes: int, payload_bytes: int) -> int:
    """Number of datagrams a JPEG of ``nbytes`` needs."""
    if nbytes <= 0:
        return 0
    if payload_bytes <= 0:
        raise ProtocolError("fragment payload size must be > 0")
    return (nbytes + payload_bytes - 1) // payload_bytes


def encode_video_fragment(
    frame_id: int,
    index: int,
    count: int,
    payload: bytes,
) -> bytes:
    frame_id &= 0xFFFFFFFF
    if count <= 0 or count > MAX_VIDEO_FRAGMENTS:
        raise ProtocolError(f"invalid fragment count {count}")
    if not 0 <= index < count:
        raise ProtocolError(f"fragment index {index} out of range for count {count}")
    if not payload:
        raise ProtocolError("empty fragment payload")
    return _VIDEO_HDR.pack(VIDEO_MAGIC, VIDEO_VERSION, frame_id, index, count) + payload


def decode_video_fragment(datagram: bytes | bytearray) -> VideoFragment:
    if len(datagram) < VIDEO_HEADER_SIZE:
        raise ProtocolError("video datagram shorter than header")
    magic, version, frame_id, index, count = _VIDEO_HDR.unpack(
        bytes(datagram[:VIDEO_HEADER_SIZE])
    )
    if magic != VIDEO_MAGIC:
        raise ProtocolError("bad video magic")
    if version != VIDEO_VERSION:
        raise ProtocolError(f"unsupported video framing version {version}")
    if count == 0 or count > MAX_VIDEO_FRAGMENTS:
        raise ProtocolError(f"invalid fragment count {count}")
    if index >= count:
        raise ProtocolError(f"fragment index {index} >= count {count}")
    payload = bytes(datagram[VIDEO_HEADER_SIZE:])
    if not payload:
        raise ProtocolError("empty video fragment payload")
    return VideoFragment(frame_id=frame_id, index=index, count=count, payload=payload)


def frame_id_is_newer(candidate: int, current: int) -> bool:
    """Wrap-safe "is ``candidate`` a newer frame id than ``current``?".

    Video ids are ``uint32`` and wrap after ~7.5 years at 8 fps, but a
    naive ``>`` would then reject every frame forever. Comparing the
    modular difference against 2**31 handles the wrap correctly.

    Equal ids are **not** newer. A duplicate datagram is the common case on
    a lossy link, and reporting it as new would let a stale fragment
    overwrite a frame the console already completed.

    Note the unavoidable ambiguity: two ids more than 2**31 apart cannot be
    ordered. That cannot happen in practice — at 15 fps the id space takes
    ~8.5 years to traverse — but the caller must not assume total ordering.
    """
    delta = (candidate - current) & 0xFFFFFFFF
    if delta == 0:
        return False
    return delta < 0x80000000


# --------------------------------------------------------------------------- #
# File transfer line protocol (TCP)
# --------------------------------------------------------------------------- #
#
#   ground -> boat   PUT <name> <nbytes> <sha256hex>\n<raw bytes>
#   ground -> boat   GET <name>\n
#   ground -> boat   LIST\n
#   ground -> boat   DELETE <name>\n
#   ground -> boat   PING\n
#
#   boat -> ground   OK <name> <nbytes> <sha256hex>\n
#   boat -> ground   DATA <name> <nbytes> <sha256hex>\n<raw bytes>
#   boat -> ground   LIST <count> [<name> <nbytes>]...\n
#   boat -> ground   PONG\n
#   boat -> ground   ERR <code> <message>\n

#: Filenames are restricted to this charset: no spaces, no separators, no
#: unicode. The link is unauthenticated, so the boat must never write a
#: path an attacker chose.
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")

MAX_FILENAME_LEN = 96
MAX_FILE_LINE_BYTES = 512

#: Terminator for an ASCII control line on the file channel. Control lines are
#: newline-delimited, and a reader that has not seen the newline must keep
#: waiting — so omitting it looks exactly like a dead peer.
LINE_END = b"\n"


class FileOp(str, Enum):
    PUT = "PUT"
    GET = "GET"
    LIST = "LIST"
    DELETE = "DELETE"
    PING = "PING"


def sanitize_filename(name: str) -> str:
    """Return ``name`` if it is a safe single path component, else raise.

    Rejects absolute paths, ``..``, subdirectories, shell metacharacters and
    non-ASCII. Callers must use the return value, never the raw input.

    Trailing dots and spaces are rejected too. Linux happily creates
    ``report.``; Windows and SMB silently turn it into ``report``. Survey
    logs get copied off these Pis, so a name that changes shape on the way
    off the boat is a data-integrity problem, not a cosmetic one.
    """
    if not isinstance(name, str):
        raise ProtocolError("filename must be a string")
    if len(name) > MAX_FILENAME_LEN:
        raise ProtocolError(f"filename too long (> {MAX_FILENAME_LEN})")
    if name in (".", ".."):
        raise ProtocolError("filename must not be a relative path element")
    if "/" in name or "\\" in name:
        raise ProtocolError(f"filename must not contain a path separator: {name!r}")
    if name != name.rstrip(". "):
        raise ProtocolError(
            f"filename must not end with a dot or space ({name!r}) — it would "
            f"be silently renamed when copied to Windows or an SMB share"
        )
    if not _SAFE_NAME.match(name):
        raise ProtocolError(
            f"unsafe filename {name!r} — allowed: [A-Za-z0-9._-], must start alphanumeric"
        )
    return name


def is_safe_filename(name: str) -> bool:
    try:
        sanitize_filename(name)
    except ProtocolError:
        return False
    return True


@dataclass(frozen=True)
class FileRequest:
    op: FileOp
    filename: str = ""
    size: int = 0
    sha256: str = ""


@dataclass(frozen=True)
class FileResponse:
    status: str  # "OK" | "DATA" | "LIST" | "PONG" | "ERR"
    filename: str = ""
    size: int = 0
    sha256: str = ""
    message: str = ""
    entries: tuple[tuple[str, int], ...] = ()


def _decode_line(line: bytes | str) -> str:
    if isinstance(line, (bytes, bytearray)):
        if len(line) > MAX_FILE_LINE_BYTES:
            raise ProtocolError("control line too long")
        try:
            text = bytes(line).decode("ascii")
        except UnicodeDecodeError as exc:
            raise ProtocolError("control line is not ASCII") from exc
    else:
        if len(line.encode("ascii", errors="ignore")) > MAX_FILE_LINE_BYTES:
            raise ProtocolError("control line too long")
        text = line
    text = text.rstrip("\r\n")
    if not text:
        raise ProtocolError("empty control line")
    return text


def _nonneg_int(token: str, field: str) -> int:
    try:
        value = int(token)
    except ValueError as exc:
        raise ProtocolError(f"{field} must be an integer, got {token!r}") from exc
    if value < 0:
        raise ProtocolError(f"{field} must be >= 0, got {value}")
    return value


def encode_file_request(request: FileRequest) -> bytes:
    """Serialise a request into a single ASCII control line (no newline)."""
    if request.op is FileOp.PING or request.op is FileOp.LIST:
        return request.op.value.encode("ascii")
    name = sanitize_filename(request.filename)
    if request.op is FileOp.PUT:
        return (
            f"{FileOp.PUT.value} {name} {int(request.size)} "
            f"{request.sha256 or '-'}"
        ).encode("ascii")
    if request.op is FileOp.GET:
        return f"{FileOp.GET.value} {name}".encode("ascii")
    if request.op is FileOp.DELETE:
        return f"{FileOp.DELETE.value} {name}".encode("ascii")
    raise ProtocolError(f"unhandled file op {request.op}")


def parse_file_request(line: bytes | str) -> FileRequest:
    text = _decode_line(line)
    parts = text.split(" ")
    op_token = parts[0].upper()
    try:
        op = FileOp(op_token)
    except ValueError as exc:
        raise ProtocolError(f"unknown file op {op_token!r}") from exc

    if op in (FileOp.PING, FileOp.LIST):
        if len(parts) != 1:
            raise ProtocolError(f"{op.value} takes no arguments")
        return FileRequest(op=op)

    # GET and DELETE carry a name only. They are read-only / no-payload ops,
    # so demanding a size and digest from them (as an earlier revision of
    # this function did) would reject every line the encoder can produce.
    if op in (FileOp.GET, FileOp.DELETE):
        if len(parts) != 2:
            raise ProtocolError(
                f"{op.value} requires 1 argument (name), got {len(parts) - 1}"
            )
        return FileRequest(op=op, filename=sanitize_filename(parts[1]))

    # PUT is the only op with a payload, so it is the only one that declares
    # the size and digest the sender is about to stream.
    if op is FileOp.PUT:
        if len(parts) != 4:
            raise ProtocolError(
                f"PUT requires 3 arguments (name size sha256), got {len(parts) - 1}"
            )
        name = sanitize_filename(parts[1])
        size = _nonneg_int(parts[2], "size")
        digest = parts[3]
        if digest != "-" and not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ProtocolError("sha256 must be 64 lowercase hex chars or '-'")
        return FileRequest(op=op, filename=name, size=size, sha256=digest)

    raise ProtocolError(f"unhandled file op {op}")


def encode_file_response(response: FileResponse) -> bytes:
    if response.status == "ERR":
        msg = re.sub(r"[\r\n]+", " ", response.message)[:200]
        return f"ERR {msg}".encode("ascii", errors="replace")
    if response.status == "PONG":
        return b"PONG"
    if response.status == "LIST":
        out = [f"LIST {len(response.entries)}"]
        for name, size in response.entries:
            out.append(f"{name} {size}")
        return " ".join(out).encode("ascii")
    if response.status in ("OK", "DATA"):
        name = sanitize_filename(response.filename)
        return (
            f"{response.status} {name} {int(response.size)} {response.sha256 or '-'}"
        ).encode("ascii")
    raise ProtocolError(f"unhandled file response status {response.status!r}")


def encode_file_request_line(request: FileRequest) -> bytes:
    """Serialise a request as a complete, newline-terminated control line.

    Use this when *sending* a request. :func:`encode_file_request` omits the
    terminator so that a caller streaming raw bytes straight after the header
    (the upload payload) stays unambiguous — but a peer that reads a line will
    block until it sees the newline, and that presents as a dead link rather
    than as a bug.
    """
    return encode_file_request(request) + LINE_END


def encode_file_response_line(response: FileResponse) -> bytes:
    """Serialise a response as a complete, newline-terminated control line."""
    return encode_file_response(response) + LINE_END


def parse_file_response(line: bytes | str) -> FileResponse:
    text = _decode_line(line)
    parts = text.split(" ")
    status = parts[0].upper()

    if status == "ERR":
        return FileResponse(status="ERR", message=" ".join(parts[1:]) or "unknown error")
    if status == "PONG":
        return FileResponse(status="PONG")
    if status == "LIST":
        if len(parts) < 2:
            raise ProtocolError("LIST requires a count")
        count = _nonneg_int(parts[1], "count")
        rest = parts[2:]
        if len(rest) != count * 2:
            raise ProtocolError(f"LIST declared {count} entries but listed {len(rest) // 2}")
        entries: list[tuple[str, int]] = []
        for i in range(count):
            name = sanitize_filename(rest[i * 2])
            entries.append((name, _nonneg_int(rest[i * 2 + 1], "size")))
        return FileResponse(status="LIST", entries=tuple(entries))
    if status in ("OK", "DATA"):
        if len(parts) != 4:
            raise ProtocolError(f"{status} requires 3 arguments (name size sha256)")
        name = sanitize_filename(parts[1])
        size = _nonneg_int(parts[2], "size")
        digest = parts[3]
        if digest != "-" and not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ProtocolError("sha256 must be 64 lowercase hex chars or '-'")
        return FileResponse(status=status, filename=name, size=size, sha256=digest)
    raise ProtocolError(f"unknown file response status {status!r}")


__all__ = [
    "CRITICAL_COMMANDS",
    "LINE_END",
    "MANUAL_PCT_MAX",
    "MANUAL_PCT_MIN",
    "MAX_ENVELOPE_BYTES",
    "MAX_FILENAME_LEN",
    "MAX_FILE_LINE_BYTES",
    "MOTION_COMMANDS",
    "PROTOCOL_VERSION",
    "VIDEO_HEADER_SIZE",
    "AckStatus",
    "Command",
    "EventLevel",
    "FileOp",
    "FileRequest",
    "FileResponse",
    "MsgType",
    "ProtocolError",
    "Role",
    "VideoFragment",
    "decode",
    "decode_video_fragment",
    "encode",
    "encode_file_request",
    "encode_file_request_line",
    "encode_file_response",
    "encode_file_response_line",
    "encode_video_fragment",
    "fragment_count",
    "frame_id_is_newer",
    "is_safe_filename",
    "make_ack",
    "make_command",
    "make_event",
    "make_pong",
    "make_telemetry",
    "now_ts",
    "parse_file_request",
    "parse_file_response",
    "sanitize_filename",
    "validate_envelope",
    "validate_manual_args",
]
