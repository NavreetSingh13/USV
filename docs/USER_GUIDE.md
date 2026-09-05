# USV User Guide

This guide covers installing, configuring, planning, and running a survey
mission with the autonomous bathymetry USV software stack. **Everything in
this guide runs in simulation** — see `HARDWARE_READINESS.md` for the
(honest, incomplete) path to real hardware.

## 1. Prerequisites

- Python **3.10+** (tested on 3.14).
- Git.
- 20 MB disk; the sim writes logs, reports, and a small SQLite DB.

No physical hardware is required to follow this guide.

## 2. Install

```bash
cd USV
python -m venv .venv
.venv\Scripts\activate            # Windows
# source .venv/bin/activate       # Linux/macOS
pip install -e ".[dev]"
```

Verify:

```bash
python -c "import usv; print(usv.__version__)"
```

You now have both `python main.py` and the `usv-run` console script.

## 3. Create a survey boundary

Place a KML file with a **single Polygon outer boundary** in
`missions/input/`. Example (`missions/input/sample_survey.kml`):

```xml
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document><Placemark><Polygon><outerBoundaryIs><LinearRing><coordinates>
  -122.4790,37.8195,0
  -122.4770,37.8195,0
  -122.4770,37.8210,0
  -122.4790,37.8210,0
  -122.4790,37.8195,0
  </coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></Document>
</kml>
```

Requirements: ≥ 3 unique vertices, valid (self-intersection is auto-repaired,
zero-area boundaries are rejected).

## 4. Configure

Base config: `config/default.yaml`. Section overrides live in sibling files
(e.g. `hardware.yaml`, `navigation.yaml`, `mission.yaml`, `safety.yaml`).

Key values:

| Key | Purpose | Default |
|---|---|---|
| `mission.line_spacing_m` | distance between survey lines (m) | 5.0 |
| `mission.planned_speed_mps` | commanded survey speed | 1.5 |
| `mission.survey_orientation_deg` | rotate survey grid (deg) | 0.0 |
| `mission.boundary_margin_m` | inset boundary inward (m) | 2.0 |
| `simulation.seed` | deterministic RNG seed | 42 |

> The defaults are simulation-safe, NOT field-safe. Field gains/protocols must
> come from bench/hardware validation (see `HARDWARE_ASSIMPTIONS.md`).

## 5. Preview a plan without running

```bash
python scripts/load_mission.py missions/input/sample_survey.kml --line-spacing 10
```

This writes the generated route to `missions/planned/<mission_id>.kml` for
inspection in Google Earth.

## 6. Run a simulated mission

```bash
python main.py --simulate --auto-start --headless \
  --boundary missions/input/sample_survey.kml --line-spacing 50 --max-steps 40000
```

Output:
- `logs/usv.log` — structured JSON event log
- `missions/planned/<id>.kml` — the planned route
- `output/reports/<id>.json` — the mission report (see §7)
- `database/usv.db` — SQLite record of mission, waypoints, depth, report

### Flags

| Flag | Meaning |
|---|---|
| `--simulate` | run against simulated HAL (default) |
| `--boundary <kml>` | boundary file (else interactive picker) |
| `--line-spacing <m>` | override line spacing |
| `--max-steps <n>` | cap control-loop iterations |
| `--dt <s>` | control-loop timestep |
| `--auto-start` | skip interactive confirmations |
| `--headless` | disable live UI |
| `--hardware-test` | run the HAL self-test table instead of a mission |
| `--config <yaml>` | base config file |

### Gotcha: mission ends in `RUNNING`

Raise `--max-steps`, or widen `--line-spacing`. The simulated vehicle drifts
~2 m/s; at 10 Hz and 1 m GNSS position noise, dense grids need more steps.

## 7. Reading the report

`output/reports/<id>.json` contains:

- `statistics.planned_area_m2` and `covered_area_m2` (+ `coverage_pct`)
- `statistics.planned_track_length_m` (route geometry) and
  `statistics.actual_track_length_m` (raw GNSS path — **inflated by sensor
  noise**; compare against planned, do not treat as nav accuracy)
- `statistics.num_waypoints_total/reached`, `survey_completion_pct`
- `statistics.num_depth_samples`, `avg_depth_m`, `mission_duration_s`
- `start_position`, `end_position`, `home_position`
- `software_version`, `config_schema_version`
- `final_state`, `faults[]`

## 8. Where to go next

- `docs/TESTING.md` — how to run and interpret the test suite
- `docs/HARDWARE_SETUP.md`, `docs/HARDWARE_READINESS.md` — real-hardware path
- `docs/SAFETY.md`, `docs/NAVIGATION.md`, `docs/MISSION_PLANNING.md`
- `docs/TROUBLESHOOTING.md`