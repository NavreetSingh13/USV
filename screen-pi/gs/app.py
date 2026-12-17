"""Ground-station application state: the model's single source of truth.

Everything the UI shows is derived from here, and every command the operator
can press goes through here. The UI never touches the link, the video
receiver, the mission store or the recorder directly — it calls a method on
:class:`GroundStationApp` and reads properties back.

That rule is what makes the console testable without a display and is why
the command paths can be exercised headlessly in CI.

Threading
---------
* The link RX, ping, retry and video threads **push** into the app via
  callbacks (:meth:`on_telemetry`, :meth:`on_ack`, ...). Those callbacks
  only mutate state under a lock; they never touch tkinter.
* The UI thread calls the public methods, which are lock-guarded and
  non-blocking. ``wait=False`` everywhere is deliberate — a blocked UI
  thread is an unresponsive console, and an unresponsive console during an
  emergency is how a boat ends up in the wrong place.
* Long operations (mission upload) run on their own worker threads inside
  :mod:`gs.mission` and report back through callbacks.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gs.config import GSConfig
from gs.events import EventLog, Severity
from gs.link import CommandTicket, GroundLink, LinkState
from gs.mapview import LocalFrame, ViewState
from gs.mission import MissionStore, TransferState, extract_plan_geometry
from gs.recorder import TelemetryRecorder
from gs.video import VideoReceiver, VideoState
from gslink import protocol as proto


@dataclass
class BoatSnapshot:
    """The boat's last-known state, flattened for the UI.

    Field names match the boat's canonical telemetry payload. The parser also
    accepts the older display-state key names (``app_state``, ``latitude``,
    ``battery_voltage``, ...) so a console updated ahead of the boat still
    shows live data instead of a wall of blanks.
    """

    schema: int = 0
    state: str = "UNKNOWN"
    armed: bool = False
    mission_id: str = "-"
    mission_state: str = "-"
    waypoint_index: int = 0
    waypoint_total: int = 0
    lat: float | None = None
    lon: float | None = None
    heading_deg: float | None = None
    speed_mps: float | None = None
    cte_m: float | None = None
    thruster_left_pct: float | None = None
    thruster_right_pct: float | None = None
    battery_v: float | None = None
    fix_type: str = "NO_FIX"
    satellites: int = 0
    hdop: float = 0.0
    home_lat: float | None = None
    home_lon: float | None = None
    home_distance_m: float | None = None
    manual_active: bool = False
    manual_timed_out: bool = False
    manual_throttle_pct: float | None = None
    manual_steering_pct: float | None = None
    link_state: str = "UNKNOWN"
    updated_mono: float = 0.0
    updated_age_s: float = float("inf")
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def has_fix(self) -> bool:
        if self.lat is None or self.lon is None:
            return False
        return not (abs(self.lat) < 1e-9 and abs(self.lon) < 1e-9)

    @property
    def progress_pct(self) -> float:
        if self.waypoint_total <= 0:
            return 0.0
        return 100.0 * self.waypoint_index / self.waypoint_total

    def rows(self) -> list[tuple[str, str]]:
        """(label, value) pairs for the telemetry panel, in operator order."""
        out: list[tuple[str, str]] = [
            ("State", self.state),
            ("Armed", "YES" if self.armed else "no"),
        ]
        if self.mission_id != "-":
            out.append(("Mission", self.mission_id))
        out.append(("Waypoints created", str(self.waypoint_total)))
        out.append(("Waypoint reached", f"{self.waypoint_index} / {self.waypoint_total}"))
        if self.has_fix:
            out.append(("GPS", f"{self.lat:.6f}, {self.lon:.6f}"))
        else:
            out.append(("GPS", "NO FIX"))
        out.append(
            ("GPS detail", f"{self.fix_type} sats={self.satellites} hdop={self.hdop:.1f}")
        )
        if self.home_lat is not None and self.home_lon is not None:
            home = f"{self.home_lat:.6f}, {self.home_lon:.6f}"
            if self.home_distance_m is not None:
                home += f" ({self.home_distance_m:.0f} m away)"
            out.append(("Home location", home))
        else:
            out.append(("Home location", "not acquired"))
        if self.heading_deg is not None:
            out.append(("Heading", f"{self.heading_deg:.0f} deg"))
        if self.speed_mps is not None:
            out.append(("Speed", f"{self.speed_mps:.2f} m/s"))
        if self.cte_m is not None:
            out.append(("CTE", f"{self.cte_m:.1f} m"))
        if self.thruster_left_pct is not None:
            right = self.thruster_right_pct or 0.0
            out.append(
                (
                    "Thrust L/R",
                    f"{self.thruster_left_pct:+.0f} / {right:+.0f}%",
                )
            )
        if self.battery_v is not None:
            out.append(("Battery", f"{self.battery_v:.1f} V"))
        if self.manual_active:
            throttle = self.manual_throttle_pct or 0.0
            steering = self.manual_steering_pct or 0.0
            out.append(("Manual", f"{throttle:+.0f}% / steer {steering:+.0f}%"))
        out.append(("Boat link", self.link_state))
        return out


def _f(data: dict[str, Any], key: str) -> float | None:
    """Read a float from telemetry, tolerating None and non-numbers."""
    value = data.get(key)
    if value is None or isinstance(value, (list, dict, str)):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _first(data: dict[str, Any], *keys: str) -> Any:
    """First present, non-None value for one of ``keys``."""
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _number(data: dict[str, Any], *keys: str) -> float | None:
    """First parseable float among the aliases in ``keys``."""
    for key in keys:
        if key in data:
            value = _f(data, key)
            if value is not None:
                return value
    return None


def _text(data: dict[str, Any], *keys: str, default: str = "-") -> str:
    value = _first(data, *keys)
    return default if value is None else str(value)


def _clamp_pct(value: float, limit: float) -> float:
    """Clamp a manual setpoint to ``[-limit, limit]``.

    The boat clamps again with its own limits; doing it here too means the
    operator sees exactly what will be sent instead of a value the boat will
    quietly reduce.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(number):
        return 0.0
    return max(-limit, min(limit, number))


def _b(data: dict[str, Any], key: str) -> bool:
    value = data.get(key)
    if isinstance(value, str):
        return value.strip().upper() in (
            "1",
            "TRUE",
            "YES",
            "ARMED",
            "ACTIVE",
            "TRIPPED",
        )
    return bool(value)


class GroundStationApp:
    """The console's model layer. No tkinter imports live here."""

    def __init__(
        self,
        config: GSConfig | None = None,
        events: EventLog | None = None,
        now_fn: Any = None,
    ):
        self.cfg = config or GSConfig()
        self.events = events or EventLog(capacity=500)
        self._now = now_fn or time.monotonic

        self.link = GroundLink(self.cfg, self.events, now_fn=self._now)
        self.video = VideoReceiver(self.cfg, self.events, now_fn=self._now)
        self.missions = MissionStore(
            self.cfg,
            self.events,
            host_provider=self._mission_host,
        )
        self.recorder = TelemetryRecorder(self.cfg, self.events)

        self._lock = threading.RLock()
        self.snapshot = BoatSnapshot()
        self._track: list[tuple[float, float]] = []
        self._boundary: list[tuple[float, float]] = []
        self._planned: list[tuple[float, float]] = []
        self._waypoints: list[tuple[float, float]] = []
        self._fitted = False
        self._pending_fit: tuple[float, float, float, float] | None = None
        self._map: LocalFrame | None = None
        self._running = False
        self._pending_confirm: str | None = None
        self._video_image: Any = None
        self._last_frame_mono = 0.0
        # Planned-track download bookkeeping: one attempt per mission id, with
        # a retry back-off if the first GET loses the race with LOAD_MISSION.
        self._plan_requested_for: str | None = None
        self._plan_loaded_for: str | None = None
        self._plan_retry_at = 0.0

        self.link.on_telemetry(self._handle_telemetry)
        self.link.on_ack(self._handle_ack)
        self.video.on_frame(self._handle_frame)
        self.missions.on_change(self._handle_transfer)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def _mission_host(self) -> str | None:
        """Address for the TCP file channel, preferring discovery."""
        discovered = getattr(self.link, "discovered_boat_host", None)
        return discovered or None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self.link.start()
        self.video.start()
        if self.cfg.record_telemetry_csv:
            self.recorder.start_session()
        link_host = getattr(self.link, "boat_host", self.cfg.boat_host)
        self.events.info(
            "app",
            f"ground station up — boat at {link_host}, "
            f"telemetry on UDP {self.cfg.telemetry_port}, video on UDP "
            f"{self.cfg.video_port}, files on TCP {self.cfg.file_port}",
        )
        self.events.info(
            "app",
            "ports must match the boat's link: config exactly; a mismatch "
            "looks exactly like a dead radio",
        )

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self.recorder.stop_session()
        self.video.stop()
        self.link.stop()
        self.events.info("app", "ground station stopped")

    # ------------------------------------------------------------------ #
    # Inbound: link callbacks (non-UI threads)
    # ------------------------------------------------------------------ #
    def _handle_telemetry(self, payload: dict[str, Any]) -> None:
        raw_comms = payload.get("comms")
        comms: dict[str, Any] = raw_comms if isinstance(raw_comms, dict) else {}
        raw_mission = payload.get("mission")
        mission: dict[str, Any] = raw_mission if isinstance(raw_mission, dict) else {}

        state = _text(payload, "state", "app_state", default="UNKNOWN")
        mission_id = _text(
            payload, "mission_id", default=_text(mission, "id", default="-")
        )
        if not mission_id:
            mission_id = "-"
        waypoint_total = int(
            _number(payload, "waypoint_total", "total_waypoints") or 0
        )
        if waypoint_total <= 0:
            waypoint_total = int(_number(mission, "waypoints") or 0)
        lat = _number(payload, "lat", "latitude")
        lon = _number(payload, "lon", "longitude")
        # (0, 0) is the display model's "no fix yet" placeholder, not a real
        # position in the Gulf of Guinea. Treat it as no fix.
        if lat is not None and lon is not None and abs(lat) < 1e-9 and abs(lon) < 1e-9:
            lat = lon = None
        link_state = _text(
            comms, "link_state", "state", default="UNKNOWN"
        )
        raw_manual = payload.get("manual")
        manual: dict[str, Any] = raw_manual if isinstance(raw_manual, dict) else {}
        manual_active = _b(manual, "active")
        manual_timed_out = _b(manual, "timed_out")
        manual_throttle = _number(manual, "throttle_pct")
        manual_steering = _number(manual, "steering_pct")
        with self._lock:
            prev_lat, prev_lon = self.snapshot.lat, self.snapshot.lon
            self.snapshot = BoatSnapshot(
                schema=int(_number(payload, "schema") or 0),
                state=state,
                armed=_b(payload, "armed")
                or state in ("ARMED", "RUNNING", "PAUSED", "RETURNING_HOME"),
                mission_id=mission_id,
                mission_state=_text(payload, "mission_state", default="-"),
                waypoint_index=int(
                    _number(payload, "waypoint_index", "current_waypoint") or 0
                ),
                waypoint_total=waypoint_total,
                lat=lat,
                lon=lon,
                heading_deg=_number(payload, "heading_deg"),
                speed_mps=_number(payload, "speed_mps"),
                cte_m=_number(payload, "cte_m"),
                thruster_left_pct=_number(
                    payload, "thruster_left_pct", "left_thrust_pct"
                ),
                thruster_right_pct=_number(
                    payload, "thruster_right_pct", "right_thrust_pct"
                ),
                battery_v=_number(payload, "battery_v", "battery_voltage"),
                fix_type=_text(payload, "fix_type", "fix", default="NO_FIX"),
                satellites=int(_number(payload, "satellites", "num_sats", "num_satellites") or 0),
                hdop=float(_number(payload, "hdop") or 0.0),
                home_lat=_number(payload, "home_lat", "home_latitude"),
                home_lon=_number(payload, "home_lon", "home_longitude"),
                home_distance_m=_number(payload, "home_distance_m"),
                manual_active=manual_active,
                manual_timed_out=manual_timed_out,
                manual_throttle_pct=manual_throttle,
                manual_steering_pct=manual_steering,
                link_state=link_state,
                updated_mono=self._now(),
                raw=dict(payload),
            )
            # Track: append on real movement only, so a stationary boat at a
            # 1 Hz telemetry rate does not fill 5000 points in 80 minutes of
            # sitting still.
            lat, lon = self.snapshot.lat, self.snapshot.lon
            if lat is not None and lon is not None:
                if (
                    prev_lat is None
                    or prev_lon is None
                    or _moved(prev_lat, prev_lon, lat, lon)
                ):
                    self._track.append((lat, lon))
                    if len(self._track) > self.cfg.map_trail_points:
                        del self._track[: len(self._track) - self.cfg.map_trail_points]
            snap = self.snapshot
        self.recorder.on_telemetry(payload)
        self._maybe_fetch_plan(snap.mission_id)

    # ------------------------------------------------------------------ #
    # Planned track: ask the boat for the KML it actually planned
    # ------------------------------------------------------------------ #
    def _maybe_fetch_plan(self, mission_id: str) -> None:
        if mission_id in ("", "-") or mission_id == self._plan_loaded_for:
            return
        now = self._now()
        if mission_id == self._plan_requested_for and now < self._plan_retry_at:
            return
        self._plan_requested_for = mission_id
        self._plan_retry_at = now + 10.0
        name = f"plan_{mission_id}.kml"
        self.missions.download(name, self._handle_planned_kml)

    def _handle_planned_kml(self, path: Any) -> None:
        """Parse the boat's plan and put it on the map (worker thread)."""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.events.warn("mission", f"downloaded plan is unreadable: {exc}")
            return
        boundary, track, waypoints = extract_plan_geometry(text)
        with self._lock:
            if boundary:
                self._boundary = boundary
                self.clear_fit()
            if track:
                self._planned = track
            if waypoints:
                self._waypoints = waypoints
            elif track:
                self._waypoints = track
            self._plan_loaded_for = self._plan_requested_for
        self.events.ok(
            "mission",
            f"planned track loaded: {len(track)} points, "
            f"{len(waypoints)} waypoints, {len(boundary)} boundary vertices",
        )

    def _handle_ack(self, ticket: CommandTicket) -> None:
        del ticket  # the event log already reports the outcome
        with self._lock:
            self._pending_confirm = None

    def _handle_frame(self, image: Any, meta: dict[str, Any]) -> None:
        # Store a reference; the UI polls it. Never touch tkinter here.
        with self._lock:
            self._video_image = image
            self._last_frame_mono = self._now()
        del meta

    def _handle_transfer(self, state: TransferState, name: str, detail: str) -> None:
        del name, detail  # the store already logs; the UI polls progress()

    # ------------------------------------------------------------------ #
    # Commands (UI thread)
    # ------------------------------------------------------------------ #
    def request_status(self) -> CommandTicket:
        return self.link.send_command(proto.Command.REQUEST_STATUS)

    def load_mission(
        self, filename: str, *, line_spacing_m: float | None = None
    ) -> CommandTicket:
        """Ask the boat to plan an already-uploaded boundary file."""
        if not filename:
            self.events.fail("app", "no mission file selected")
            return _no_ticket(proto.Command.LOAD_MISSION)
        args: dict[str, Any] = {"filename": filename}
        if line_spacing_m is not None:
            try:
                spacing = float(line_spacing_m)
            except (TypeError, ValueError):
                self.events.fail("app", f"invalid line spacing {line_spacing_m!r}")
                return _no_ticket(proto.Command.LOAD_MISSION)
            if not math.isfinite(spacing) or not 1.0 <= spacing <= 200.0:
                self.events.fail("app", f"line spacing out of range: {spacing}")
                return _no_ticket(proto.Command.LOAD_MISSION)
            args["line_spacing_m"] = spacing
        return self.link.send_command(proto.Command.LOAD_MISSION, args)

    def start_mission(self) -> CommandTicket:
        """START — the command that arms the boat.

        The console refuses without an ACK when ``arm_requires_ack`` is set.
        The operator must never be left believing the boat armed when the
        command was lost.
        """
        if self.link.state not in (LinkState.UP, LinkState.DEGRADED):
            self.events.fail(
                "cmd",
                f"refusing to send START: the boat link is {self.link.state.value}. "
                f"Arming without supervision is not allowed.",
            )
            return _no_ticket(proto.Command.START)
        ticket = self.link.send_command(proto.Command.START)
        if self.cfg.arm_requires_ack:
            # ``ok`` is False for a ticket that is still pending, which is
            # every ticket on the non-blocking path. Warning on that would
            # fire on every single START and train the operator to ignore it.
            # What matters is: did it even go out, and will the operator be
            # told if it was never acknowledged?
            if not ticket.pending and not ticket.ok:
                self.events.fail(
                    "cmd",
                    f"START was not sent ({ticket.detail}). The boat has NOT "
                    f"been armed. Fix the link before trying again.",
                )
            else:
                self.events.warn(
                    "cmd",
                    "START sent — arming is NOT confirmed until the boat "
                    "acknowledges it. Watch the state panel; if the command is "
                    "never acknowledged the console will say so loudly.",
                )
        return ticket

    def pause(self) -> CommandTicket:
        return self.link.send_command(proto.Command.PAUSE)

    def resume(self) -> CommandTicket:
        return self.link.send_command(proto.Command.RESUME)

    def hold(self) -> CommandTicket:
        return self.link.send_command(proto.Command.HOLD)

    def return_home(self) -> CommandTicket:
        return self.link.send_command(proto.Command.RETURN_HOME)

    def abort(self) -> CommandTicket:
        """ABORT — always sent, never gated, fastest retry budget.

        Deliberately unconditional: the console is the operator's last line
        of defence, and "the link looks down" is exactly the moment it must
        still try.
        """
        return self.link.send_command(proto.Command.ABORT)

    def set_param(self, key: str, value: float) -> CommandTicket:
        return self.link.send_command(
            proto.Command.SET_PARAM, {"key": key, "value": value}
        )

    # -- attended manual control ------------------------------------------ #
    def manual(self) -> CommandTicket:
        """Take manual control. The boat stops the mission first."""
        return self.link.send_command(
            proto.Command.MANUAL, {"confirm": True}
        )

    def manual_control(
        self, throttle_pct: float, steering_pct: float
    ) -> CommandTicket:
        """Send one bounded manual setpoint.

        Deliberately *not* retransmitted: the UI repeats the latest setpoint
        at ``manual_send_hz`` and the boat stops if that stream stops. A
        retry of an old setpoint would be a command the operator no longer
        means.
        """
        throttle = _clamp_pct(throttle_pct, self.cfg.manual_max_throttle_pct)
        steering = _clamp_pct(steering_pct, self.cfg.manual_max_steering_pct)
        return self.link.send_command(
            proto.Command.MANUAL_CONTROL,
            {"throttle_pct": throttle, "steering_pct": steering},
            retransmit=False,
        )

    def auto(self) -> CommandTicket:
        """Leave manual control and return to the autonomous stack."""
        return self.link.send_command(proto.Command.AUTO)

    def upload_mission(self, path: Any) -> bool:
        started = self.missions.upload(path)
        if started:
            # Preview the boundary immediately; the boat's authoritative plan
            # replaces this once it has been planned and downloaded.
            try:
                text = Path(path).read_text(encoding="utf-8", errors="replace")
                boundary, _track, _waypoints = extract_plan_geometry(text)
            except OSError:
                boundary = []
            if boundary:
                self.set_boundary(boundary)
        return started

    # ------------------------------------------------------------------ #
    # View model for the UI
    # ------------------------------------------------------------------ #
    def refresh(self) -> None:
        """Recompute derived UI state. Called from the UI tick."""
        with self._lock:
            self.snapshot.updated_age_s = self._now() - self.snapshot.updated_mono
            if not self._fitted and (self._boundary or self._track):
                self._fit_locked()

    def _fit_locked(self) -> None:
        """Auto-fit the map once, on the first data of a session.

        Deliberately once. Continuously auto-fitting makes the map jump
        under the operator's hands every time the boat drifts, which is
        worse than a fixed frame they can learn.
        """
        lats = [p[0] for p in self._boundary] + [p[0] for p in self._track]
        lons = [p[1] for p in self._boundary] + [p[1] for p in self._track]
        if not lats:
            return
        self._fitted = True
        self._pending_fit = (min(lats), max(lats), min(lons), max(lons))
        self.events.info("app", "map fitted to the survey area")

    @property
    def pending_fit(self) -> tuple[float, float, float, float] | None:
        with self._lock:
            return self._pending_fit

    def clear_fit(self) -> None:
        with self._lock:
            self._fitted = False
            self._pending_fit = None

    def map_frame(self, width: int, height: int) -> LocalFrame:
        with self._lock:
            if self._map is None:
                first = (self._track or self._boundary or [(0.0, 0.0)])[0]
                self._map = LocalFrame(first[0], first[1], width, height)
            self._map.set_viewport(width, height)
            fit = self._pending_fit
            if fit is not None:
                min_lat, max_lat, min_lon, max_lon = fit
                self._map.fit([min_lat, max_lat], [min_lon, max_lon], width, height)
                self._pending_fit = None
            if self.cfg.follow_boat and self.snapshot.has_fix:
                self._map.lat0, self._map.lon0 = self.snapshot.lat, self.snapshot.lon  # type: ignore[assignment]
                self._map.x0 = self.snapshot.lon * self._map.m_per_deg_lon  # type: ignore[operator]
                self._map.y0 = self.snapshot.lat * self._map.m_per_deg_lat  # type: ignore[operator]
            return self._map

    def view_state(self) -> ViewState:
        with self._lock:
            s = self.snapshot
            age = self._now() - s.updated_mono
            return ViewState(
                boat_lat=s.lat,
                boat_lon=s.lon,
                boat_heading_deg=s.heading_deg,
                track=list(self._track),
                boundary=list(self._boundary),
                planned=list(self._planned),
                waypoints=list(self._waypoints),
                current_wp=s.waypoint_index,
                show_cte=self.cfg.show_cte,
                cte_m=s.cte_m,
                status=(f"telemetry {age:.1f}s old" if age < 60 else "NO TELEMETRY"),
                armed=s.armed,
                state=s.state,
            )

    def set_boundary(self, boundary: list[tuple[float, float]]) -> None:
        """Show a boundary on the map. Set by the mission panel after a
        successful upload so the operator sees what is about to be planned."""
        with self._lock:
            self._boundary = list(boundary)
            self.clear_fit()

    def set_planned(self, points: list[tuple[float, float]]) -> None:
        with self._lock:
            self._planned = list(points)

    def set_waypoints(self, points: list[tuple[float, float]]) -> None:
        with self._lock:
            self._waypoints = list(points)

    def video_image(self) -> tuple[Any, float]:
        with self._lock:
            return self._video_image, self._last_frame_mono

    # ------------------------------------------------------------------ #
    # Status line / health
    # ------------------------------------------------------------------ #
    def health(self) -> dict[str, Any]:
        return {
            "link": self.link.stats(),
            "video": self.video.stats(),
            "log": self.recorder.stats(),
            "mission": {
                "state": self.missions.state.value,
                "uploaded": len(self.missions.uploaded()),
                "remote": len(self.missions.remote_files()),
            },
            "events": self.events.count,
            "worst": self.events.worst_since_start().value,
        }

    def status_line(self) -> str:
        ls = self.link.state
        ls_txt = {
            LinkState.UP: "LINK UP",
            LinkState.DEGRADED: "LINK DEGRADED",
            LinkState.DOWN: "LINK DOWN",
            LinkState.UNKNOWN: "NO LINK",
        }[ls]
        rtt = self.link.rtt_ms
        rtt_txt = f"{rtt:.0f}ms" if rtt >= 0 else "--"
        vs = self.video.state
        vs_txt = {
            VideoState.LIVE: f"VIDEO {self.video.stats()['fps']:.0f}fps",
            VideoState.WAITING: "VIDEO ...",
            VideoState.STALE: "VIDEO STALE",
            VideoState.DISABLED: "VIDEO OFF",
        }[vs]
        ts = self.missions.state.value
        worst = self.events.worst_since_start()
        worst_txt = ""
        # Only worth the width while something is actually wrong. A session
        # that dropped a command stays flagged for the rest of the run, so
        # the operator can see it without scrolling back through the log.
        if worst.rank >= Severity.FAIL.rank:
            worst_txt = f"  |  WORST {worst.value}"
        return (
            f"{ls_txt}  rtt {rtt_txt}  |  {vs_txt}  |  "
            f"transfer {ts}  |  events {self.events.count}{worst_txt}"
        )

    def log_lines(self, limit: int | None = None) -> list[str]:
        return [e.format() for e in self.events.recent(limit or 200)]


def _moved(
    lat1: float, lon1: float, lat2: float, lon2: float, min_m: float = 0.75
) -> bool:
    """True if the boat moved far enough to be worth a trail point.

    0.75 m is a compromise: below it the trail fills with GPS jitter, above
    it a slow survey leaves a visibly dotted line.
    """
    dlat = (lat2 - lat1) * 110_540.0
    dlon = (lon2 - lon1) * 111_320.0 * max(0.01, abs(math.cos(math.radians(lat1))))
    return (dlat * dlat + dlon * dlon) ** 0.5 >= min_m


def _no_ticket(command: proto.Command) -> CommandTicket:
    """A resolved-as-failed ticket for a command that was never sent.

    Lets the UI treat "refused locally" and "sent, no reply" the same way,
    so there is one code path for a failed command.
    """
    ticket = CommandTicket(command=command, args={}, seq=-1, sent_at=0.0)
    ticket.resolve(proto.AckStatus.REJECTED, "not sent")
    return ticket


__all__ = ["BoatSnapshot", "GroundStationApp"]
