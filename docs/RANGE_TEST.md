# Range Test and Link Budget

The link is the operator's only view of the boat. Range testing is therefore a
safety activity, not a demo: it must be progressive, attended, and stopped when
the margin becomes marginal.

The application works identically over ordinary Wi-Fi and Wi-Fi HaLow. HaLow
(802.11ah) trades throughput for range; plan the video bitrate accordingly.

---

## 1. Link budget basics

The screen's `kiosk/budget.py` estimates whether the configured streams fit the
available link. It reports `OK`, `TIGHT`, `OVER` or `UNKNOWN`.

Configure the expected capacity and video assumptions in
`screen_pi/config/screen.yaml`:

```yaml
screen:
  video_assume_fps: 10.0
  video_assume_width: 320
  video_assume_quality: 50
  link_budget_kbps: 1500.0
  video_budget_pct: 60.0
```

Approximate stream costs:

| Stream | Typical rate |
|--------|--------------|
| Telemetry (2–5 Hz, JSON) | 2–5 kbps |
| Commands + ACKs | <1 kbps |
| Video (3 fps, 320×240, Q40) | ~150–250 kbps |
| Video (8 fps, 320×240, Q50) | ~400–600 kbps |
| File transfer (occasional KML) | bursty |

HaLow at 1 MHz / MCS 10 typically provides hundreds of kbps, not Mbps. Keep
the total well below the measured capacity; the budget monitor intentionally
reserves headroom for retransmissions.

---

## 2. Before the range test

- [ ] Boat and screen on the same radio network (`boat_host`/`ground_host: auto` is fine).
- [ ] Boat `config/link.yaml` and screen `config/ground_station.yaml` match.
- [ ] `python screen_pi/main.py --dry-run` reports a sane budget.
- [ ] Boat is in `--remote` mode, disarmed, and on a bench or restrained.
- [ ] Video configured for the expected range (lower fps/quality for HaLow).
- [ ] Recovery plan, observer and transport in place.
- [ ] Battery checked; drive-power cut accessible.

---

## 3. Progressive test procedure

Do not start at maximum range.

### Stage 0 — same desk / same room

1. Start the boat in `--remote` mode.
2. Start the screen headless or windowed.
3. Confirm `LINK UP`, fresh telemetry and video.
4. Record latency, packet loss and budget verdict.
5. Send a safety command that does not move the boat (`REQUEST_STATUS`, or
   `HOLD` with thrusters disconnected) and confirm the ACK.

### Stage 1 — 10–50 m, line of sight

- Move the screen away in steps.
- At each step record:
  - link state and RSSI
  - round-trip time
  - telemetry age
  - video fps/quality
  - budget verdict
- Confirm commands still ACK within the configured timeout.

### Stage 2 — 100–300 m

- Keep line of sight where possible.
- Reduce video to 3 fps / 320 px / Q40 if the budget goes `TIGHT`.
- Watch for `DEGRADED` transitions; they are the early warning.
- Do not continue if safety-command ACKs become unreliable.

### Stage 3 — 500 m to ~1 km (HaLow)

- Only with a clear test area, recovery boat and observer.
- Keep the boat disarmed for link-only tests.
- Record the distance at which:
  - the link first reports `DEGRADED`
  - telemetry becomes stale
  - video drops
  - safety commands still succeed
- Set the operational limit well inside the first degradation point.

### Stage 4 — operational profile

Repeat at the intended survey distance with the intended video settings and a
short mission. Confirm the budget and link state for the full duration.

---

## 4. What to record

```text
Date/time:
Radio/interface:
Antenna height/orientation:
Boat and screen firmware/software versions:
Distance steps:
  distance | link state | RSSI | RTT | tlm age | video fps | budget | notes
Safety-command ACK at each step:
Observed degradation distance:
Operational limit chosen:
```

Save the results with the deployment records. Radio behaviour changes with
antenna height, hull orientation, tide, vegetation and interference.

---

## 5. Interpreting results

| Observation | Meaning | Action |
|-------------|---------|--------|
| `OK` budget, `UP` link | Healthy margin | Continue |
| `TIGHT` budget | Little headroom | Lower video fps/quality or reduce distance |
| `OVER` budget | Streams exceed capacity | Do not operate; reduce load |
| `UNKNOWN` | Not enough samples yet | Wait for telemetry/video |
| `DEGRADED` link | Late contact or loss | Stop increasing range; improve link |
| Stale telemetry | Boat not reporting | Do not arm; diagnose |
| Safety ACK failures | Unsafe supervision | Stop; get closer |

Treat the first `DEGRADED` as the practical limit, not the point at which the
link finally drops.

---

## 6. HaLow-specific notes

- Use a 1 MHz channel for maximum range; wider channels increase throughput
  but reduce sensitivity.
- MCS 10 is the highest rate; lower MCS can improve robustness at range.
- Set `telemetry_rate_hz: 2.0` and `link_loss_timeout_s: 10.0` for HaLow.
- Reduce video to 3 fps, 320 px wide, quality ≈40.
- Verify the regulatory domain and allowed channels before transmitting.
- Check `iw dev` and `iw phy` for actual 802.11ah capability; a normal Wi-Fi
  adapter will not reach 1 km.

---

## 7. Failure behaviour during the test

If the link is lost:

1. Do **not** chase the boat.
2. The boat executes its configured `loss_action`:
   - `safe_hold` (default) — zero thrust, hold position
   - `return_home` — navigate to the acquired home, if navigation is valid
   - `continue` — only for attended/autonomous profiles
3. Follow the recovery plan.
4. Record the distance, time and link state at failure.
5. Inspect the boat's event log after recovery.

If the screen's RX loop appears wedged after a boat restart, update to the
current code: transient `WSAECONNRESET`/`OSError` is now ignored and the loop
continues.
