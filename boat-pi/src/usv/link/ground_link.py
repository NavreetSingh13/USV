"""Boat-side radio link to the ground station.

Owns four concurrent services plus one monitor, each on its own thread so
nothing here can ever stall the 10 Hz control loop:

===========================  =================================================
Thread                       Job
===========================  =================================================
``usv-link-telemetry``       Push the display-state snapshot to the ground at
                             ``telemetry_rate_hz``.
``usv-link-rx``              Receive commands, dispatch them, send ACKs.
``usv-link-file``            TCP server: accept uploaded boundary KMLs, list
                             and serve them back.
``usv-link-video``           Pull the newest camera frame and blast it as
                             fragmented JPEG datagrams.
``usv-link-monitor``         Evaluate :class:`LinkWatchdog` at 1 Hz and fire
                             the loss action exactly once per degradation.
===========================  =================================================

Concurrency rules honoured here
-------------------------------
* The command handler runs on the RX thread and is called through a lock,
  so a slow handler delays only commands, never telemetry.
* The monitor never blocks: it enqueues the loss action and returns.
* ``thrusters.stop()`` is deliberately *not* called from these threads. The
  application's control queue is the only path to the executor, and the
  executor is only ever touched from the mission thread. Propulsion is
  stopped by the mission loop, which runs at 10 Hz.
* Every counter is plain-int and only ever incremented by one thread, so
  telemetry snapshots are consistent without a lock.
"""

from __future__ import annotations

import hashlib
import socket
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from usv.camera import CameraManager
from usv.config import LinkConfig, VideoStreamConfig
from usv.exceptions import USVError
from usv.link import protocol as proto
from usv.logging import StructuredLogger
from usv.safety.link_watchdog import LinkAssessment, LinkState, LinkWatchdog, LossAction

#: A command handler gets this long to run before the dispatcher gives up on
#: it, replies ERROR, and moves on to the next command. A Python thread
#: cannot be killed, so the wedged handler is abandoned rather than joined —
#: but the boat is never left without a command pump, which is what a
#: blocked RX thread would mean. Handlers are written to be non-blocking
#: (they queue work), so hitting this is a bug, not a normal path.
HANDLER_TIMEOUT_S = 5.0

#: Bound on the command backlog. A console that retransmits faster than the
#: boat can drain must not grow an unbounded queue in RAM.
_COMMAND_QUEUE_MAX = 64

#: A command's reply is cached for this long so a retransmit is answered
#: from the cache instead of being re-executed. Must exceed the console's
#: worst-case retransmit window (ack_timeout * ack_retries) comfortably.
DEDUP_RETENTION_S = 30.0

#: Upper bound on the dedup cache. 64 commands is far more than a console
#: can have in flight, and the cache is pruned by age anyway.
DEDUP_CACHE_MAX = 64

#: RX socket buffer. 256 KiB absorbs a burst of video-less telemetry plus
#: retransmitted commands during an RF fade without dropping.
_SOCK_RCVBUF = 262_144


@dataclass
class CommandResult:
    """What the application says about a received command."""

    ok: bool
    detail: str = ""
    status: proto.AckStatus | None = None

    @classmethod
    def ok_result(cls, detail: str = "") -> CommandResult:
        return cls(True, detail, proto.AckStatus.OK)

    @classmethod
    def rejected(cls, detail: str) -> CommandResult:
        return cls(False, detail, proto.AckStatus.REJECTED)

    @classmethod
    def error(cls, detail: str) -> CommandResult:
        return cls(False, detail, proto.AckStatus.ERROR)

    @classmethod
    def busy(cls, detail: str) -> CommandResult:
        return cls(False, detail, proto.AckStatus.BUSY)


@dataclass
class _DedupEntry:
    """A command reply held so a retransmit can be answered without re-running."""

    command: proto.Command
    result: CommandResult
    at: float


#: ``(command, args) -> CommandResult``
CommandHandler = Callable[[proto.Command, dict[str, Any]], CommandResult]
#: ``(reason) -> None``; invoked once when the link is declared lost.
LossActionHandler = Callable[[LossAction, str], None]


@dataclass
class LinkCounters:
    """Plain, monotonic, single-writer counters for telemetry."""

    telemetry_sent: int = 0
    telemetry_errors: int = 0
    commands_rx: int = 0
    commands_acked: int = 0
    commands_rejected: int = 0
    commands_malformed: int = 0
    commands_stale: int = 0
    events_sent: int = 0
    pings_rx: int = 0
    rtt_ms: float = -1.0
    video_frames_sent: int = 0
    video_fragments_sent: int = 0
    video_bytes_sent: int = 0
    video_skipped_no_frame: int = 0
    files_received: int = 0
    file_bytes_received: int = 0
    files_rejected: int = 0
    ground_addr: str = ""


@dataclass
class _FileEntry:
    name: str
    size: int
    sha256: str
    received_at: float


class GroundStationLink:
    """The boat's half of the two-Pi architecture.

    Args:
        config: radio/link + supervision policy.
        video_config: camera stream settings.
        telemetry_provider: returns the display-state dict to transmit. Must
            be cheap and non-blocking — it is called on the telemetry thread.
        command_handler: application-level command dispatch.
        loss_action_handler: called once when the link is lost.
        camera: the boat's camera manager, for the video stream (optional).
        logger: structured logger; a null logger is substituted if omitted.
    """

    def __init__(
        self,
        config: LinkConfig,
        video_config: VideoStreamConfig | None = None,
        *,
        telemetry_provider: Callable[[], dict[str, Any]] | None = None,
        command_handler: CommandHandler | None = None,
        loss_action_handler: LossActionHandler | None = None,
        camera: CameraManager | None = None,
        logger: StructuredLogger | None = None,
        inbound_dir: str | Path | None = None,
        watchdog: LinkWatchdog | None = None,
    ):
        self._cfg = config
        self._vcfg = video_config or VideoStreamConfig()
        self._telemetry_provider = telemetry_provider
        self._command_handler = command_handler
        self._loss_action_handler = loss_action_handler
        self._camera = camera
        self._log = logger or _NullLogger()

        self._inbound = Path(inbound_dir or config.inbound_dir)
        self._inbound.mkdir(parents=True, exist_ok=True)

        self._watchdog = watchdog or LinkWatchdog(
            heartbeat_timeout_s=config.heartbeat_timeout_s,
            link_loss_timeout_s=config.link_loss_timeout_s,
            loss_action=config.loss_action,
            max_unattended_s=config.max_unattended_s,
        )

        self.counters = LinkCounters()
        self._files: dict[str, _FileEntry] = {}
        self._files_lock = threading.Lock()
        self._last_assessment: LinkAssessment | None = None

        self._seq = 0
        self._seq_lock = threading.Lock()
        self._event_queue: list[bytes] = []
        self._event_lock = threading.Lock()

        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._started = False

        self._cmd_sock: socket.socket | None = None
        self._file_sock: socket.socket | None = None
        self._vid_sock: socket.socket | None = None
        self._tel_sock: socket.socket | None = None
        self._vid_bind: tuple[str, int] | None = None

        self._cmdq: deque[tuple[proto.Command, dict[str, Any], int, tuple[str, int]]] = (
            deque()
        )
        self._cmdq_cv = threading.Condition()
        self._dedup: OrderedDict[int, _DedupEntry] = OrderedDict()
        self._dedup_lock = threading.Lock()
        self._last_rx_addr: tuple[str, int] | None = None

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    def start(self) -> None:
        """Bind sockets and start every link thread. Idempotent."""
        if not self._cfg.enabled or self._started:
            return

        bind = (self._cfg.boat_bind_ip or "0.0.0.0")

        self._cmd_sock = self._bind_udp(bind, self._cfg.command_port)
        self._file_sock = self._bind_tcp(bind, self._cfg.file_port)
        self._tel_sock = self._new_udp()
        if self._vcfg.enabled:
            # The video sender is unbound; it only needs a source port. The
            # ground station is told where to listen via config, and the port
            # is echoed in the telemetry snapshot so a misconfigured ground
            # station is diagnosable rather than mysterious.
            self._vid_sock = self._new_udp()
            self._vid_bind = self._vid_sock.getsockname()
        else:
            self._vid_sock = None

        self._stop.clear()
        self._started = True
        self._spawn("usv-link-rx", self._rx_loop)
        self._spawn("usv-link-cmd", self._command_loop)
        if self._telemetry_provider is not None:
            self._spawn("usv-link-telemetry", self._telemetry_loop)
        self._spawn("usv-link-file", self._file_loop)
        if self._vid_sock is not None and self._camera is not None:
            self._spawn("usv-link-video", self._video_loop)
        self._spawn("usv-link-monitor", self._monitor_loop)

        self._log.info(
            "link",
            "ground station link started",
            ground_host=self._cfg.ground_host,
            telemetry_port=self._cfg.telemetry_port,
            command_port=self._cfg.command_port,
            file_port=self._cfg.file_port,
            video="on" if self._vid_sock is not None else "off",
            loss_action=self._cfg.loss_action,
            require_link_before_arm=self._cfg.require_link_before_arm,
        )
        if str(self._cfg.ground_host).strip().lower() in ("", "auto", "broadcast"):
            where = "discovering the ground station on the LAN"
        else:
            where = f"supervising station expected at {self._cfg.ground_host}"
        self.emit_event(proto.EventLevel.INFO, "link", f"Link up: {where}")

    def stop(self) -> None:
        """Stop all threads and release sockets. Idempotent and safe from
        any thread; called from both the mission thread and signal paths."""
        if not self._started:
            return
        self._stop.set()
        for sock in (self._cmd_sock, self._file_sock, self._vid_sock, self._tel_sock):
            if sock is None:
                continue
            try:
                sock.close()
            except OSError:
                pass
        # Nudge the blocking accept()/recvfrom() calls so threads unwind fast.
        for t in self._threads:
            t.join(timeout=3.0)
        self._threads.clear()
        self._cmd_sock = None
        self._file_sock = None
        self._vid_sock = None
        self._tel_sock = None
        self._vid_bind = None
        self._started = False
        self._log.info(
            "link",
            "ground station link stopped",
            telemetry_sent=self.counters.telemetry_sent,
            commands_rx=self.counters.commands_rx,
            video_frames=self.counters.video_frames_sent,
        )

    def _spawn(self, name: str, target: Callable[[], None]) -> None:
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        self._threads.append(t)

    def _bind_udp(self, host: str, port: int) -> socket.socket:
        s = self._new_udp()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, _SOCK_RCVBUF)
        except OSError:
            pass
        try:
            s.bind((host, port))
        except OSError as exc:
            s.close()
            raise USVError(
                f"link: cannot bind UDP command port {host}:{port} ({exc}). "
                f"Another boat process may already be running."
            ) from exc
        s.settimeout(0.5)
        return s

    def _bind_tcp(self, host: str, port: int) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError as exc:
            s.close()
            raise USVError(
                f"link: cannot bind TCP file port {host}:{port} ({exc}). "
                f"Another boat process may already be running."
            ) from exc
        s.listen(4)
        s.settimeout(0.5)
        return s

    @staticmethod
    def _new_udp() -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Windows turns a stale ICMP port-unreachable into WSAECONNRESET on
        # the next recvfrom. A telemetry burst sent before the console is
        # listening must not kill the command receiver. Linux does not need
        # this and reports AttributeError, which is expected.
        try:
            sock.ioctl(socket.SIO_UDP_CONNRESET, False)  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass
        try:
            # Needed while ``ground_host: auto`` has not learned the console's
            # address yet; the discovery beacon is a broadcast.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        return sock

    # ------------------------------------------------------------------ #
    # Sequence numbers
    # ------------------------------------------------------------------ #
    def next_seq(self) -> int:
        with self._seq_lock:
            self._seq = (self._seq + 1) & 0x7FFFFFFF
            return self._seq

    # ------------------------------------------------------------------ #
    # Telemetry TX
    # ------------------------------------------------------------------ #
    def _ground_addr(self, port: int) -> tuple[str, int]:
        """Where to send telemetry/events right now.

        With ``ground_host: auto`` the boat answers whichever station last
        sent a valid packet. Until one does, it broadcasts, which is enough
        for a console that is pinging to discover it — the two ends find each
        other without either IP being written down.
        """
        host = str(self._cfg.ground_host).strip()
        if host.lower() in ("", "auto", "broadcast"):
            if self._last_rx_addr is not None:
                return (self._last_rx_addr[0], port)
            return ("255.255.255.255", port)
        return (host, port)

    def send_telemetry(self, payload: dict[str, Any] | None = None) -> bool:
        """Send one telemetry packet immediately. Returns True on success.

        Public so the application can force a packet after a state change
        (``REQUEST_STATUS``) instead of waiting for the next tick.
        """
        if self._tel_sock is None:
            return False
        data = payload if payload is not None else self._build_telemetry()
        env = proto.make_telemetry(data, seq=self.next_seq())
        return self._send_json(env, self._ground_addr(self._cfg.telemetry_port))

    def _send_json(
        self, env: dict[str, Any], addr: tuple[str, int]
    ) -> bool:
        if self._tel_sock is None:
            return False
        try:
            raw = proto.encode(env)
        except proto.ProtocolError as exc:
            self._log.error("link", "dropped unencodable envelope", error=str(exc))
            return False
        try:
            self._tel_sock.sendto(raw, addr)
        except OSError as exc:
            self.counters.telemetry_errors += 1
            self._log.warning("link", "telemetry send failed", error=str(exc))
            return False
        self.counters.ground_addr = f"{addr[0]}:{addr[1]}"
        return True

    def _build_telemetry(self) -> dict[str, Any]:
        """Telemetry payload = application snapshot + comms block.

        The comms block is appended under ``comms`` so the ground station
        can render link health without a second message type, and so the
        snapshot stays a flat merge of ``MissionDisplayState`` fields.
        """
        data: dict[str, Any] = {}
        provider = self._telemetry_provider
        if provider is not None:
            try:
                data.update(provider())
            except Exception as exc:  # noqa: BLE001 — a broken provider must not kill TX
                self._log.error(
                    "link", "telemetry provider raised", error=str(exc)
                )
        data["comms"] = self.snapshot()
        return data

    def _telemetry_loop(self) -> None:
        next_at = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_at:
                if self.send_telemetry():
                    self.counters.telemetry_sent += 1
                self._flush_events()
                next_at = now + self._telemetry_interval()
            self._stop.wait(min(0.05, max(0.0, next_at - time.monotonic())))

    def _telemetry_interval(self) -> float:
        return 1.0 / max(0.2, self._cfg.telemetry_rate_hz)

    def set_telemetry_rate(self, rate_hz: float) -> None:
        """Change the transmit rate at runtime (bound to the config object).

        The telemetry thread re-reads the interval every tick, so this takes
        effect on the next packet without a restart. Clamped to a sane band:
        faster than 20 Hz only wastes HaLow airtime that video needs.
        """
        if not 0.5 <= rate_hz <= 20.0:
            raise ValueError("telemetry_rate_hz must be between 0.5 and 20 Hz")
        self._cfg.telemetry_rate_hz = float(rate_hz)
        self._log.info("link", "telemetry rate changed", rate_hz=rate_hz)

    # ------------------------------------------------------------------ #
    # Events
    # ------------------------------------------------------------------ #
    def emit_event(
        self,
        level: proto.EventLevel | str,
        subsystem: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Queue an event for the ground station's log.

        Queued rather than sent inline because event emission happens on
        the mission thread, which must not touch sockets.
        """
        env = proto.make_event(level, subsystem, message, data, seq=self.next_seq())
        try:
            raw = proto.encode(env)
        except proto.ProtocolError:
            return
        with self._event_lock:
            # Bound the queue: a storm of events must not grow unbounded.
            if len(self._event_queue) >= 200:
                self._event_queue.pop(0)
            self._event_queue.append(raw)

    def _flush_events(self) -> None:
        with self._event_lock:
            if not self._event_queue:
                return
            pending, self._event_queue = self._event_queue, []
        addr = self._ground_addr(self._cfg.telemetry_port)
        for raw in pending:
            if self._tel_sock is None:
                break
            try:
                self._tel_sock.sendto(raw, addr)
                self.counters.events_sent += 1
            except OSError:
                break

    # ------------------------------------------------------------------ #
    # Command RX
    # ------------------------------------------------------------------ #
    def _rx_loop(self) -> None:
        sock = self._cmd_sock
        if sock is None:
            return
        while not self._stop.is_set():
            try:
                raw, addr = sock.recvfrom(65535)
            except TimeoutError:
                continue
            except ConnectionResetError:
                # Transient ICMP error (typically the console is not up
                # yet). It does not mean the command socket is broken.
                continue
            except OSError as exc:
                if self._stop.is_set():
                    break
                self._log.warning("link", "command receive error", detail=str(exc))
                time.sleep(0.05)
                continue
            self._handle_datagram(raw, addr)
        self._log.info("link", "command receive loop exited")

    def _handle_datagram(self, raw: bytes, addr: tuple[str, int]) -> None:
        try:
            env = proto.decode(raw)
        except proto.ProtocolError as exc:
            self.counters.commands_malformed += 1
            self._log.warning(
                "link", "malformed command datagram", error=str(exc), peer=f"{addr[0]}:{addr[1]}"
            )
            return

        self._last_rx_addr = addr
        # Any well-formed message from the ground proves the link is alive.
        # Age and liveness are measured with a monotonic clock, never the
        # peer-supplied `ts`, so a wrong clock cannot fake or mask a fade.
        self._watchdog.note_contact()

        mtype = env["t"]
        if mtype == proto.MsgType.TELEMETRY.value:
            # The ground station is not supposed to send telemetry; ignore
            # it politely rather than treating it as an error.
            return
        if mtype == proto.MsgType.EVENT.value:
            self._log.info(
                "link",
                "operator event",
                event_level=env.get("level"),
                source=env.get("sub"),
                detail=env.get("msg"),
            )
            return
        if mtype != proto.MsgType.COMMAND.value:
            return  # ack/pong from the ground: nothing to do

        self._handle_command(env, addr)

    def _handle_command(self, env: dict[str, Any], addr: tuple[str, int]) -> None:
        """Parse a command datagram and hand it to the dispatcher thread.

        Runs on the RX thread and must stay fast: it only validates, enqueues
        and returns. PING is answered inline because it is the link
        heartbeat and must not queue behind a slow handler.
        """
        self.counters.commands_rx += 1
        command = proto.Command(env["cmd"])
        args = env.get("args") or {}
        seq = int(env.get("seq", 0))

        if command is proto.Command.PING:
            self._handle_ping(env, addr)
            return

        if self._command_handler is None:
            self.counters.commands_rejected += 1
            self._reply(
                seq,
                command,
                CommandResult.rejected("no command handler is installed"),
                addr,
            )
            return

        # A retransmit of a command already answered gets the cached reply.
        # Done before enqueueing so a duplicate can never be dispatched.
        cached = self._cached_ack(seq, command)
        if cached is not None:
            self._log.info(
                "link",
                "duplicate command answered from cache without re-running",
                command=command.value,
                seq=seq,
            )
            self._reply(seq, command, cached, addr)
            return

        with self._cmdq_cv:
            if len(self._cmdq) >= _COMMAND_QUEUE_MAX:
                # Refuse the NEWEST command rather than dropping an older
                # one: ordering matters more than freshness for state
                # transitions, and the console retransmits on no-ACK anyway.
                self.counters.commands_rejected += 1
                self._reply(
                    seq,
                    command,
                    CommandResult.busy(
                        f"command queue full ({_COMMAND_QUEUE_MAX}); retry shortly"
                    ),
                    addr,
                )
                return
            item = (command, dict(args), seq, addr)
            if command is proto.Command.ABORT:
                # Jump the queue. A wedged or slow handler must never be able
                # to delay an emergency stop behind other work.
                self._cmdq.appendleft(item)
            else:
                self._cmdq.append(item)
            self._cmdq_cv.notify()

    def _command_loop(self) -> None:
        """Drain the command queue, one command at a time, with a deadline."""
        while not self._stop.is_set():
            with self._cmdq_cv:
                while not self._cmdq and not self._stop.is_set():
                    self._cmdq_cv.wait(timeout=0.5)
                if self._stop.is_set() and not self._cmdq:
                    break
                command, args, seq, addr = self._cmdq.popleft()
            self._run_one_command(command, args, seq, addr)
        self._log.info("link", "command dispatch loop exited")

    def _run_one_command(
        self,
        command: proto.Command,
        args: dict[str, Any],
        seq: int,
        addr: tuple[str, int],
    ) -> None:
        handler = self._command_handler
        if handler is None:
            self._reply(
                seq, command, CommandResult.rejected("no command handler is installed"), addr
            )
            return

        # A thread cannot be killed, so a timed-out handler is abandoned and
        # its reply sent late from the watchdog rather than blocking the pump.
        result_box: list[CommandResult] = []
        finished = threading.Event()

        def _target() -> None:
            try:
                result_box.append(handler(command, args))
            except Exception as exc:  # noqa: BLE001 — an ACK is always owed
                self._log.error(
                    "link",
                    "command handler raised",
                    command=command.value,
                    error=str(exc),
                )
                result_box.append(CommandResult.error(f"handler error: {exc}"))
            finally:
                finished.set()

        worker = threading.Thread(
            target=_target, name=f"usv-cmd-{command.value}", daemon=True
        )
        worker.start()
        if not finished.wait(HANDLER_TIMEOUT_S):
            self._log.error(
                "link",
                "command handler timed out; abandoning it and moving on",
                command=command.value,
                timeout_s=HANDLER_TIMEOUT_S,
            )
            self.counters.commands_rejected += 1
            self._reply(
                seq,
                command,
                CommandResult.error(
                    f"handler exceeded {HANDLER_TIMEOUT_S:.0f}s and was abandoned; "
                    f"the boat's state for this command is UNKNOWN"
                ),
                addr,
            )
            return

        result = result_box[0] if result_box else CommandResult.error("handler returned nothing")
        self._reply(seq, command, result, addr)

    def _handle_ping(self, env: dict[str, Any], addr: tuple[str, int]) -> None:
        self.counters.pings_rx += 1
        pong = proto.make_pong(
            int(env.get("seq", 0)), float(env.get("ts", 0.0)), seq=self.next_seq()
        )
        # PONGs go to the telemetry port: one socket pair for all boat->ground
        # traffic, so the ground station only binds one inbound port.
        self._send_json(pong, self._ground_addr(self._cfg.telemetry_port))

    def _reply(
        self,
        ack_seq: int,
        command: proto.Command,
        result: CommandResult,
        addr: tuple[str, int] | None = None,
    ) -> None:
        status = result.status or (
            proto.AckStatus.OK if result.ok else proto.AckStatus.REJECTED
        )
        if command is not proto.Command.PING:
            self._remember_ack(ack_seq, command, result)
        env = proto.make_ack(
            ack_seq, command, status, result.detail, seq=self.next_seq()
        )
        if result.ok:
            self.counters.commands_acked += 1
        else:
            self.counters.commands_rejected += 1
        self._send_json(env, addr or self._ground_addr(self._cfg.telemetry_port))

    # ------------------------------------------------------------------ #
    # Command de-duplication
    # ------------------------------------------------------------------ #
    def _remember_ack(
        self, ack_seq: int, command: proto.Command, result: CommandResult
    ) -> None:
        with self._dedup_lock:
            self._dedup[ack_seq] = (_DedupEntry(command, result, time.monotonic()))
            self._prune_dedup_locked()

    def _cached_ack(
        self, ack_seq: int, command: proto.Command
    ) -> CommandResult | None:
        """Return the previously-computed reply for ``ack_seq``, if any.

        The console retransmits every un-ACKed command. Without this, a
        duplicate that arrives late (after the original was handled but its
        ACK was lost) would run the command a second time. Every command in
        this protocol is intended to be idempotent, but "intended" is not a
        safety argument for a second arming attempt — so a retransmit gets
        the cached answer instead of the boat.
        """
        with self._dedup_lock:
            self._prune_dedup_locked()
            entry = self._dedup.get(ack_seq)
            if entry is None:
                return None
            if entry.command is not command:
                # A seq reused for a different command means the console
                # restarted its counter; treat it as new rather than
                # answering with a mismatched status.
                return None
            self.counters.commands_stale += 1
            return entry.result

    def _prune_dedup_locked(self) -> None:
        cutoff = time.monotonic() - DEDUP_RETENTION_S
        stale = [k for k, v in self._dedup.items() if v.at < cutoff]
        for k in stale:
            del self._dedup[k]
        while len(self._dedup) > DEDUP_CACHE_MAX:
            self._dedup.popitem(last=False)

    # ------------------------------------------------------------------ #
    # Video TX
    # ------------------------------------------------------------------ #
    def _video_loop(self) -> None:
        sock = self._vid_sock
        if sock is None:
            return
        addr = self._ground_addr(self._cfg.video_port)
        payload_bytes = max(200, int(self._vcfg.fragment_payload_bytes))
        interval = 1.0 / max(0.5, self._vcfg.fps)
        max_frames = int(self._vcfg.max_frames)
        sent = 0
        next_at = time.monotonic()

        while not self._stop.is_set():
            now = time.monotonic()
            if now < next_at:
                self._stop.wait(min(0.05, next_at - now))
                continue
            next_at = now + interval

            frame = self._next_frame()
            if frame is None:
                self.counters.video_skipped_no_frame += 1
                continue
            jpeg = self._prepare_frame(frame)
            if not jpeg:
                self.counters.video_skipped_no_frame += 1
                continue

            n_frags = proto.fragment_count(len(jpeg), payload_bytes)
            frame_id = self.next_seq()
            ok = True
            for i in range(n_frags):
                chunk = jpeg[i * payload_bytes : (i + 1) * payload_bytes]
                try:
                    datagram = proto.encode_video_fragment(frame_id, i, n_frags, chunk)
                    sock.sendto(datagram, addr)
                except (OSError, proto.ProtocolError) as exc:
                    self._log.warning(
                        "link",
                        "video fragment send failed",
                        frame=frame_id,
                        fragment=i,
                        error=str(exc),
                    )
                    ok = False
                    break
                self.counters.video_fragments_sent += 1
            if ok:
                self.counters.video_frames_sent += 1
                self.counters.video_bytes_sent += len(jpeg)
                sent += 1
                if max_frames and sent >= max_frames:
                    self._log.info("link", "video frame budget reached", frames=sent)
                    return

    def _next_frame(self) -> bytes | None:
        cam = self._camera
        if cam is None:
            return None
        try:
            frame = cam.get_frame()
        except Exception:  # noqa: BLE001 — camera hiccup must not kill the streamer
            return None
        if frame is None or not frame.data:
            return None
        return frame.data

    def _prepare_frame(self, jpeg: bytes) -> bytes:
        """Optionally downscale/re-encode to hit the link budget."""
        if not self._vcfg.reencode:
            return jpeg
        try:
            import io

            from PIL import Image

            img: Any = Image.open(io.BytesIO(jpeg))
            if img.width > self._vcfg.reencode_width:
                ratio = self._vcfg.reencode_width / float(img.width)
                img = img.resize(
                    (self._vcfg.reencode_width, max(1, int(img.height * ratio))),
                    Image.Resampling.BILINEAR,
                )
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=int(self._vcfg.reencode_quality))
            return buf.getvalue()
        except Exception as exc:  # noqa: BLE001 — fall back to the original frame
            self._log.warning("link", "video re-encode failed", error=str(exc))
            return jpeg

    # ------------------------------------------------------------------ #
    # File server (TCP)
    # ------------------------------------------------------------------ #
    def _file_loop(self) -> None:
        srv = self._file_sock
        if srv is None:
            return
        while not self._stop.is_set():
            try:
                conn, addr = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            try:
                conn.settimeout(self._cfg.file_socket_timeout_s)
                self._serve_file_client(conn, addr)
            except (TimeoutError, OSError) as exc:
                self._log.warning(
                    "link", "file client error", peer=f"{addr[0]}:{addr[1]}", error=str(exc)
                )
            except Exception as exc:  # noqa: BLE001 — never kill the file server
                self._log.error("link", "file handler error", error=str(exc))
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
        self._log.info("link", "file server loop exited")

    def _serve_file_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        line = self._read_line(conn)
        if line is None:
            return
        try:
            request = proto.parse_file_request(line)
        except proto.ProtocolError as exc:
            conn.sendall(proto.encode_file_response(
                proto.FileResponse(status="ERR", message=str(exc))
            ) + b"\n")
            self.counters.files_rejected += 1
            return

        peer = f"{addr[0]}:{addr[1]}"
        if request.op is proto.FileOp.PING:
            conn.sendall(b"PONG\n")
            return
        if request.op is proto.FileOp.LIST:
            conn.sendall(
                proto.encode_file_response(
                    proto.FileResponse(status="LIST", entries=self.list_files())
                )
                + b"\n"
            )
            return
        if request.op is proto.FileOp.PUT:
            self._handle_put(conn, request, peer)
            return
        if request.op is proto.FileOp.GET:
            self._handle_get(conn, request, peer)
            return
        if request.op is proto.FileOp.DELETE:
            self._handle_delete(conn, request, peer)
            return
        conn.sendall(proto.encode_file_response(
            proto.FileResponse(status="ERR", message="unsupported operation")
        ) + b"\n")

    def _handle_put(
        self, conn: socket.socket, request: proto.FileRequest, peer: str
    ) -> None:
        if request.size <= 0:
            conn.sendall(proto.encode_file_response(
                proto.FileResponse(status="ERR", message="empty upload rejected")
            ) + b"\n")
            self.counters.files_rejected += 1
            return
        if request.size > self._cfg.max_file_bytes:
            conn.sendall(proto.encode_file_response(
                proto.FileResponse(
                    status="ERR",
                    message=f"file too large ({request.size} > {self._cfg.max_file_bytes})",
                )
            ) + b"\n")
            self.counters.files_rejected += 1
            return

        digest = hashlib.sha256()
        received = 0
        # Write to a temp file, then rename: a half-received upload must
        # never appear under its final name where the loader could find it.
        tmp = self._inbound / f".{request.filename}.part"
        try:
            with open(tmp, "wb") as fh:
                while received < request.size:
                    chunk = conn.recv(min(65536, request.size - received))
                    if not chunk:
                        break
                    fh.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
            if received != request.size:
                raise OSError(
                    f"short upload: got {received} of {request.size} bytes"
                )
            actual = digest.hexdigest()
            if request.sha256 and request.sha256 != "-":
                if actual != request.sha256:
                    raise OSError(
                        f"sha256 mismatch (sent {request.sha256[:12]}…, got {actual[:12]}…)"
                    )
            final = self._inbound / request.filename
            tmp.replace(final)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            conn.sendall(proto.encode_file_response(
                proto.FileResponse(status="ERR", message=str(exc))
            ) + b"\n")
            self.counters.files_rejected += 1
            self._log.warning("link", "file upload rejected", peer=peer, error=str(exc))
            return

        with self._files_lock:
            self._files[request.filename] = _FileEntry(
                name=request.filename, size=received, sha256=actual,
                received_at=time.time(),
            )
        self.counters.files_received += 1
        self.counters.file_bytes_received += received
        conn.sendall(proto.encode_file_response(
            proto.FileResponse(
                status="OK", filename=request.filename, size=received, sha256=actual
            )
        ) + b"\n")
        self._log.info(
            "link",
            "boundary file received",
            filename=request.filename,
            bytes=received,
            peer=peer,
        )
        self.emit_event(
            proto.EventLevel.INFO,
            "mission",
            f"Received boundary file {request.filename} ({received} bytes)",
        )

    def _handle_get(
        self, conn: socket.socket, request: proto.FileRequest, peer: str
    ) -> None:
        path = self._resolve_inbound(request.filename)
        if path is None or not path.is_file():
            conn.sendall(proto.encode_file_response(
                proto.FileResponse(
                    status="ERR", message=f"no such file: {request.filename}"
                )
            ) + b"\n")
            return
        data = path.read_bytes()
        conn.sendall(proto.encode_file_response(
            proto.FileResponse(
                status="DATA",
                filename=request.filename,
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
        ) + b"\n")
        conn.sendall(data)
        self._log.info(
            "link", "file served", filename=request.filename, bytes=len(data), peer=peer
        )

    def _handle_delete(
        self, conn: socket.socket, request: proto.FileRequest, peer: str
    ) -> None:
        path = self._resolve_inbound(request.filename)
        if path is not None and path.is_file():
            path.unlink()
        with self._files_lock:
            self._files.pop(request.filename, None)
        conn.sendall(proto.encode_file_response(
            proto.FileResponse(status="OK", filename=request.filename)
        ) + b"\n")
        self._log.info("link", "file deleted", filename=request.filename, peer=peer)

    def _read_line(self, conn: socket.socket) -> bytes | None:
        buf = bytearray()
        while len(buf) < proto.MAX_FILE_LINE_BYTES:
            chunk = conn.recv(1)
            if not chunk:
                break
            if chunk == b"\n":
                return bytes(buf)
            buf.extend(chunk)
        if not buf:
            return None
        raise proto.ProtocolError("control line too long or unterminated")

    def _resolve_inbound(self, filename: str) -> Path | None:
        """Resolve a filename inside the inbound dir, or None if unsafe.

        ``sanitize_filename`` already rejects separators and ``..``; this
        re-checks containment so a future protocol change cannot turn a
        remote filename into a path outside the sandbox.
        """
        try:
            safe = proto.sanitize_filename(filename)
        except proto.ProtocolError:
            return None
        root = self._inbound.resolve()
        candidate = (root / safe).resolve()
        if candidate.parent != root:
            return None
        return candidate

    def list_files(self) -> tuple[tuple[str, int], ...]:
        with self._files_lock:
            return tuple((e.name, e.size) for e in self._files.values())

    def inbound_path(self, filename: str) -> Path | None:
        """Public accessor used by the application to resolve ``LOAD_MISSION``."""
        return self._resolve_inbound(filename)

    def publish_file(self, filename: str, data: bytes) -> Path | None:
        """Atomically publish a generated file so the ground station can GET it.

        Used for the planned-mission KML: the boat writes it into the same
        inbound directory the file server serves GETs from, so the console can
        download the exact plan the boat is about to execute without opening a
        second protocol path. Returns the path written, or None for an unsafe
        name.
        """
        path = self._resolve_inbound(filename)
        if path is None:
            return None
        tmp = path.with_name(f".{path.name}.part")
        try:
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            self._log.warning(
                "link", "could not publish file", filename=filename, error=str(exc)
            )
            return None
        with self._files_lock:
            self._files[filename] = _FileEntry(
                name=filename,
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                received_at=time.time(),
            )
        self._log.info(
            "link", "file published", filename=filename, bytes=len(data)
        )
        return path

    # ------------------------------------------------------------------ #
    # Link monitor
    # ------------------------------------------------------------------ #
    def _monitor_loop(self) -> None:
        last_state: LinkState | None = None
        while not self._stop.is_set():
            self._stop.wait(1.0)
            if self._stop.is_set():
                break
            assessment = self._watchdog.evaluate()
            self._last_assessment = assessment
            if assessment.state != last_state:
                self._announce_state(last_state, assessment)
                last_state = assessment.state
            if assessment.action_required:
                self._fire_loss_action(assessment)
        self._log.info("link", "link monitor loop exited")

    def _announce_state(
        self, previous: LinkState | None, assessment: LinkAssessment
    ) -> None:
        level = {
            LinkState.CONNECTED: proto.EventLevel.INFO,
            LinkState.DEGRADED: proto.EventLevel.WARNING,
            LinkState.LOST: proto.EventLevel.CRITICAL,
            LinkState.NEVER_SEEN: proto.EventLevel.WARNING,
        }[assessment.state]
        where = "startup" if previous is None else f"was {previous.value}"
        self._log.log(
            "WARNING" if level is proto.EventLevel.WARNING else "INFO",
            "link",
            "ground station link state change",
            from_state=previous.value if previous else "none",
            to_state=assessment.state.value,
            age_s=round(assessment.age_s, 2),
        )
        self.emit_event(
            level,
            "link",
            f"Link {assessment.state.value} ({where}): {assessment.reason}",
        )

    def _fire_loss_action(self, assessment: LinkAssessment) -> None:
        self._log.error(
            "link",
            "GROUND STATION LINK LOST — executing loss action",
            action=assessment.action.value,
            reason=assessment.reason,
            age_s=round(assessment.age_s, 2),
        )
        self.emit_event(
            proto.EventLevel.CRITICAL,
            "link",
            f"LINK LOST: {assessment.reason}; action={assessment.action.value}",
        )
        handler = self._loss_action_handler
        if handler is None or assessment.action is LossAction.NONE:
            return
        try:
            handler(assessment.action, assessment.reason)
        except Exception as exc:  # noqa: BLE001 — a failed action must be loud
            self._log.error(
                "link", "loss action handler raised",
                action=assessment.action.value, error=str(exc),
            )
            self.emit_event(
                proto.EventLevel.CRITICAL,
                "link",
                f"Loss action {assessment.action.value} FAILED: {exc}",
            )

    # ------------------------------------------------------------------ #
    # Introspection
    # ------------------------------------------------------------------ #
    @property
    def watchdog(self) -> LinkWatchdog:
        return self._watchdog

    @property
    def link_state(self) -> LinkState:
        return self._watchdog.state

    @property
    def is_connected(self) -> bool:
        return self._watchdog.evaluate().armable

    def note_rtt(self, rtt_ms: float) -> None:
        """Called by the ground's ping loop (via telemetry) to publish RTT.

        The ground is the only side that can measure RTT for a one-way
        link, so it reports the number back in its telemetry; the boat
        surfaces it to the operator.
        """
        self.counters.rtt_ms = float(rtt_ms)

    def snapshot(self) -> dict[str, Any]:
        """Comms block for telemetry. Cheap and side-effect free."""
        c = self.counters
        return {
            **self._watchdog.snapshot(),
            "comms_enabled": self._cfg.enabled,
            "ground_addr": c.ground_addr,
            "rtt_ms": round(c.rtt_ms, 1),
            "tx_telemetry": c.telemetry_sent,
            "tx_errors": c.telemetry_errors,
            "tx_events": c.events_sent,
            "rx_commands": c.commands_rx,
            "cmd_acked": c.commands_acked,
            "cmd_rejected": c.commands_rejected,
            "cmd_malformed": c.commands_malformed,
            "cmd_stale": c.commands_stale,
            "pings_rx": c.pings_rx,
            "video_enabled": self._vcfg.enabled,
            "video_port": self._cfg.video_port,
            "video_source_port": self._vid_bind[1] if self._vid_bind else -1,
            "video_frames_tx": c.video_frames_sent,
            "video_fragments_tx": c.video_fragments_sent,
            "video_bytes_tx": c.video_bytes_sent,
            "video_skipped": c.video_skipped_no_frame,
            "files_rx": c.files_received,
            "file_bytes_rx": c.file_bytes_received,
            "files_rejected": c.files_rejected,
            "files_held": len(self.list_files()),
        }

    def diagnostics(self) -> dict[str, Any]:
        """Verbose block for the operator's link-diagnostics panel."""
        s = self.snapshot()
        s["last_assessment"] = (
            {
                "state": self._last_assessment.state.value,
                "age_s": self._last_assessment.age_s,
                "action": self._last_assessment.action.value,
                "reason": self._last_assessment.reason,
                "latched": self._last_assessment.latched,
            }
            if self._last_assessment is not None
            else None
        )
        s["threads"] = [t.name for t in self._threads]
        return s


class _NullLogger:
    """StructuredLogger-compatible sink used when no logger is supplied."""

    def log(self, level: str, subsystem: str, message: str, **kw: Any) -> None:
        return

    def info(self, subsystem: str, message: str, **kw: Any) -> None:
        return

    def warning(self, subsystem: str, message: str, **kw: Any) -> None:
        return

    def error(self, subsystem: str, message: str, **kw: Any) -> None:
        return
