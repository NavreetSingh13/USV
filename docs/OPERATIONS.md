# Operating Procedure (Layman's Guide)

This is the day-to-day procedure for a two-Pi survey. It assumes the hardware
has already passed the bench checks in [`HARDWARE_SETUP.md`](HARDWARE_SETUP.md)
and the software has been installed as described in
[`DEPLOYMENT.md`](DEPLOYMENT.md).

> **Before every powered session:** propellers clear, drive-power cut within
> reach, observer briefed, recovery plan agreed.

---

## 1. Prepare the survey boundary

The boundary is a **KML polygon**:

- WGS84 latitude/longitude coordinates
- closed polygon (first and last point match)
- no self-intersections
- one survey area per file
- keep the file under 2 MB

On the boat, boundaries live in `boat_pi/missions/input/`. When using the
screen, upload the KML from the operator interface; the boat stores it in
`boat_pi/missions/inbound/`.

Validate a boundary in advance without moving the boat:

```bash
cd boat_pi
python scripts/load_mission.py missions/input/survey.kml --line-spacing 5
```

---

## 2. Power-on sequence

1. Place the boat in the water or on the bench, restrained.
2. Confirm the area is clear and the drive-power cut is accessible.
3. Power the boat Pi and wait for it to boot. The boat service
   (`install_service.sh`) starts `--remote --headless` automatically.
4. Power on the screen Pi and wait for the kiosk. The desktop autostart
   (`install_autostart.sh`, with desktop auto-login) opens it by itself.
5. Confirm the screen shows `LINK UP` and moving telemetry (GNSS, battery,
   heading). If the link is down, see [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md).

Neither Pi needs a monitor or a terminal. If they are on a new network, open
**USV Wi-Fi Setup** on the screen Pi and pick the SSID; the Pis find each other
by mDNS (`usv-boat.local` / `usv-screen.local`) or by the first packet either
one sends (`boat_host: auto`, `ground_host: auto`).

Manual start, only for bench work:

```bash
cd /home/pi/usv/boat_pi && python main.py --no-simulate --remote
cd /home/pi/usv/screen_pi && python main.py
```

---

## 3. Load the mission

1. On the screen, choose **Load Mission**.
2. Select an uploaded KML or upload a new boundary.
3. Wait for the boat to validate the polygon and return the lawnmower plan.
4. Review the map:
   - planned track and waypoint count
   - line spacing (default 5 m)
   - distance and estimated duration
   - no waypoint outside the intended area
5. If the plan is wrong, fix the KML and reload. Do not arm.

---

## 4. Pre-arm checks

The screen and boat must both agree it is safe to arm:

- [ ] Link is `UP` and telemetry is fresh
- [ ] GNSS fix quality and satellite count are acceptable
- [ ] Battery is above the warning/critical thresholds
- [ ] Thrusters report healthy
- [ ] Mission loaded and home position acquired
- [ ] No active alarm
- [ ] Link margin/airtime budget is `OK`
- [ ] The area is clear of people, swimmers, lines and obstructions

If any item is not green, do not force an arm. Resolve the cause.

---

## 5. ARM and start

1. Press and **hold START for 1.5 seconds**.
2. The screen shows a **3-second countdown**.
3. When it reaches zero, the boat arms and begins the mission.

Important behaviour:

- Letting go **during the 1.5 s hold** cancels the gesture.
- Letting go **after the hold completes** does not cancel the countdown.
- Pressing `HOLD`, `ABORT` or `RETURN_HOME`, losing the link, or an active
  alarm cancels the countdown.
- The countdown fires automatically at zero; there is no hidden confirmation.

---

## 6. Monitor the mission

Watch the screen:

| Panel | What to check |
|-------|---------------|
| Map | Boat follows the planned lines; no drift outside the area |
| Progress | Waypoint N of M is advancing |
| Battery | Voltage above warning; current not abnormal |
| Video | Camera feed live (if fitted) |
| Link | `UP`, margin acceptable, no growing airtime loss |
| Events | No repeated faults or rejected commands |

Keep the drive-power cut and the operator controls available at all times.
Do not stand between the boat and the shore, and do not enter the water after a
boat that is still armed.

---

## 7. Emergency actions

| Situation | Action |
|-----------|--------|
| Person or obstruction in the path | **ABORT** immediately |
| Need to stop temporarily | **PAUSE** (resumable) |
| Unconditional stop in place | **HOLD** (not resumable) |
| Need the boat back | **RETURN_HOME** |
| Link degraded but present | Stop the mission; bring the boat closer |
| Link lost | Wait: the boat executes `loss_action` on its own; follow the recovery plan |
| Battery critical | Mission should auto-return; be ready to recover manually |
| Need to steer the boat by hand | **TAKE MANUAL**, then THR/STEER; **STOP** zeroes it |
| Boat behaviour is unsafe | Cut drive power at the battery/master switch / recovery boat |

Emergency commands are never blocked by the ARM interlock. `ABORT` has the
highest priority and uses the most aggressive retry policy.

### Attended manual control

The manual bar sits above the six mission buttons:

1. Press **TAKE MANUAL**. The boat enters manual mode.
2. Use **THR −/+** and **STEER ◀/▶** to change the setpoint. **STOP** zeroes it.
3. Press **RELEASE (AUTO)** to hand control back to the autonomous stack.

> **TAKE MANUAL ends an active mission.** The boat issues `SAFE_HOLD`, waits
> for the mission thread to stop, then starts the manual loop. `SAFE_HOLD` is
> terminal, so **RESUME cannot continue that mission**. To survey again after
> manual control, press **START**; the boat builds a fresh plan executor and
> runs from waypoint 0. Plan to re-fly the whole area, not just the remainder.

Manual control is bounded and self-stopping: the console sends the newest
setpoint at `manual_send_hz`, and if that stream stops for
`manual_command_timeout_s` the boat stops on its own. Any `PAUSE`, `HOLD`,
`RETURN_HOME` or `ABORT` also leaves manual mode. If the boat reports
`MANUAL CONTROL TIMED OUT`, press **TAKE MANUAL** again.

While manual control is active the mission executor is not running, so its
automatic battery/GNSS safety rules are **not** being evaluated. The link
watchdog and the manual setpoint timeout still are; keep the boat in sight and
keep the drive-power cut within reach.

---

## 8. Mission completion

On completion the boat:

1. Stops and disables the thrusters.
2. Writes the telemetry CSV and summary CSV.
3. Writes the JSON mission report.
4. Leaves the planned KML in `boat_pi/missions/planned/`.

The screen can download the mission products and shows the final state. If the
mission ended in `ABORTED`, `SAFE_HOLD` or `RETURNING_HOME`, review the event
log before the next run.

---

## 9. Shutdown

```bash
# Boat (if running in a terminal)
Ctrl+C

# Boat service
sudo systemctl stop usv-boat

# Screen kiosk: close the window (or log out of the desktop session).
# It is launched by the desktop autostart, not by usv-screen.service.
# If you deliberately installed the optional systemd unit instead:
sudo systemctl stop usv-screen
```

Then:

1. Confirm thrusters are stopped/disarmed.
2. Switch off drive power at the battery/master switch.
3. Power down the Pis cleanly (`sudo shutdown -h now`) before removing power.
4. Retrieve the data:

```bash
cd /home/pi/usv/boat_pi
ls output/csv output/reports
```

Expected products:

```text
output/csv/<mission_id>/telemetry.csv
output/csv/<mission_id>/waypoints.csv
output/csv/<mission_id>/summary.csv
output/reports/<mission_id>.json
missions/planned/<mission_id>.kml
```

---

## 10. After the session

- Copy the mission data off both Pis.
- Review the JSON report and event log for faults.
- Recharge and inspect the battery, ESCs and wiring.
- Rinse the thrusters and hull according to the hardware instructions.
- Record anything unusual before the next run.
- Do not reuse a boundary or PID tuning that produced poor track following
  without reviewing the telemetry.

---

## 11. What “good” looks like

- The boat tracks the lawnmower lines with small, stable cross-track error.
- Turns are deliberate, not oscillatory.
- Battery current stays within the expected range.
- Link margin stays above the warning threshold for the whole mission.
- No repeated rejected commands, failsafe transitions or watchdog restarts.

If any of these is not true, stop and investigate before increasing distance,
speed or mission length.
