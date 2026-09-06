# Testing

This document describes the automated test suite, how to run it, what each
layer proves, and what it does **not** prove. Measured evidence is in
`VERIFICATION_REPORT.md`.

## 1. Running the suite

From the repo root (in the venv):

```bash
python -m pytest tests/ -q                 # full suite
python -m pytest tests/unit -q             # pure-logic unit tests
python -m pytest tests/integration -q      # executor <-> simulated HAL
python -m pytest tests/simulation -q       # full Application end-to-end
```

Static analysis:

```bash
python -m ruff check .
python -m black --check .
python -m mypy src
```

Coverage:

```bash
python -m pytest --cov=usv tests/ -q
```

## 2. Test layers

| Layer | What it proves | Not proving |
|---|---|---|
| `unit/` | Pure logic: PID, mixer, geometry, watchdog, failsafe lifecycle, safety manager, home acquisition, GIS/KML, area/coords, persistence, UI, telemetry, camera, report statistics, planner orientation/margin, CLI parse/hardware-test | Any hardware behaviour |
| `integration/` | Mission executor against simulated HAL: lifecycle to RUNNING, E-stop safe-hold, GNSS/echo/battery failsafes, **automatic return-home on battery-critical/thruster faults**, deterministic fault-injection step-counts | Physical timings |
| `simulation/` | Full `Application` and the real `main.py` GUI/headless workflow: KML → validate → plan → home → arm → run → report; **bit-identical statistics across seeds/threads** | Water physics |

## 3. Determinism explained

The simulated hardware gives every subsystem its own RNG stream, each seeded
from the master `simulation.seed` (`hal/simulated.py`):

- GNSS position noise: `seed + 1`
- Compass heading noise: `seed + 2`
- HDOP noise: `seed + 3`

The control loop is the **only reader** of the GNSS/compass sensors; the
UI/telemetry threads consume the executor's cached snapshot (`last_gnss`,
`last_heading`) rather than probing the device. This makes a full mission
reproducible bit-for-bit and mirrors the single-reader discipline required on
real serial/I2C buses.

**Guarantee:** `python main.py --simulate --headless --boundary
missions/input/sample_survey.kml --line-spacing 50 --max-steps 60000` produces
identical statistics when re-run, provided the config (seed, mission) is
unchanged. Verified by `tests/simulation/test_deterministic_sim.py`.

The exact entry-point workflow used in GUI/headless mode is also covered by
`tests/simulation/test_main_workflow.py` (KML dialog wired on the tkinter main
thread, mission on a background thread, mission CSVs written with the right
mission ID, and a clean abort when no KML is chosen).

## 4. Fault injection

Faults are injected by setting flags on `SimulatedHardware`:

| Flag | Effect | Covered by |
|---|---|---|
| `inject_gnss_fault` | GNSS returns `None` | integration (failsafe) |
| `inject_echo_fault` | echo returns `None` → watchdog timeout | integration |
| `inject_estop` | E-stop triggered | integration |
| `inject_battery_low` | battery voltage → 19 V | integration (returns home) |
| `inject_thruster_fault` | thrusters report unhealthy | integration (returns home) |
| `inject_heading_fault` | compass returns `None` | simulation |
| `inject_camera_fault` | camera capture `None` | unit |

Every failsafe reaction is asserted to reach `FAILSAFE`/`SAFE_HOLD` (GNSS,
E-stop, or no-home breakdowns) or `RETURNING_HOME` (navigable critical faults
with a known home) and to zero thrust. Determinism of the reaction step-count
is also asserted.

## 5. What the tests deliberately do NOT assert

- No test disables a safety check to make another test pass.
- No test asserts real-hardware behaviour; everything is SOFTWARE/SIMULATED.
- The simulated vehicle has simplified kinematics; no test claims water-grade
  control performance, and no test tuned PID gains for water.

## 6. Test hygiene rules (for contributors)

1. Run the **unmodified** existing suite before adding code.
2. Add at least one test per behaviour change; negative and boundary cases.
3. Keep the sim deterministic: never read a simulated sensor from a second
   thread; consume executor snapshots instead.
4. Static analysis must stay green: `ruff`, `black --check`, `mypy`.
5. Never weaken an assertion; if a test is wrong, fix the code or the test's
   assumption deliberately and document why in the commit message.