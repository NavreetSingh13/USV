"""Mission boundary files: local store, validation, and upload to the boat.

The boat never gets a mission from its own disk over the radio. The console
holds the authoritative KML, validates it *locally* before touching the
link, uploads it over the dedicated TCP file channel, and only then sends
``LOAD_MISSION``. That ordering matters: a truncated KML that reaches the
boat's planner wastes a full round trip to report an error the console could
have caught from the file's SHA-256 alone.

Every transfer is SHA-256 verified on both ends, and the console writes to a
temporary file and renames on success, so a partially-received file can never
be mistaken for a complete one.
"""

from __future__ import annotations

import hashlib
import math
import re
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from gs.config import GSConfig
from gs.events import EventLog
from gslink import protocol as proto

#: Read size for the upload stream. Matches the boat's file reader.
_CHUNK = 16 * 1024

#: Give up on a stalled transfer after this long. A KML is kilobytes, so a
#: minute is an eternity — but the SD card on the boat could be genuinely
#: wedged, and the operator needs the console back.
_TRANSFER_TIMEOUT_S = 60.0

#: Sanity ceiling on a boundary file. The boat's parser is not hardened
#: against a multi-gigabyte KML, and neither is a survey.
MAX_MISSION_BYTES = 32 * 1024 * 1024

#: A survey boundary that produces fewer than this many waypoints is not a
#: survey. Caught on the console so the operator does not have to see the
#: boat's planner reject it over a 1 km link.
MIN_PLANNED_WAYPOINTS = 4

#: The boat's default lawnmower spacing, mirrored so the console can spot a
#: boundary too small to survey without asking. The boat's planner owns the
#: real value; this is a pre-flight sanity bound, not a second source of truth.
_LINE_SPACING_M = 12.0

#: Minimum survey lines. Two is the floor for a meaningful pass-and-return;
#: a single line is a transect, not an area survey. Checked as lines rather
#: than waypoints because the waypoint count has a fixed overhead and bottoms
#: out at 4 for any input, so it can never reject a degenerate boundary.
MIN_SURVEY_LINES = 2


class TransferState(str, Enum):
    IDLE = "IDLE"
    VALIDATING = "VALIDATING"
    UPLOADING = "UPLOADING"
    VERIFYING = "VERIFYING"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class MissionFile:
    """A local boundary file that has been checked over."""

    path: Path
    name: str
    size: int
    sha256: str
    waypoint_estimate: int

    @property
    def is_uploadable(self) -> bool:
        return bool(self.name) and proto.is_safe_filename(self.name)


class MissionStore:
    """Local mission files plus the TCP client that pushes them to the boat.

    Transfers run on a worker thread so the UI never blocks; progress is
    polled through :meth:`progress`.
    """

    def __init__(
        self,
        config: GSConfig,
        events: EventLog | None = None,
        now_fn: Any = None,
        *,
        host_provider: Callable[[], str | None] | None = None,
    ):
        self._cfg = config
        self._events = events or EventLog()
        self._now = now_fn or time.monotonic
        #: Resolves the boat's current address. The link learns it from
        #: telemetry, so file transfers follow the boat across DHCP leases
        #: instead of using a stale value from the config file.
        self._host_provider = host_provider

        self._dir = Path(config.missions_dir)
        self._dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._state = TransferState.IDLE
        self._current: str | None = None
        self._sent = 0
        self._total = 0
        self._detail = ""
        self._result: str | None = None
        self._uploaded: list[MissionFile] = []
        self._remote_files: list[tuple[str, int]] = []
        self._thread: threading.Thread | None = None
        self._download_thread: threading.Thread | None = None
        self._cancel = threading.Event()

        #: Fired on the transfer thread when a transfer reaches a terminal
        #: state. ``(state, name, detail) -> None``
        self._on_change: list[Any] = []

    # ------------------------------------------------------------------ #
    # Local side
    # ------------------------------------------------------------------ #
    def local_files(self) -> list[Path]:
        try:
            return sorted(
                (
                    p
                    for p in self._dir.iterdir()
                    if p.is_file() and p.suffix.lower() == ".kml"
                ),
                key=lambda p: p.name,
            )
        except OSError as exc:
            self._events.fail("mission", f"cannot list {self._dir}: {exc}")
            return []

    def validate(self, path: Path | str) -> MissionFile | None:
        """Check a boundary file locally. Returns None and logs on failure.

        Deliberately shallow: it verifies the file is a safe, bounded, valid
        KML with a polygon, and estimates waypoints. It does **not** re-plan
        the mission — the boat's planner owns that, and duplicating it here
        would create a second source of truth for survey geometry.
        """
        p = Path(path)
        if not p.is_file():
            self._events.fail("mission", f"no such file: {p}")
            return None
        try:
            size = p.stat().st_size
        except OSError as exc:
            self._events.fail("mission", f"cannot stat {p}: {exc}")
            return None
        if size == 0:
            self._events.fail("mission", f"{p.name} is empty")
            return None
        if size > MAX_MISSION_BYTES:
            self._events.fail(
                "mission",
                f"{p.name} is {size / 1e6:.1f} MB — the limit is "
                f"{MAX_MISSION_BYTES / 1e6:.0f} MB",
            )
            return None
        if not proto.is_safe_filename(p.name):
            self._events.fail(
                "mission",
                f"{p.name!r} is not a usable mission filename — use letters, "
                f"digits, '.', '_' and '-' only, max {proto.MAX_FILENAME_LEN} chars",
            )
            return None
        try:
            raw = p.read_bytes()
        except OSError as exc:
            self._events.fail("mission", f"cannot read {p.name}: {exc}")
            return None
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            self._events.fail("mission", f"{p.name} is not valid UTF-8 text")
            return None
        if "<kml" not in text.lower():
            self._events.fail(
                "mission", f"{p.name} has no <kml> element — is it a KML file?"
            )
            return None
        coords = _extract_coordinates(text)
        if len(coords) < 3:
            self._events.fail(
                "mission",
                f"{p.name} has {len(coords)} coordinate(s); a survey boundary "
                f"needs a polygon of at least 3",
            )
            return None
        estimate = _estimate_waypoints(coords)
        lines, _ = _plan_estimate(coords)
        if lines < MIN_SURVEY_LINES:
            self._events.fail(
                "mission",
                f"{p.name} spans about {lines} survey line(s) at "
                f"{_LINE_SPACING_M:.0f} m spacing; the boundary is smaller than "
                f"the minimum of {MIN_SURVEY_LINES} lines, so there is nothing "
                f"to survey",
            )
            return None
        if estimate < MIN_PLANNED_WAYPOINTS:
            self._events.fail(
                "mission",
                f"{p.name} would plan only ~{estimate} waypoint(s) — the "
                f"boundary is too small for the current line spacing",
            )
            return None

        mf = MissionFile(
            path=p,
            name=p.name,
            size=size,
            sha256=hashlib.sha256(raw).hexdigest(),
            waypoint_estimate=estimate,
        )
        self._events.ok(
            "mission",
            f"{p.name} is valid: {size / 1024:.0f} KiB, ~{lines} lines / "
            f"~{estimate} waypoints, sha256 {mf.sha256[:12]}...",
        )
        return mf

    # ------------------------------------------------------------------ #
    # Remote side
    # ------------------------------------------------------------------ #
    def upload(self, path: Path | str) -> bool:
        """Validate then upload a boundary file on a worker thread."""
        with self._lock:
            if self._state in (
                TransferState.VALIDATING,
                TransferState.UPLOADING,
                TransferState.VERIFYING,
            ):
                self._events.warn(
                    "mission",
                    f"a transfer is already running ({self._current}); wait for "
                    f"it to finish",
                )
                return False
            self._state = TransferState.VALIDATING
            self._current = Path(path).name
            self._sent = 0
            self._total = 0
            self._detail = "validating locally"
            self._result = None
        self._cancel.clear()
        self._thread = threading.Thread(
            target=self._upload_worker,
            args=(Path(path),),
            name="gs-mission-upload",
            daemon=True,
        )
        self._thread.start()
        return True

    def cancel(self) -> None:
        self._cancel.set()
        self._events.warn("mission", "cancel requested for the running transfer")

    def _set_state(
        self, state: TransferState, detail: str = "", result: str | None = None
    ) -> None:
        with self._lock:
            self._state = state
            self._detail = detail
            if result is not None:
                self._result = result
        for cb in list(self._on_change):
            try:
                cb(state, self._current, detail)
            except Exception:  # noqa: BLE001
                pass

    def _upload_worker(self, path: Path) -> None:
        mf = self.validate(path)
        if mf is None:
            self._set_state(TransferState.FAILED, "local validation failed")
            return
        try:
            with self._connect() as sock:
                sock.sendall(
                    proto.encode_file_request_line(
                        proto.FileRequest(
                            op=proto.FileOp.PUT,
                            filename=mf.name,
                            size=mf.size,
                            sha256=mf.sha256,
                        )
                    )
                )
                # One request, one reply: the boat streams to a temporary
                # file and only answers once it has the whole payload, so
                # there is no pre-stream OK to wait for. Waiting for one would
                # deadlock every upload until the transfer timed out.
                with self._lock:
                    self._total = mf.size
                self._set_state(
                    TransferState.UPLOADING,
                    f"uploading {mf.size / 1024:.0f} KiB to {self._boat_host()}",
                )
                self._stream(sock, path, mf)
                if self._cancel.is_set():
                    self._set_state(TransferState.CANCELLED, "cancelled by operator")
                    return
                self._set_state(
                    TransferState.VERIFYING, "waiting for the boat to confirm"
                )
                final = self._read_response(sock)
        except TransferCancelled:
            self._set_state(TransferState.CANCELLED, "cancelled by operator")
            return
        except (TransferError, OSError, proto.ProtocolError) as exc:
            self._set_state(TransferState.FAILED, str(exc))
            self._events.fail("mission", f"upload of {path.name} failed: {exc}")
            return

        if final.status == "ERR":
            self._set_state(
                TransferState.FAILED, f"the boat rejected the file: {final.message}"
            )
            self._events.fail(
                "mission", f"the boat rejected {path.name}: {final.message}"
            )
            return
        if final.status != "OK":
            self._set_state(
                TransferState.FAILED, f"unexpected final status {final.status!r}"
            )
            return
        if final.filename and final.filename != mf.name:
            self._set_state(
                TransferState.FAILED,
                f"the boat confirmed {final.filename!r} but we sent {mf.name!r}",
            )
            return
        if final.size and final.size != mf.size:
            self._set_state(
                TransferState.FAILED,
                f"the boat stored {final.size} bytes but we sent {mf.size}",
            )
            return
        if final.sha256 and final.sha256 != mf.sha256:
            self._set_state(
                TransferState.FAILED,
                f"checksum mismatch: boat has {final.sha256[:12]}..., we sent "
                f"{mf.sha256[:12]}...",
            )
            self._events.critical(
                "mission",
                f"CHECKSUM MISMATCH uploading {path.name} — the boat's copy is "
                f"corrupt. Do not LOAD_MISSION; re-upload.",
            )
            return

        with self._lock:
            self._uploaded = [m for m in self._uploaded if m.name != mf.name]
            self._uploaded.append(mf)
        self._set_state(
            TransferState.DONE,
            f"{mf.name} uploaded and verified on the boat",
        )
        self._events.ok(
            "mission",
            f"{mf.name} uploaded and SHA-256 verified on the boat — send "
            f"LOAD_MISSION to plan it",
        )

    def _stream(self, sock: socket.socket, path: Path, mf: MissionFile) -> None:
        sent = 0
        with path.open("rb") as fh:
            while True:
                if self._cancel.is_set():
                    raise TransferCancelled
                chunk = fh.read(_CHUNK)
                if not chunk:
                    break
                sock.sendall(chunk)
                sent += len(chunk)
                with self._lock:
                    self._sent = sent

    def _boat_host(self) -> str:
        """The boat's current address, discovered if the config says auto."""
        if self._host_provider is not None:
            host = self._host_provider()
            if host:
                return host
        configured = str(self._cfg.boat_host).strip()
        if configured.lower() in ("", "auto", "broadcast"):
            raise TransferError(
                "the boat's address is not known yet — wait for its telemetry "
                "(the console discovers it automatically), then retry"
            )
        return configured

    def _connect(self) -> socket.socket:
        sock = socket.create_connection(
            (self._boat_host(), self._cfg.file_port), timeout=_TRANSFER_TIMEOUT_S
        )
        sock.settimeout(_TRANSFER_TIMEOUT_S)
        return sock

    def _read_response(self, sock: socket.socket) -> proto.FileResponse:
        """Read one newline-terminated control line.

        Reads one byte at a time on purpose. A chunked read can pull the tail
        of the *next* response into the buffer alongside this one, and
        throwing those bytes away loses it — which then shows up as a
        protocol desync on the following request. The lines are a few hundred
        bytes and there is one per request, so the cost is irrelevant next to
        a desynced file channel.
        """
        buf = bytearray()
        while len(buf) <= proto.MAX_FILE_LINE_BYTES:
            chunk = sock.recv(1)
            if not chunk:
                if not buf:
                    raise TransferError(
                        "the boat closed the connection without replying"
                    )
                raise TransferError("the boat sent an unterminated control line")
            if chunk == b"\n":
                return proto.parse_file_response(bytes(buf))
            buf.extend(chunk)
        raise TransferError("the boat sent an over-long control line")

    def list_remote(self) -> bool:
        """Ask the boat what mission files it holds. Non-blocking."""
        self._thread = threading.Thread(
            target=self._list_worker, name="gs-mission-list", daemon=True
        )
        self._thread.start()
        return True

    def _list_worker(self) -> None:
        try:
            with self._connect() as sock:
                sock.sendall(
                    proto.encode_file_request_line(
                        proto.FileRequest(op=proto.FileOp.LIST)
                    )
                )
                resp = self._read_response(sock)
            if resp.status == "ERR":
                raise TransferError(resp.message)
            if resp.status != "LIST":
                raise TransferError(f"expected LIST, got {resp.status!r}")
            with self._lock:
                self._remote_files = list(resp.entries)
            self._events.info(
                "mission",
                f"the boat holds {len(resp.entries)} mission file(s): "
                + (", ".join(n for n, _ in resp.entries[:8]) or "none"),
            )
        except (TransferError, OSError, proto.ProtocolError) as exc:
            self._events.warn("mission", f"could not list the boat's files: {exc}")
            with self._lock:
                self._remote_files = []

    def delete_remote(self, filename: str) -> bool:
        """Delete a file on the boat. Non-blocking."""
        if not proto.is_safe_filename(filename):
            self._events.fail("mission", f"refusing to delete {filename!r}: bad name")
            return False
        self._thread = threading.Thread(
            target=self._delete_worker,
            args=(filename,),
            name="gs-mission-delete",
            daemon=True,
        )
        self._thread.start()
        return True

    def download(self, filename: str, callback: Any = None) -> bool:
        """Fetch a generated file (the boat's planned KML) on a worker thread.

        ``callback(path)`` runs only after the bytes have been received,
        length-checked and SHA-256 verified. A failed download leaves no
        partial file behind. Non-blocking; False means the request was
        rejected before a thread was started.
        """
        if not proto.is_safe_filename(filename):
            self._events.fail(
                "mission", f"refusing to download {filename!r}: bad name"
            )
            return False
        if self._download_thread is not None and self._download_thread.is_alive():
            return False
        self._download_thread = threading.Thread(
            target=self._download_worker,
            args=(filename, callback),
            name="gs-mission-download",
            daemon=True,
        )
        self._download_thread.start()
        return True

    def _download_worker(self, filename: str, callback: Any) -> None:
        dest = self._dir / filename
        tmp = dest.with_name(f".{filename}.part")
        try:
            with self._connect() as sock:
                sock.sendall(
                    proto.encode_file_request_line(
                        proto.FileRequest(op=proto.FileOp.GET, filename=filename)
                    )
                )
                resp = self._read_response(sock)
                if resp.status == "ERR":
                    raise TransferError(resp.message)
                if resp.status != "DATA":
                    raise TransferError(f"expected DATA, got {resp.status!r}")
                if resp.size <= 0:
                    raise TransferError("the boat sent an empty file")
                if resp.size > MAX_MISSION_BYTES:
                    raise TransferError(
                        f"{filename} is {resp.size / 1e6:.1f} MB — over the limit"
                    )
                data = _recv_exact(sock, resp.size)
            if resp.sha256 and hashlib.sha256(data).hexdigest() != resp.sha256:
                raise TransferError("SHA-256 mismatch on download")
            tmp.write_bytes(data)
            if dest.exists():
                dest.unlink()
            tmp.replace(dest)
        except (TransferError, OSError, proto.ProtocolError) as exc:
            tmp.unlink(missing_ok=True)
            self._events.warn("mission", f"could not download {filename}: {exc}")
            return
        self._events.ok(
            "mission", f"downloaded the boat's plan {filename} ({len(data)} bytes)"
        )
        if callback is not None:
            try:
                callback(dest)
            except Exception as exc:  # noqa: BLE001 — a callback must not kill the worker
                self._events.warn(
                    "mission", f"could not read the downloaded plan: {exc}"
                )

    def _delete_worker(self, filename: str) -> None:
        try:
            with self._connect() as sock:
                sock.sendall(
                    proto.encode_file_request_line(
                        proto.FileRequest(op=proto.FileOp.DELETE, filename=filename)
                    )
                )
                resp = self._read_response(sock)
            if resp.status == "ERR":
                raise TransferError(resp.message)
            self._events.ok("mission", f"deleted {filename} on the boat")
            self.list_remote()
        except (TransferError, OSError, proto.ProtocolError) as exc:
            self._events.fail("mission", f"could not delete {filename}: {exc}")

    # ------------------------------------------------------------------ #
    # State
    # ------------------------------------------------------------------ #
    def on_change(self, callback: Any) -> None:
        self._on_change.append(callback)

    @property
    def state(self) -> TransferState:
        with self._lock:
            return self._state

    def progress(self) -> tuple[TransferState, str, int, int, str]:
        with self._lock:
            return (
                self._state,
                self._current or "-",
                self._sent,
                self._total,
                self._detail,
            )

    def uploaded(self) -> list[MissionFile]:
        with self._lock:
            return list(self._uploaded)

    def remote_files(self) -> list[tuple[str, int]]:
        with self._lock:
            return list(self._remote_files)

    def reset(self) -> None:
        with self._lock:
            if self._state in (
                TransferState.VALIDATING,
                TransferState.UPLOADING,
                TransferState.VERIFYING,
            ):
                return
            self._state = TransferState.IDLE
            self._current = None
            self._sent = 0
            self._total = 0
            self._detail = ""
            self._result = None


class TransferError(RuntimeError):
    """A file transfer failed in a way the operator should see."""


class TransferCancelled(TransferError):
    """The operator cancelled the transfer."""


# ---------------------------------------------------------------------- #
# Minimal KML inspection
# ---------------------------------------------------------------------- #
def _recv_exact(sock: socket.socket, size: int) -> bytes:
    """Read exactly ``size`` bytes or raise a transfer error."""
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(min(65536, size - len(chunks)))
        if not chunk:
            raise TransferError(
                f"the boat closed the connection after {len(chunks)} of {size} bytes"
            )
        chunks.extend(chunk)
    return bytes(chunks)


def _coords_in(block: str) -> list[tuple[float, float]]:
    """Parse ``lon,lat[,alt]`` tokens from one KML geometry block."""
    out: list[tuple[float, float]] = []
    for match in re.finditer(
        r"<coordinates[^>]*>(.*?)</coordinates>", block, re.IGNORECASE | re.DOTALL
    ):
        for token in match.group(1).split():
            parts = token.split(",")
            if len(parts) < 2:
                continue
            try:
                lon, lat = float(parts[0]), float(parts[1])
            except ValueError:
                continue
            if -180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0:
                out.append((lat, lon))
    return out


def extract_plan_geometry(
    text: str,
) -> tuple[list[tuple[float, float]], list[tuple[float, float]], list[tuple[float, float]]]:
    """Split a planned-mission KML into boundary, track and waypoints.

    Returns ``(boundary, track, waypoints)`` as ``(lat, lon)`` lists. The
    boat writes exactly one Polygon (the survey area), one LineString (the
    lawnmower path) and one Point placemark per waypoint, so this is a
    structural split rather than a full generic KML parser.
    """
    polygon_blocks = re.findall(
        r"<Polygon\b.*?</Polygon>", text, re.IGNORECASE | re.DOTALL
    )
    line_blocks = re.findall(
        r"<LineString\b.*?</LineString>", text, re.IGNORECASE | re.DOTALL
    )
    point_blocks = re.findall(
        r"<Point\b.*?</Point>", text, re.IGNORECASE | re.DOTALL
    )
    boundary = _coords_in(polygon_blocks[0]) if polygon_blocks else []
    track = _coords_in(line_blocks[0]) if line_blocks else []
    waypoints = [p for block in point_blocks for p in _coords_in(block)]
    return boundary, track, waypoints


def _extract_coordinates(text: str) -> list[tuple[float, float]]:
    """Pull (lon, lat) pairs out of a KML without an XML dependency.

    Regex rather than ElementTree on purpose: this is a pre-flight sanity
    check, not a parser. The boat does the authoritative parse with a real
    XML parser, and it rejects anything malformed.     False positives here only
    mean the console wastes a round trip.
    """
    out: list[tuple[float, float]] = []

    for match in re.finditer(
        r"<coordinates[^>]*>(.*?)</coordinates>", text, re.IGNORECASE | re.DOTALL
    ):
        for token in match.group(1).split():
            parts = token.split(",")
            if len(parts) < 2:
                continue
            try:
                lon, lat = float(parts[0]), float(parts[1])
            except ValueError:
                continue
            if -180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0:
                out.append((lon, lat))
    return out


def _plan_estimate(coords: list[tuple[float, float]]) -> tuple[int, int]:
    """Return ``(survey_lines, waypoints)`` for a boundary.

    Mirrors the boat's intent — a lawnmower pass with N lines at the
    configured spacing — without duplicating the planner. The operator sees
    the real numbers in the boat's LOAD_MISSION reply; this only has to catch
    the obviously-too-small cases before a round trip.

    The line count is the meaningful one. A padded waypoint total bottoms out
    at 4 for *any* input, so a waypoint threshold alone can never reject the
    degenerate case — a boundary smaller than one line spacing still scores
    enough waypoints to look plausible.
    """
    if len(coords) < 3:
        return 0, 0
    lons = [c[0] for c in coords]
    lats = [c[1] for c in coords]
    mid_lat = mean(lats)
    width_m = (max(lons) - min(lons)) * 111_320.0 * math.cos(math.radians(mid_lat))
    height_m = (max(lats) - min(lats)) * 110_540.0
    # 12 m is the project's default line spacing; see config/mission.yaml.
    spacing_m = 12.0
    extent_m = max(width_m, height_m)
    lines = int(extent_m // spacing_m)
    return lines, max(0, lines) * 2 + 2


def _estimate_waypoints(coords: list[tuple[float, float]]) -> int:
    """Waypoint count only. See :func:`_plan_estimate`."""
    return _plan_estimate(coords)[1]


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


__all__ = [
    "MAX_MISSION_BYTES",
    "MIN_PLANNED_WAYPOINTS",
    "MissionFile",
    "MissionStore",
    "TransferCancelled",
    "TransferError",
    "TransferState",
    "extract_plan_geometry",
]
