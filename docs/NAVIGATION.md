# Navigation

Describes how the vehicle navigates: geometry, heading source, waypoint logic,
home acquisition, returns, and the honest limits of the current design.

## 1. Coordinate model

All navigation is in WGS84 lat/lon (`EPSG:4326`). Distances use haversine
(`usv/navigation/geometry.py`, gis `haversine_m`). Area and planner geometry
use a local equirectangular metre frame anchored at the survey centroid
(`gis/coords._local_meters_per_deg`, `polygon_area_m2`).

## 2. Heading source

- If a compass is fitted (`CompassInterface`), its heading is used.
- Otherwise the executor falls back to **GNSS course over ground**
  (`fix.course_deg`). This is **invalid at or near zero speed** (no coherent
  course vector). The build expects a real magnetometer; see
  `HARDWARE_ASSUMPTIONS.md §6`.

## 3. Control loop (per `executor.step`)

At the configured rate (default 10 Hz):

1. Update elapsed time (sim clock = elapsed; real clock = loop dt).
2. Read battery → evaluate safety rules.
3. E-stop? → zero thrust, `SAFE_HOLD`.
4. Not in RUNNING/DEGRADED/RETURNING_HOME → no motion.
5. Read GNSS, echo; heartbeat/watchdog them.
6. Compute raw track length (metric = `actual_track_length_m`).
7. Target selection:
   - Return-home: steer toward home; arrival within `return_home_tolerance_m`
     → `COMPLETED`.
   - Survey: steer toward current waypoint; within
     `waypoint_capture_radius_m` → advance.
8. Heading error → PID → differential thrust mix (`_mix`), clamp ±100%.
9. Speed: feed-forward `commanded/max*100` + speed-PID trim (`_speed_to_forward`).

## 4. Home acquisition

`HomeAcquisitor` collects GNSS samples (min count, min satellites, max HDOP,
max duration), computes the mean and std dev, and returns a valid home only if
std dev ≤ `max_std_dev_m`. Home is never taken from a single packet.
Simulated home std dev ~1.5 m with the default 1 m noise model.

## 5. Navigation metrics — explicit policy

| Metric | Definition | Caveat |
|---|---|---|
| `planned_track_length_m` | sum of haversine legs of the planned waypoint path | pure plan geometry |
| `actual_track_length_m` | cumulative distance between consecutive raw GNSS fixes | **includes sensor noise** — inflated relative to planned |
| `planned_area_m2` | polygon area of the boundary | plan geometry |
| `covered_area_m2` | shoelace area of the raw traversed track | proxy; true swath width is a hardware measurement |

These are deliberately separate; navigation does **not** mix raw distance into
control decisions. The waypoint capture logic uses positions, not distance
metrics.

## 6. Known limitations

- No filter on GNSS fixes: `actual_*` metrics and the shoelace area inherit
  full noise. A position filter (e.g. simple moving average or a proper EKF)
  is a **recommended future work item**; none is shipped.
- No dead reckoning when GNSS drops; the vehicle simply fails safe.
- Planner rasterization picks the [entry, exit] crossing per row; concave
  boundaries are covered by the span between extreme crossings (documented
  simplification).
- Water current, windage, and hull dynamics are absent from the sim; no
  guidance gain is water-validated.