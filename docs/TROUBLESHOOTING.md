# Troubleshooting

Common symptoms for the simulation environment first, then hardware-adjacent
items (marked with the honest status). If your issue is not here, check the
logs at `logs/usv.log` and the last report JSON.

## Simulation

### `ModuleNotFoundError: usv`
`src/` is not on `sys.path`.
→ Run from the repo root (`main.py` and `conftest.py` add `src/` themselves),
  or `set PYTHONPATH=src` for other invocations. Verify:
`python -c "import usv; print(usv.__version__)"`.

### Mission ends in `RUNNING`, never `COMPLETED`
The `--max-steps` budget ran out. The simulated vehicle cruises ~2 m/s with
GNSS noise; dense grids need more ticks.
→ Raise `--max-steps` or widen `--line-spacing`. See the "Troubleshooting"
  section of the README.

### `GISError: No polygon coordinates found`
The KML has no `<Polygon><outerBoundaryIs><LinearRing><coordinates>`.
→ Check the file structure; only the first Polygon's outer boundary is read.

### `MissionValidationError` on load
The boundary has <3 unique vertices, is degenerate, or erodes to empty under
`boundary_margin_m`.
→ Fix or reduce the margin; the planner is the area's geometry authority.

### Wrenching `actual_track_length_m` ≫ `planned_track_length_m`
**Expected.** The raw-track metric accumulates per-fix GNSS noise (1 m std dev
at 10 Hz). These are distinct, explicitly-reported metrics; see
`USER_GUIDE.md` §7. This is not a bug in navigation; it is the raw-vs-planned
policy made visible.

### `coverage_pct` below 100% after a complete mission
Covered area is the shoelace of the raw track, which jitters and can overlap
itself. It is a software proxy; the true swath coverage needs a physically
measured swath width.

### Report or log not written
Ensure `output/` / `logs/` exist (the app creates them) and are writable; the
DB path defaults to `database/usv.db` (`config/database.*`).

### Simulation results vary run to run
The sim is deterministic **only** when the config seed and mission are the
same and the UI does not probe sensors (it doesn't — it consumes executor
snapshots). If you changed `simulation.seed`, replanning changes the mission
UUID but not the seeded statistics.

## CLI

### `--hardware-test` returns non-zero
A subsystem reported unhealthy or no readback. With `--simulate` this means the
simulated HAL is unhealthy (rare); on a real build it means a driver is failing
on the device (drivers are shipped but **unvalidated** on physical hardware).
Exit 0 = all simulated HAL checks pass — **not** a physical bench result.

## Hardware (honest status: NOT YET VALIDATED)

> Every item below records a known-unknown. Nothing here describes behaviour
> that has been observed on the real Raspberry Pi build. See
> `HARDWARE_ASSUMPTIONS.md` for the full parameter table and
> `TODO(HARDWARE_VALIDATION)` markers in code.

| Symptom (anticipated) | Likely cause | Action |
|---|---|---|
| No GNSS fix on serial | wrong baud / device path | verify with a serial terminal; confirm NMEA strings |
| ESC does not respond | control signal not servo-PWM | confirm the ESC's actual control interface |
| Motor spins wrong way | wiring/invert flag | bench-test `motor_invert_*`, never assume |
| Depth reads garbage | echo protocol mismatch | identify the sensor protocol, implement it |
| Battery voltage reads wrong | I2C addr/registers wrong | confirm the part and registers |
| Heading unreliable at rest | no magnetometer | add a compass; GNSS course is invalid at rest |

## Still stuck
Open an issue with: Python version, `pip list`, the exact command run, the tail
of `logs/usv.log`, and the report JSON if any.