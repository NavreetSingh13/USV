# Safety Architecture

The USV has two independent safety layers:

1. **Boat control** — local failsafe state machine, sensor watchdogs and link
   watchdog. The boat never depends on the ground station to stop.
2. **Operator interlock** — the screen's two-step ARM gesture and command
   prioritisation.

The boat-side failsafe is the primary safety layer; the operator interlock is
additional protection. This navigation-only build has no separate hardware stop
switch.

---

## 1. Division of responsibility

| Function | Boat Pi | Screen Pi |
|----------|---------|-----------|
| Propulsion / PWM | **Owns 100%** | Never sends motor values |
| Navigation and mission execution | **Owns** | Displays and requests |
| Sensor failsafes | **Owns** | Displays alarms |
| Link watchdog | **Owns** | Displays link state |
| ARM gesture | Enforces link/pre-arm gate | Provides hold + countdown interlock |
| ABORT / HOLD / RTH | Executes locally | Sends high-level command |
| Attended manual control | Clamps, ramps, and times out | Sends bounded setpoints |

The boat accepts mission-level verbs: `START`, `PAUSE`, `RESUME`, `HOLD`,
`RETURN_HOME`, `ABORT`, status and mission/file operations. It never receives a
raw motor or PWM value. The only numeric motion input is an **attended manual**
setpoint (`MANUAL_CONTROL`) that is clamped, ramped, and abandoned within
`manual_command_timeout_s` if fresh values stop arriving — see section 4.4.

---

## 2. Boat state machine

`VehicleState` is defined in `boat_pi/src/usv/models/core.py` and enforced by
`boat_pi/src/usv/safety/failsafe.py`.

```text
INIT
  -> SELF_TEST
  -> READY
  -> MISSION_LOADED
  -> MISSION_VALIDATED
  -> HOME_ACQUIRING
  -> ARMED
  -> RUNNING
       |  ^
       v  |
    PAUSED / DEGRADED
       |
       v
    FAILSAFE -> SAFE_HOLD -> RECOVERED
       |            |
       |            +------> ABORTED -> SHUTDOWN
       |
       +------> RETURNING_HOME
       |
       +------> ABORTED -> SHUTDOWN
```

`COMPLETED` is reported when the final waypoint is reached. Not every state can
reach every other state; illegal transitions are rejected by the failsafe
manager rather than silently applied.

| State | Meaning |
|-------|---------|
| `INIT` / `SELF_TEST` | Startup and hardware checks |
| `READY` | Hardware healthy; no mission yet |
| `MISSION_LOADED` / `MISSION_VALIDATED` | Boundary accepted and plan generated |
| `HOME_ACQUIRING` | Averaging a stable home fix |
| `ARMED` | Motors enabled; mission may start |
| `RUNNING` | Navigating waypoints |
| `PAUSED` | Zero thrust, resumable |
| `DEGRADED` | Mission continues under a warning/limited condition |
| `FAILSAFE` | A critical rule fired; deciding stop vs return |
| `SAFE_HOLD` | Zero thrust, holding position |
| `RETURNING_HOME` | Navigating back to the acquired home |
| `RECOVERED` | Fault cleared after a safe hold |
| `COMPLETED` | All waypoints reached |
| `ABORTED` | Mission terminated permanently |
| `SHUTDOWN` | Process exiting |

---

## 3. Arm interlock

Arming has two halves:

### 3.1 Boat-side pre-arm gate

Before arming, the boat checks:

- GNSS interface healthy and a usable fix available
- Battery above the critical threshold
- Thrusters initialised and healthy
- Mission loaded and validated
- Home position acquired
- Link connected, when `require_link_before_arm: true`

If `require_link_before_arm` is on and the ground station has **never** been
seen, the boat refuses to arm. If the link was seen and then degrades, the link
watchdog policy applies.

### 3.2 Screen-side gesture

```text
IDLE --hold 1.5 s--> ARMING --hold completes--> READY --3 s countdown--> ARMED
  ^                      |                         |
  |                      | release during hold     | HOLD / ABORT / RTH /
  +----------------------+ cancels                 | link loss / alarm cancels
                                                   |
                                                   +--> fires automatically
```

Rules:

- **Release during the hold cancels the gesture.** A partial hold is not an arm.
- **Release after the hold completes does not cancel the countdown.** The
  operator completed the gesture deliberately; the countdown is the final
  visible window.
- **The countdown is cancellable and visible.** `HOLD`, `ABORT`,
  `RETURN_HOME`, link loss or an active alarm cancels it.
- **The countdown fires automatically at zero.** There is no hidden extra
  confirmation.
- **You cannot hold the button down to keep re-arming.** The gate latches and
  must return to `IDLE` before another arm gesture.
- **Only `START_MISSION` is gated.** `ABORT`, `HOLD`, `RETURN_HOME`, `PAUSE`,
  `RESUME`, `REQUEST_STATUS`, loading a mission and file transfers are never
  gated. A safety interlock that can withhold a stop command is worse than no
  interlock.

The screen also blocks arming when:

- the link is `DOWN`, `UNKNOWN` or `DEGRADED`
- telemetry is stale
- a recent console-side alarm is still inside its alarm window
- no mission is loaded
- the link margin/quality is too poor to supervise safely

---

## 4. Fault detection and response

### 4.1 Sensor and power faults

| Condition | Detection | Response |
|-----------|-----------|----------|
| GNSS stale | No new fix for `gnss_stale_timeout_s` | Critical; failsafe stop (`SAFE_HOLD`) |
| GNSS missing | No fix observed | Warning, then critical |
| Battery warning | ≤ `battery_warning_threshold_v` (21.0 V) | Warning/degraded |
| Battery critical | ≤ `battery_critical_threshold_v` (19.5 V) | `RETURN_HOME` if home/navigation valid, else `SAFE_HOLD` |
| Thruster fault | Driver health / command failure | `RETURN_HOME` if navigation valid, else `SAFE_HOLD` |
| CPU over-temperature | Host health threshold | Warning then safe hold |
| Low storage | Host health threshold | Warning then safe hold |
| Mission timeout | `max_mission_duration_s` | Stop/return according to policy |

The executor deliberately does **not** attempt to return home on GNSS loss:
without a fix the boat cannot steer. It holds safely and waits.

### 4.2 Link loss

`boat_pi/src/usv/safety/link_watchdog.py` tracks the age of ground-station
contact.

- Contact younger than `heartbeat_timeout_s` → `CONNECTED`.
- Contact older than `heartbeat_timeout_s` → `DEGRADED`.
- Contact older than `link_loss_timeout_s` → loss action fires once and latches.

Configured in `boat_pi/config/link.yaml`:

```yaml
link:
  heartbeat_timeout_s: 2.0
  link_loss_timeout_s: 6.0
  loss_action: safe_hold       # safe_hold | return_home | continue
  require_link_before_arm: true
  max_unattended_s: 0.0
```

`RETURN_HOME` is automatically downgraded to `safe_hold` if no valid home
position or GNSS fix is available. The boat never keeps applying the last motor
command when the link drops.

### 4.3 Command integrity

- UDP commands carry a protocol version, sequence number and timestamp.
- The boat ACKs commands; the screen retransmits with a retry budget.
- Duplicate `START` is a no-op, not a second arm.
- Stale/duplicate safety commands are still ACKed safely.
- Malformed envelopes are rejected.
- File names are sanitised; path traversal is rejected.
- KML uploads are size-limited and SHA-256 verified.

### 4.4 Attended manual control

Manual control is an explicit, bounded mode, not a hidden override:

- The console must send `MANUAL` first. If a mission is running, the boat
  issues `SAFE_HOLD`, waits for the mission thread to release the thrusters,
  then starts its manual loop. `SAFE_HOLD` is terminal: `RESUME` cannot
  continue that mission, and a later `START` builds a fresh executor and runs
  from waypoint 0. Manual takeover therefore **terminates** the survey rather
  than pausing it.
- While manual control is active the mission executor is not running, so its
  automatic battery and GNSS safety rules are not evaluated. The link watchdog
  (`loss_action`) and the manual setpoint timeout still apply.
- `MANUAL_CONTROL` carries only `throttle_pct` / `steering_pct` in
  `[-100, +100]`. Both Pis clamp to `manual_max_throttle_pct` and
  `manual_max_steering_pct`; the boat ramps toward the request at
  `manual_ramp_rate_pct_per_s` instead of stepping.
- Setpoints are **not retransmitted**. Only the newest value is sent, at
  `manual_send_hz`; a lost setpoint is superseded by the next one.
- If no fresh setpoint arrives within `manual_command_timeout_s` (default
  1 s), the boat zeroes thrust and reports `MANUAL CONTROL TIMED OUT`.
- `AUTO` releases manual control. `PAUSE`, `HOLD`, `RETURN_HOME` and `ABORT`
  also leave manual control, so an autonomous or safety verb can never fight
  the manual loop for the thrusters.
- Losing the ground-station link leaves manual control before the configured
  `loss_action` is applied.

---

## 5. Safe shutdown

On every exit path (`main.py` finally block):

1. The telemetry sampler is stopped.
2. Thrusters are commanded to stop.
3. The thrusters are disabled if the driver supports it.
4. The mission summary and JSON report are finalised.
5. The application shuts down its link, camera and logs.

A crash handler also attempts an emergency stop and prints a traceback. If the
Pi itself has failed, cut drive power at the battery/master switch.

---

## 6. Data preservation

- Append-only, fsync'd structured logs.
- SQLite in WAL mode for crash-safe mission data.
- Telemetry CSV plus periodic database snapshots.
- Summary and JSON report written even when the mission aborts.
- The screen keeps its own event log and telemetry recorder.

---

## 7. Safety review checklist

Before every powered deployment:

- [ ] Propellers clear of people and objects.
- [ ] `require_link_before_arm` is `true` for attended remote operation.
- [ ] `loss_action` is appropriate for the site (`safe_hold` for confined water).
- [ ] Battery thresholds match the pack.
- [ ] GNSS fix quality and HDG/heading source verified.
- [ ] Arm gesture and countdown tested with thrusters disconnected.
- [ ] PAUSE, HOLD, RETURN_HOME and ABORT tested at low speed.
- [ ] Link-loss test performed by powering off the screen.
- [ ] Recovery boat/observer briefed.

Do **not** disable the arm interlock or the link gate to “make testing easier”
on or near water.
