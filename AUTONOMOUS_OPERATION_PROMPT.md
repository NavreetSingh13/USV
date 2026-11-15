# Autonomous Operation — One-Page Checklist

This is the short field card. The full procedure is in
[`docs/OPERATIONS.md`](docs/OPERATIONS.md); safety details are in
[`docs/SAFETY.md`](docs/SAFETY.md).

> **Software status:** automated simulation/integration tests pass. Hardware-in-
> the-loop and on-water validation are **not** claimed and must be completed on
> the physical boat before commercial operation.

---

## Before power-on

- [ ] Propellers clear; boat restrained or in clear water.
- [ ] Drive-power cut accessible and tested under load.
- [ ] Battery charged; voltage/current monitor verified.
- [ ] GNSS antenna has sky view; fix quality acceptable.
- [ ] Camera fitted or intentionally absent.
- [ ] Screen Pi charged/powered, touchscreen working.
- [ ] Survey KML validated (closed WGS84 polygon, no self-intersection).
- [ ] Recovery boat/observer briefed.

---

## Start the system

```bash
# Boat Pi — stream telemetry/video and wait for the operator
cd /home/pi/usv/boat_pi
python main.py --no-simulate --remote

# Screen Pi — kiosk (or service)
cd /home/pi/usv/screen_pi
python main.py
```

Expected: screen shows `LINK UP`, fresh GNSS/battery telemetry, and video if
fitted. If the link is down, stop and troubleshoot; do not arm blind.

---

## Load a mission

1. Choose an uploaded KML or upload a new boundary.
2. Wait for the lawnmower plan.
3. Review the track, line spacing, waypoint count and estimated duration.
4. Confirm the area is clear.

---

## Arm

1. Confirm all pre-arm checks are green: link, GNSS, battery, thrusters,
   mission, home, no alarms, link budget `OK`.
2. Press and **hold START for 1.5 s**.
3. The **3 s countdown** starts.
4. At zero the boat arms and begins the mission.

If the countdown cancels, read the block reason: HOLD/ABORT/RTH, link loss or
an active alarm will cancel it.

---

## Monitor

Watch: map/track, waypoint progress, battery, video, link margin, airtime
budget and the event log. Keep the drive-power cut and operator controls
available at all times.

---

## Emergency actions

| Action | Effect | Resumable? |
|--------|--------|------------|
| **ABORT** | Zero thrust, terminate mission | No |
| **HOLD** | Unconditional stop in place | No |
| **PAUSE** | Stop thrust, hold position | Yes, with RESUME |
| **RETURN_HOME** | Navigate to acquired home | Yes, PAUSE cancels |

Safety commands are never blocked by the ARM interlock.

If the link is lost, do **not** chase the boat. It executes its configured
`loss_action` (`safe_hold` by default) and waits for recovery.

---

## Finish

1. Confirm thrusters stopped/disarmed.
2. Stop the applications or services.
3. Power down the Pis cleanly.
4. Copy the data:

```text
boat_pi/output/csv/<mission_id>/telemetry.csv
boat_pi/output/csv/<mission_id>/waypoints.csv
boat_pi/output/csv/<mission_id>/summary.csv
boat_pi/output/reports/<mission_id>.json
boat_pi/missions/planned/<mission_id>.kml
```

5. Review faults and link behaviour before the next run.

---

## Never do this

- Never test thrust with propellers fitted on a bench.
- Never disable the arm interlock or link gate on water to “make it easier”.
- Never rely on unit tests as evidence of water readiness.
