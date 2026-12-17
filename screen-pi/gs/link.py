"""Ground station <-> boat link: receive, measure, command.

The console owns exactly one UDP socket for all boat->console traffic
(telemetry, events, acks, pongs) and one for the video stream. Commands go
out on the telemetry socket, addressed to the boat's command port.

Reliability model
-----------------
UDP over a boat-grade RF link loses packets, so *every* command carries a
sequence number and the boat replies with an ACK. This console retransmits
un-ACKed commands:

  * normal commands  — every ``ack_timeout_s``, up to ``ack_retries`` times
  * critical commands (``critical_commands``: ABORT, HOLD, RETURN_HOME,
    PAUSE) — every ``critical_ack_timeout_s``, up to
    ``critical_ack_retries`` times

All commands are idempotent, so a duplicate is harmless. The operator sees
the true outcome in the event log; the console never claims a command
succeeded without an ACK.

Link supervision
----------------
A PING goes out every ``ping_interval_s`` and the boat's PONG is timestamped
on arrival, giving a one-way-clock-independent RTT. Two separate timers
decide what the operator is told:

  * ``stale_telemetry_s``      -> DEGRADED  (no telemetry, but still pinging)
  * ``link_loss_timeout_s``    -> DOWN      (nothing at all from the boat)

The console's ping is also what keeps the *boat's* watchdog fed, so a
console that is merely watching still counts as supervision.
"""

from __future__ import annotations

import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from gs.config import GSConfig
from gs.events import EventLog
from gslink import protocol as proto

#: UDP receive buffer for the telemetry socket. Generous because a slow UI
#: tick must not cause the kernel to drop acks.
_SOCK_RCVBUF = 262_144

#: How many telemetry snapshots to keep for the trail/sparklines. At the
#: default 5 Hz this is ~20 minutes of history.
_TELEMETRY_HISTORY = 3000


class LinkState(str, Enum):
    """What the console believes about the boat's radio link."""

    UNKNOWN = "UNKNOWN"
    """Nothing heard yet since startup."""

    UP = "UP"
    """Telemetry arriving on schedule."""

    DEGRADED = "DEGRADED"
    """No telemetry recently, but the boat is still answering pings."""

    DOWN = "DOWN"
    """Nothing from the boat at all. The boat is on its own failsafe."""


@dataclass
class CommandTicket:
    """Bookkeeping for one command awaiting its ACK.

    Resolved exactly once — the first matching ACK wins, later duplicates
    (from our own retransmits racing an already-in-flight reply) are
    counted and ignored.
    """

    command: proto.Command
    args: dict[str, Any]
    seq: int
    sent_at: float
    attempts: int = 0
    acked: bool = False
    status: proto.AckStatus | None = None
    detail: str = ""
    resolved_at: float | None = None
    _done: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def ok(self) -> bool:
        return self.acked and self.status is proto.AckStatus.OK

    @property
    def pending(self) -> bool:
        return not self.acked

    @property
    def age_s(self) -> float:
        return time.monotonic() - self.sent_at

    def wait(self, timeout: float) -> bool:
        """Block until ACKed or ``timeout``. Returns the ACK state."""
        self._done.wait(timeout)
        return self.acked

    def resolve(self, status: proto.AckStatus, detail: str) -> bool:
        if self.acked:
            return False
        self.acked = True
        self.status = status
        self.detail = detail
        self.resolved_at = time.monotonic()
        self._done.set()
        return True

    def describe(self) -> str:
        if not self.acked:
            return f"{self.command.value} (unacked after {self.attempts} attempt(s))"
        return f"{self.command.value} {self.status.value if self.status else '?'}: {self.detail}"


#: ``(ticket) -> None`` — fired on the link thread when a ticket resolves.
AckCallback = Callable[[CommandTicket], None]
#: ``(payload) -> None`` — fired on the link thread for each telemetry packet.
TelemetryCallback = Callable[[dict[str, Any]], None]


class GroundLink:
    """The console's half of the radio link."""

    def __init__(
        self,
        config: GSConfig,
        events: EventLog | None = None,
        now_fn: Callable[[], float] | None = None,
    ):
        self._cfg = config
        self._events = events or EventLog()
        self._now = now_fn or time.monotonic

        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._started = False

        # -- sequence / outstanding commands -------------------------------- #
        self._seq_lock = threading.Lock()
        self._seq = 0
        self._pending: dict[int, CommandTicket] = {}
        self._history: deque[CommandTicket] = deque(maxlen=100)

        # -- inbound state ----------------------------------------------------- #
        self._state_lock = threading.Lock()
        self._latest: dict[str, Any] = {}
        #: Boat address learned from the first packet it sends. This is what
        #: makes ``boat_host: auto`` work without the operator knowing the
        #: DHCP lease.
        self._boat_addr: tuple[str, int] | None = None
        self._telemetry_seq = -1
        self._telemetry_count = 0
        self._telemetry_out_of_order = 0
        self._events_rx = 0
        self._last_telemetry_at: float | None = None
        self._last_any_at: float | None = None
        self._rtt_s: float | None = None
        self._rtt_samples = 0
        self._awaiting_pong: dict[int, float] = {}
        self._packets_rx = 0
        self._packets_bad = 0
        self._history_buf: deque[dict[str, Any]] = deque(maxlen=_TELEMETRY_HISTORY)

        # -- callbacks ---------------------------------------------------------- #
        self._ack_callbacks: list[AckCallback] = []
        self._telemetry_callbacks: list[TelemetryCallback] = []

        # -- link state bookkeeping -------------------------------------------- #
        self._state = LinkState.UNKNOWN
        self._state_since = self._now()

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._started:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # Windows reports an ICMP port-unreachable (from a ping sent before
        # the boat was up) as WSAECONNRESET on the *next* recvfrom. Left
        # alone, one ping to a powered-down boat kills this receive loop for
        # the rest of the session, so the console never notices the boat
        # coming online. Disable that translation where it exists.
        try:
            sock.ioctl(socket.SIO_UDP_CONNRESET, False)  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, _SOCK_RCVBUF)
        except OSError:
            pass
        # Needed for the discovery fallback: when ``boat_host: auto`` has not
        # learned an address yet, pings are broadcast to the subnet.
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        try:
            sock.bind((self._cfg.bind_ip, self._cfg.telemetry_port))
        except OSError as exc:
            sock.close()
            raise OSError(
                f"ground station: cannot bind UDP {self._cfg.bind_ip}:"
                f"{self._cfg.telemetry_port} ({exc})"
            ) from exc
        sock.settimeout(0.4)
        self._sock = sock
        self._stop.clear()
        self._started = True
        self._spawn("gs-link-rx", self._rx_loop)
        self._spawn("gs-link-ping", self._ping_loop)
        self._spawn("gs-link-retry", self._retry_loop)
        self._spawn("gs-link-monitor", self._monitor_loop)
        self._events.info(
            "link",
            f"listening on {self._cfg.bind_ip}:{self._cfg.telemetry_port} "
            f"for {self.boat_host}:{self._cfg.command_port}"
            + (
                " (discovering the boat on the LAN)"
                if self._is_auto_host()
                else ""
            ),
        )
        self._events.info(
            "link",
            "console pings the boat every "
            f"{self._cfg.ping_interval_s:.1f}s; this is what keeps the "
            "boat's supervision watchdog fed",
        )

    def stop(self) -> None:
        if not self._started:
            return
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        for t in self._threads:
            t.join(timeout=2.0)
        self._threads.clear()
        self._sock = None
        self._started = False
        self._events.info("link", "console link stopped")

    def _spawn(self, name: str, target: Callable[[], None]) -> None:
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        self._threads.append(t)

    # ------------------------------------------------------------------ #
    # Callback registration
    # ------------------------------------------------------------------ #
    def on_ack(self, callback: AckCallback) -> None:
        self._ack_callbacks.append(callback)

    def on_telemetry(self, callback: TelemetryCallback) -> None:
        self._telemetry_callbacks.append(callback)

    # ------------------------------------------------------------------ #
    # Receive
    # ------------------------------------------------------------------ #
    def _rx_loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        while not self._stop.is_set():
            try:
                raw, addr = sock.recvfrom(65535)
            except TimeoutError:
                continue
            except ConnectionResetError:
                # A stale ICMP port-unreachable, not a statement about the
                # current link. Keep listening: the boat may be coming up.
                continue
            except OSError as exc:
                if self._stop.is_set():
                    break
                self._events.warn("link", f"receive error: {exc}; still listening")
                time.sleep(0.05)
                continue
            try:
                env = proto.decode(raw)
            except proto.ProtocolError as exc:
                self._packets_bad += 1
                self._events.warn("link", f"ignored a malformed packet: {exc}")
                continue
            self._packets_rx += 1
            # Any valid packet proves where the boat is. Learn it before
            # dispatching so the reply (ACK/PONG) can use the same address.
            self._learn_boat_addr(addr)
            self._dispatch(env)
        self._events.info("link", "console receive loop exited")

    def _dispatch(self, env: dict[str, Any]) -> None:
        mtype = env.get("t")
        if mtype == proto.MsgType.TELEMETRY.value:
            self._on_telemetry(env)
        elif mtype == proto.MsgType.ACK.value:
            self._on_ack(env)
        elif mtype == proto.MsgType.EVENT.value:
            self._on_event(env)
        elif mtype == proto.MsgType.PONG.value:
            self._on_pong(env)
        # A command from the boat would be unexpected; ignore it silently.

    def _on_telemetry(self, env: dict[str, Any]) -> None:
        payload = env.get("d") or {}
        seq = int(env.get("seq", 0))
        now = self._now()
        with self._state_lock:
            self._last_any_at = now
            # Strictly increasing is the healthy case. Equal means a
            # duplicate, lower means a reorder — both are counted, and
            # neither is fatal, because telemetry is a snapshot stream
            # where the newest snapshot always wins.
            if self._last_telemetry_at is not None and seq <= self._telemetry_seq:
                self._telemetry_out_of_order += 1
            self._telemetry_seq = seq
            self._last_telemetry_at = now
            self._telemetry_count += 1
            self._latest = payload
            self._history_buf.append(payload)
        for cb in list(self._telemetry_callbacks):
            try:
                cb(payload)
            except Exception:  # noqa: BLE001 — a bad consumer must not stop RX
                pass

    def _on_event(self, env: dict[str, Any]) -> None:
        self._events_rx += 1
        with self._state_lock:
            self._last_any_at = self._now()
        level = env.get("level", "INFO")
        source = f"boat:{env.get('sub', '?')}"
        message = env.get("msg", "")
        data = env.get("data") or {}
        if data:
            message = f"{message} {data}"
        mapping = {
            "INFO": self._events.info,
            "WARNING": self._events.warn,
            "CRITICAL": self._events.critical,
        }
        mapping.get(level, self._events.info)(source, message)

    def _on_ack(self, env: dict[str, Any]) -> None:
        ack_seq = int(env.get("ack_seq", -1))
        with self._state_lock:
            self._last_any_at = self._now()
            ticket = self._pending.pop(ack_seq, None)
        if ticket is None:
            return
        try:
            status = proto.AckStatus(env.get("status", "error"))
        except ValueError:
            status = proto.AckStatus.ERROR
        if not ticket.resolve(status, env.get("detail", "")):
            return  # duplicate ACK for an already-resolved ticket
        with self._state_lock:
            self._history.append(ticket)
        if ticket.ok:
            self._events.ok("cmd", f"{ticket.command.value} accepted — {ticket.detail}")
        elif status is proto.AckStatus.REJECTED:
            self._events.fail(
                "cmd",
                f"{ticket.command.value} REJECTED by the boat — {ticket.detail}",
            )
        elif status is proto.AckStatus.BUSY:
            self._events.warn("cmd", f"{ticket.command.value} busy — {ticket.detail}")
        else:
            self._events.fail("cmd", f"{ticket.command.value} failed — {ticket.detail}")
        for cb in list(self._ack_callbacks):
            try:
                cb(ticket)
            except Exception:  # noqa: BLE001
                pass

    def _on_pong(self, env: dict[str, Any]) -> None:
        ping_seq = int(env.get("ping_seq", -1))
        recv_at = self._now()
        with self._state_lock:
            self._last_any_at = recv_at
            sent = self._awaiting_pong.pop(ping_seq, None)
            if sent is not None:
                rtt = max(0.0, recv_at - sent)
                # Exponential smoothing: RTT is jittery over HaLow and a raw
                # last-value reading makes the display unreadable.
                if self._rtt_s is None:
                    self._rtt_s = rtt
                else:
                    self._rtt_s = 0.7 * self._rtt_s + 0.3 * rtt
                self._rtt_samples += 1

    # ------------------------------------------------------------------ #
    # Ping / monitor
    # ------------------------------------------------------------------ #
    def _ping_loop(self) -> None:
        while not self._stop.is_set():
            try:
                seq = self._next_seq()
                with self._state_lock:
                    self._awaiting_pong[seq] = self._now()
                    # Bound the outstanding-ping map if the boat is gone.
                    if len(self._awaiting_pong) > 50:
                        for k in sorted(self._awaiting_pong)[:25]:
                            self._awaiting_pong.pop(k, None)
                self._transmit(proto.make_command(proto.Command.PING, seq=seq))
            except Exception as exc:  # noqa: BLE001 — keep pinging
                self._events.warn("link", f"ping failed: {exc}")
            self._stop.wait(max(0.05, self._cfg.ping_interval_s))

    def _monitor_loop(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(self._monitor_period())
            if self._stop.is_set():
                break
            new = self._evaluate_state()
            if new is not self._state:
                self._state = new
                self._state_since = self._now()
                self._log_state(new)
        self._events.info("link", "console monitor loop exited")

    def _monitor_period(self) -> float:
        """Poll period for the link-state machine.

        Must be comfortably finer than ``stale_telemetry_s``, or the console
        can step straight over UP and report DEGRADED for a link that is
        working — which trains the operator to ignore the indicator.
        """
        return max(0.02, min(0.5, self._cfg.stale_telemetry_s / 4.0))

    def _evaluate_state(self) -> LinkState:
        with self._state_lock:
            last_tlm = self._last_telemetry_at
            last_any = self._last_any_at
        now = self._now()
        if last_any is None:
            return LinkState.UNKNOWN
        if last_tlm is not None and now - last_tlm <= self._cfg.stale_telemetry_s:
            return LinkState.UP
        if now - last_any <= self._cfg.link_loss_timeout_s:
            return LinkState.DEGRADED
        return LinkState.DOWN

    def _log_state(self, state: LinkState) -> None:
        if state is LinkState.UP:
            self._events.ok("link", f"Boat link UP (RTT {self.rtt_ms:.0f} ms)")
        elif state is LinkState.DEGRADED:
            self._events.warn(
                "link",
                "Boat telemetry stale — the boat is still answering pings. "
                "The boat will safe-hold if this outlasts its loss timeout.",
            )
        elif state is LinkState.DOWN:
            self._events.critical(
                "link",
                "Boat link DOWN — the console has heard nothing from the boat. "
                "The boat is now executing its own link-loss failsafe; the "
                "console cannot command it until the link returns.",
            )
        else:
            self._events.info("link", "Waiting for the boat's first packet...")

    # ------------------------------------------------------------------ #
    # Command TX + retransmit
    # ------------------------------------------------------------------ #
    def _next_seq(self) -> int:
        with self._seq_lock:
            self._seq = (self._seq + 1) & 0x7FFFFFFF
            return self._seq

    def _is_auto_host(self) -> bool:
        return str(self._cfg.boat_host).strip().lower() in (
            "",
            "auto",
            "broadcast",
        )

    def _learn_boat_addr(self, addr: tuple[str, int]) -> None:
        """Remember the address the boat actually spoke from.

        Only trusted once the packet has decoded, so a random UDP scan cannot
        redirect commands. With a pinned ``boat_host`` this is informational;
        with ``boat_host: auto`` it is the discovery mechanism.
        """
        host = addr[0]
        if not host:
            return
        with self._state_lock:
            previous = self._boat_addr
            self._boat_addr = (host, self._cfg.command_port)
        if previous is None or previous[0] != host:
            self._events.info("link", f"boat discovered at {host}")

    @property
    def boat_host(self) -> str:
        """Where commands are currently addressed.

        Resolves ``auto`` to the learned address, or to the limited broadcast
        address until the first packet arrives.
        """
        host = str(self._cfg.boat_host).strip()
        if not self._is_auto_host():
            return host
        with self._state_lock:
            learned = self._boat_addr
        return learned[0] if learned is not None else "255.255.255.255"

    @property
    def discovered_boat_host(self) -> str | None:
        """The boat's real address, or ``None`` if it has not spoken yet."""
        with self._state_lock:
            learned = self._boat_addr
        if learned is not None:
            return learned[0]
        if self._is_auto_host():
            return None
        return str(self._cfg.boat_host).strip()

    def _transmit(self, env: dict[str, Any]) -> bool:
        sock = self._sock
        if sock is None:
            return False
        try:
            raw = proto.encode(env)
        except proto.ProtocolError as exc:
            self._events.fail("link", f"could not encode a message: {exc}")
            return False
        host = self.boat_host
        try:
            sock.sendto(raw, (host, self._cfg.command_port))
        except OSError as exc:
            self._events.fail(
                "link",
                f"cannot reach {host}:{self._cfg.command_port} "
                f"({exc}) — is the boat powered and the link up?",
            )
            return False
        return True

    def send_command(
        self,
        command: proto.Command | str,
        args: dict[str, Any] | None = None,
        wait: float = 0.0,
        *,
        retransmit: bool = True,
    ) -> CommandTicket:
        """Send a command and (optionally) wait for its ACK.

        ``wait=0`` returns immediately with a pending ticket; the outcome
        arrives on the event log. ``wait>0`` blocks the *calling* thread
        (the UI thread) for up to that long — keep it short, or use a
        background thread for the mission-critical START.

        ``retransmit=False`` sends exactly one datagram and never queues a
        retry. That is only correct for a command whose successor supersedes
        it — ``MANUAL_CONTROL``. Replaying an old throttle because its ACK
        was lost is how a boat keeps driving after the operator let go.
        """
        cmd = proto.Command(command)
        seq = self._next_seq()
        ticket = CommandTicket(
            command=cmd, args=dict(args or {}), seq=seq, sent_at=self._now()
        )
        ticket.attempts = 1
        if retransmit:
            with self._state_lock:
                self._pending[seq] = ticket
        if not self._transmit(proto.make_command(cmd, args=args, seq=seq)):
            if retransmit:
                with self._state_lock:
                    self._pending.pop(seq, None)
            ticket.resolve(
                proto.AckStatus.ERROR, "could not transmit (no socket or no route)"
            )
            self._events.fail("cmd", f"{cmd.value} not sent: link is not up")
            return ticket
        if wait > 0:
            ticket.wait(wait)
        return ticket

    def _retry_loop(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(0.05)
            if self._stop.is_set():
                break
            with self._state_lock:
                pending = list(self._pending.values())
            for ticket in pending:
                timeout, max_attempts = self._retry_policy(ticket.command)
                if ticket.attempts >= max_attempts:
                    with self._state_lock:
                        self._pending.pop(ticket.seq, None)
                        self._history.append(ticket)
                    ticket.resolve(
                        proto.AckStatus.ERROR,
                        f"no acknowledgement after {ticket.attempts} attempt(s) "
                        f"over {ticket.age_s:.1f}s",
                    )
                    self._events.critical(
                        "cmd",
                        f"{ticket.command.value} was NEVER ACKNOWLEDGED — the "
                        f"boat may not have received it. Treat the boat as "
                        f"un-commanded until telemetry confirms.",
                    )
                    for cb in list(self._ack_callbacks):
                        try:
                            cb(ticket)
                        except Exception:  # noqa: BLE001
                            pass
                    continue
                if ticket.age_s < timeout:
                    continue
                ticket.attempts += 1
                self._transmit(
                    proto.make_command(ticket.command, args=ticket.args, seq=ticket.seq)
                )
        self._events.info("link", "console retry loop exited")

    def _retry_policy(self, command: proto.Command) -> tuple[float, int]:
        if command.value in self._cfg.critical_commands:
            return self._cfg.critical_ack_timeout_s, self._cfg.critical_ack_retries
        return self._cfg.ack_timeout_s, self._cfg.ack_retries

    # ------------------------------------------------------------------ #
    # State accessors
    # ------------------------------------------------------------------ #
    @property
    def state(self) -> LinkState:
        return self._state

    @property
    def latest(self) -> dict[str, Any]:
        with self._state_lock:
            return dict(self._latest)

    def telemetry_history(self, limit: int = 600) -> list[dict[str, Any]]:
        with self._state_lock:
            items = list(self._history_buf)
        return items[-limit:] if limit > 0 else items

    @property
    def rtt_ms(self) -> float:
        with self._state_lock:
            return -1.0 if self._rtt_s is None else self._rtt_s * 1000.0

    def telemetry_age_s(self) -> float:
        with self._state_lock:
            if self._last_telemetry_at is None:
                return float("inf")
            return self._now() - self._last_telemetry_at

    def any_age_s(self) -> float:
        with self._state_lock:
            if self._last_any_at is None:
                return float("inf")
            return self._now() - self._last_any_at

    def stats(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "state": self._state.value,
                "packets_rx": self._packets_rx,
                "packets_bad": self._packets_bad,
                "telemetry_rx": self._telemetry_count,
                "telemetry_out_of_order": self._telemetry_out_of_order,
                "boat_events_rx": self._events_rx,
                "rtt_ms": (
                    round(self._rtt_s * 1000.0, 1) if self._rtt_s is not None else -1.0
                ),
                "rtt_samples": self._rtt_samples,
                "commands_pending": len(self._pending),
                "commands_acked": sum(1 for t in self._history if t.ok),
                "commands_rejected": sum(
                    1
                    for t in self._history
                    if t.acked and t.status is proto.AckStatus.REJECTED
                ),
                "commands_unacked": sum(1 for t in self._history if not t.acked),
            }

    def command_history(self, limit: int = 40) -> list[CommandTicket]:
        with self._state_lock:
            items = list(self._history)
        return items[-limit:] if limit > 0 else items

    def pending_commands(self) -> list[CommandTicket]:
        with self._state_lock:
            return list(self._pending.values())


__all__ = [
    "AckCallback",
    "CommandTicket",
    "GroundLink",
    "LinkState",
    "TelemetryCallback",
]
