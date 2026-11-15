"""Camera frame reassembly for the console.

The boat sends each JPEG split into fixed-size UDP datagrams carrying the
shared binary header from :mod:`gslink.protocol`. Over a real RF link a
fragment is going to be dropped sometimes, so the rule is deliberately
blunt: **a frame with any fragment missing is dropped whole.** A
partially-decoded image is worse than a stutter — it looks like a sensor
fault, not a radio fault, and that sends the operator hunting the wrong bug.

So no inter-fragment buffering, no NACKs, no retransmit. The boat simply
keeps sending at its configured rate; the operator sees a live image, and a
degraded one only if the link genuinely cannot carry it.

Integrity comes from two things, not a checksum: every frame declares its
fragment count, so a lossy frame can never be *completed* from a mix of two
different frames; and the reassembled JPEG is handed to a real decoder,
which rejects corrupted bytes. There is no CRC in the wire format, so a
frame that loses a fragment in transit and later gains a stray duplicate is
prevented by the ``index in pending.chunks`` check below.
"""

from __future__ import annotations

import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from gs.config import GSConfig
from gs.events import EventLog
from gslink import protocol as proto

#: Re-exported so tests and callers need not import the protocol directly.
HEADER_BYTES = proto.VIDEO_HEADER_SIZE
MAGIC = proto.VIDEO_MAGIC

#: How many half-built frames to hold before assuming the link is mangled
#: and dropping the oldest. A boat streaming at 5-15 fps only ever has one
#: frame in flight, so 8 is generous.
MAX_PENDING_FRAMES = 8

#: Rolling window of per-frame outcomes used to judge link health. Long enough
#: to be stable at the boat's slowest configured fps, short enough that
#: fixing the problem is reflected within a few seconds.
HEALTH_WINDOW = 40

#: Outcomes needed before the ratio is allowed to declare the link lossy.
#: Below this, one lost frame on an otherwise perfect link would read STALE.
HEALTH_MIN_SAMPLES = 4


class VideoState(str, Enum):
    DISABLED = "DISABLED"
    WAITING = "WAITING"
    LIVE = "LIVE"
    STALE = "STALE"
    """The boat is sending but the frames are not completing — usually loss."""


@dataclass
class _Pending:
    """A frame under assembly."""

    chunks: dict[int, bytes]
    total: int
    started_at: float


class VideoReceiver:
    """Receives fragmented JPEG frames and hands out complete images.

    Decoding is delegated to a caller-supplied decoder so this module has
    no image-library dependency; ``main.py`` injects a Pillow-backed
    decoder and tests inject a trivial fake.
    """

    def __init__(
        self,
        config: GSConfig,
        events: EventLog | None = None,
        decode: Callable[[bytes], Any] | None = None,
        now_fn: Callable[[], float] | None = None,
    ):
        self._cfg = config
        self._events = events or EventLog()
        self._decode = decode
        self._now = now_fn or time.monotonic

        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False

        self._lock = threading.Lock()
        self._pending: dict[int, _Pending] = {}
        self._last_frame_at: float | None = None
        self._last_image: Any = None
        self._last_jpeg_size = 0
        self._frame_seq = 0
        self._bytes_rx = 0
        self._frames_ok = 0
        self._frames_dropped = 0
        self._fragments_rx = 0
        self._bad_packets = 0
        self._frame_interval_ms = 0.0
        self._last_interval_ms = 0.0
        self._last_discard_log = 0.0
        self._recent: deque[bool] = deque(maxlen=HEALTH_WINDOW)
        self._state = (
            VideoState.WAITING if config.video_enabled else VideoState.DISABLED
        )

        #: ``(image, meta) -> None``; runs on the video thread. The UI must
        #: marshal to its own thread (Tkinter is not thread-safe).
        self._on_frame: list[Callable[[Any, dict[str, Any]], None]] = []

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._started or not self._cfg.video_enabled:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self._cfg.bind_ip, self._cfg.video_port))
        except OSError as exc:
            sock.close()
            self._events.fail(
                "video",
                f"cannot bind UDP {self._cfg.bind_ip}:{self._cfg.video_port} "
                f"({exc}) — video is off but the rest of the console is up",
            )
            self._state = VideoState.DISABLED
            return
        sock.settimeout(self._tick_s())
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="gs-video-rx", daemon=True
        )
        self._thread.start()
        self._started = True
        self._events.info(
            "video", f"listening for camera on UDP {self._cfg.video_port}"
        )

    def _tick_s(self) -> float:
        """Idle poll interval for the receive loop.

        Tied to ``video_startial_s`` so a half-built frame is reaped close to
        its own deadline. With a fixed timeout the effective reap latency was
        ``timeout + video_startial_s``, which quietly ignored the setting.
        """
        return max(0.02, min(0.4, self._cfg.video_startial_s / 4.0))

    def stop(self) -> None:
        if not self._started:
            return
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._sock = None
        self._thread = None
        self._started = False
        self._events.info("video", "camera receiver stopped")

    def on_frame(self, callback: Callable[[Any, dict[str, Any]], None]) -> None:
        self._on_frame.append(callback)

    def set_decoder(self, decode: Callable[[bytes], Any] | None) -> None:
        """Install (or clear) the JPEG decoder.

        Injected rather than imported so this module has no image-library
        dependency: ``main.py`` passes a Pillow decoder, tests pass a fake,
        and a Pi without Pillow still runs the console.
        """
        self._decode = decode

    # ------------------------------------------------------------------ #
    # Receive
    # ------------------------------------------------------------------ #
    def _loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        while not self._stop.is_set():
            try:
                raw, _addr = sock.recvfrom(65535)
            except TimeoutError:
                self._check_stale()
                continue
            except OSError:
                break
            try:
                self._ingest(raw)
            except Exception as exc:  # noqa: BLE001 — never die on one packet
                self._bad_packets += 1
                self._events.warn("video", f"dropped a malformed fragment: {exc}")
        self._events.info("video", "camera receive loop exited")

    def _ingest(self, raw: bytes) -> None:
        # Framing is parsed by the shared protocol, never re-implemented
        # here: two copies of a binary header is two chances to disagree.
        frag = proto.decode_video_fragment(raw)
        frame_id = frag.frame_id
        index = frag.index
        total = frag.count
        payload = frag.payload

        now = self._now()
        self._fragments_rx += 1
        self._bytes_rx += len(raw)

        with self._lock:
            self._expire_partials_locked(now)
            pending = self._pending.get(frame_id)
            if pending is None:
                if len(self._pending) >= MAX_PENDING_FRAMES:
                    # Holding 8 distinct half-built frames means the link is
                    # mangled beyond recovery. Drop the oldest so the newest
                    # has a chance; the console will resync within a second.
                    oldest = min(
                        self._pending, key=lambda k: self._pending[k].started_at
                    )
                    self._discard_locked(oldest, now, "superseded")
                pending = _Pending(chunks={}, total=total, started_at=now)
                self._pending[frame_id] = pending
            elif pending.total != total:
                # Same frame id, different declared length: one of the two
                # headers is corrupt. Mixing them would build a plausible-
                # looking image out of two different frames.
                self._discard_locked(frame_id, now, "fragment count disagreed")
                return
            if index in pending.chunks:
                return  # duplicate fragment; the frame is already broken
            pending.chunks[index] = payload

            if len(pending.chunks) < pending.total:
                return

            # Complete. Assemble outside the lock on the next line so the
            # socket is not blocked by a memcpy.
            self._pending.pop(frame_id, None)

        jpeg = b"".join(pending.chunks[i] for i in range(pending.total))

        image: Any = None
        if self._decode is not None:
            try:
                image = self._decode(jpeg)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._frames_dropped += 1
                    self._record_outcome_locked(False)
                    self._evaluate_state_locked()
                self._events.warn(
                    "video",
                    f"frame {frame_id} assembled but would not decode "
                    f"({exc}) — a fragment was likely corrupted in transit; "
                    f"dropped",
                )
                return

        meta = {
            "frame_id": frame_id,
            "bytes": len(jpeg),
            "fragments": pending.total,
            "assemble_ms": (now - pending.started_at) * 1000.0,
        }
        with self._lock:
            if self._last_frame_at is not None:
                self._last_interval_ms = (now - self._last_frame_at) * 1000.0
                # Smoothing keeps the FPS readout steady when a frame drops.
                if self._frame_interval_ms <= 0:
                    self._frame_interval_ms = self._last_interval_ms
                else:
                    self._frame_interval_ms = 0.7 * self._frame_interval_ms + 0.3 * (
                        self._last_interval_ms
                    )
            self._last_frame_at = now
            self._last_image = image
            self._last_jpeg_size = len(jpeg)
            self._frames_ok += 1
            self._frame_seq += 1
            self._record_outcome_locked(True)
            self._evaluate_state_locked()
        for cb in list(self._on_frame):
            try:
                cb(image, meta)
            except Exception:  # noqa: BLE001
                pass

    def _discard_locked(self, frame_id: int, now: float, why: str) -> None:
        """Drop an incomplete frame. Caller holds ``self._lock``."""
        pending = self._pending.pop(frame_id, None)
        if pending is None:
            return
        have = len(pending.chunks)
        self._frames_dropped += 1
        self._record_outcome_locked(False)
        # Rate-limited: on a link dropping most frames this would otherwise
        # write a log line per frame, which fills the SD card and buries the
        # event that actually matters.
        if now - self._last_discard_log >= 1.0:
            self._last_discard_log = now
            self._events.warn(
                "video",
                f"dropped frame {frame_id} ({why}) — had {have}/{pending.total} "
                f"fragments after {(now - pending.started_at) * 1000:.0f} ms "
                f"({self._frames_dropped} dropped so far)",
            )

    def _expire_partials_locked(self, now: float) -> None:
        """Drop half-built frames that have waited too long.

        Without this, a frame that lost one fragment is held for the life of
        the process. The console runs for whole surveys, so the pending map
        would grow to ``MAX_PENDING_FRAMES`` and then hold the *oldest*
        arrivals, not the newest.
        """
        stale = [
            frame_id
            for frame_id, pending in self._pending.items()
            if now - pending.started_at > self._cfg.video_startial_s
        ]
        for frame_id in stale:
            self._discard_locked(frame_id, now, "timed out waiting for fragments")

    def _check_stale(self) -> None:
        """Idle-tick housekeeping: expire partials, then re-derive the state."""
        now = self._now()
        with self._lock:
            self._expire_partials_locked(now)
            last = self._last_frame_at
            if last is not None and now - last > self._cfg.video_stale_s:
                if self._state is VideoState.LIVE:
                    self._events.warn(
                        "video",
                        f"no complete frame for {now - last:.1f}s — the boat may "
                        f"have stopped the camera, or the link is dropping fragments",
                    )
                    self._state = VideoState.STALE
            self._evaluate_state_locked()

    def _record_outcome_locked(self, ok: bool) -> None:
        """Append to the rolling health window. Caller holds ``self._lock``."""
        self._recent.append(ok)
        if len(self._recent) > HEALTH_WINDOW:
            self._recent.popleft()

    def _evaluate_state_locked(self) -> None:
        """Derive LIVE/STALE from recent loss and frame age.

        The health window is rolling, not cumulative. A cumulative ratio
        cannot recover: once the link has lost 25% of a long survey it reads
        STALE for the rest of the day even after the antenna is moved. What
        the operator needs to see is whether the link is lossy *now*.

        Evaluated on every frame and on every idle tick, and it must not
        require successful frames first — if nothing is completing at all, the
        loss ratio is the only signal there is. Caller holds ``self._lock``.
        """
        if not self._cfg.video_enabled:
            return
        now = self._now()
        last = self._last_frame_at
        fresh = last is not None and now - last <= self._cfg.video_stale_s

        window = self._recent
        dropped = window.count(False)
        attempts = len(window)
        if attempts >= HEALTH_MIN_SAMPLES and dropped * 4 > attempts - dropped:
            if self._state is not VideoState.STALE:
                self._state = VideoState.STALE
                self._events.warn(
                    "video",
                    f"{dropped} of the last {attempts} frames dropped — the "
                    f"link is losing fragments. Lower the boat's video fps or "
                    f"payload size, or accept a stuttering image.",
                )
        elif fresh and self._state is not VideoState.LIVE:
            self._state = VideoState.LIVE

    # ------------------------------------------------------------------ #
    # Accessors
    # ------------------------------------------------------------------ #
    @property
    def state(self) -> VideoState:
        return self._state

    @property
    def last_image(self) -> Any:
        with self._lock:
            return self._last_image

    def age_s(self) -> float:
        with self._lock:
            if self._last_frame_at is None:
                return float("inf")
            return self._now() - self._last_frame_at

    def stats(self) -> dict[str, Any]:
        with self._lock:
            attempt_ratio = (
                self._frames_ok / (self._frames_ok + self._frames_dropped)
                if (self._frames_ok + self._frames_dropped)
                else -1.0
            )
            return {
                "state": self._state.value,
                "frames_ok": self._frames_ok,
                "frames_dropped": self._frames_dropped,
                "frame_success_ratio": round(attempt_ratio, 3),
                "window_loss_pct": (
                    round(100.0 * self._recent.count(False) / len(self._recent), 1)
                    if self._recent
                    else -1.0
                ),
                "fragments_rx": self._fragments_rx,
                "bytes_rx": self._bytes_rx,
                "bad_packets": self._bad_packets,
                "pending_frames": len(self._pending),
                "fps": (
                    round(1000.0 / self._frame_interval_ms, 1)
                    if self._frame_interval_ms > 0
                    else 0.0
                ),
                "last_interval_ms": round(self._last_interval_ms, 1),
                "jpeg_bytes": self._last_jpeg_size,
            }


__all__ = ["HEADER_BYTES", "MAGIC", "VideoReceiver", "VideoState"]
