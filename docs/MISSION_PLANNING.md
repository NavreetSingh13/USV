# Mission Planning

How a KML boundary becomes a waypoint mission, the planner options, the
outputs, and honest limitations.

## 1. Pipeline

```
missions/input/<boundary>.kml
  -> parse_kml_polygon        (gis/kml_io.py)      first Polygon outer ring
  -> validate_and_repair_polygon                    (gis/validation.py)
       -> plan_lawnmower_path (mission/planner.py)  generates waypoints
  -> write_mission_kml         (gis/kml_io.py)      missions/planned/<id>.kml
  -> Application.load_mission_from_kml
```

## 2. Planner algorithm

All geometry is computed in a local metre frame (equirectangular, anchored at
the boundary centroid) so line spacing is accurate in metres.

1. **Margin**: the boundary may be eroded inward by `mission.boundary_margin_m`
   (shapely `buffer(-margin)` when available; a shrink-toward-centroid
   approximation otherwise). A margin large enough to erode the boundary to
   empty raises `MissionValidationError`.
2. **Orientation**: the grid is rotated by `-survey_orientation_deg` so survey
   lines run perpendicular to that heading; 0 = west-to-east boustrophedon.
3. **Rows**: step from min to max cross-track extent by `line_spacing_m`; for
   each row take the polygon's [entry, exit] crossings.
4. **Boustrophedon**: alternate row direction so the vehicle scans in
   continuous passes.
5. Waypoints are tagged `leg_type="survey"` (even index) / `"transit"` (odd).

Output `Mission` carries `survey_orientation_deg` and `boundary_margin_m` for
traceability.

Declared in `MissionConfig`:

| Key | Default | Effect |
|---|---|---|
| `line_spacing_m` | 5.0 | cross-track distance between lines |
| `survey_orientation_deg` | 0.0 | grid rotation (deg, clockwise) |
| `boundary_margin_m` | 2.0 | inward standoff from the boundary |
| `planned_speed_mps` | 1.5 | commanded survey speed |
| `waypoint_capture_radius_m` | 1.5 | capture tolerance per waypoint |
| `turn_radius_m` | 3.0 | planning-only; not enforced in sim tracks |
| `min_segment_length_m` | 5.0 | planning-only |

## 3. Previewing without running

```bash
python scripts/load_mission.py missions/input/boundary.kml --line-spacing 10
# writes missions/planned/<id>.kml — inspect in Google Earth
```

## 4. Sizing a mission (`--max-steps`)

The sim vehicles cruises ~2 m/s (~20 m per 10 s). A rough budget:
total track ≈ `planned_track_length_m`; steps ≈ `track / (speed*dt)` plus
turns. Sample values with the bundled boundary:

| grid | line spacing (m) | waypoints | rough steps to COMPLETE |
|---|---|---|---|
| small | 5 | dense | > 60,000 |
| small | 15 | ~8 | ~30,000 |
| small | 50 | 8 | ~20,000 |

For real surveys, plan far fewer lines or raise the budget accordingly.

## 5. Honest limitations

- Rasterization uses per-row [entry, exit] crossings; highly concave or
  multiply-concave boundaries get their extreme-span coverage, not a
  decomposed shape. Suite for convex-ish bays/uniform cove surveys.
- `turn_radius_m` and `min_segment_length_m` are recorded but the generated
  tracks are straight-line waypoint chains; no turn shaping is applied.
- No obstacle avoidance, no current-aware planning, no no-entry zones.
- `planned_track_length_m` is plan geometry only — the raw track will exceed
  it (see NAVIGATION.md §5).