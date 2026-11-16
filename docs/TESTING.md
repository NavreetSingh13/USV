# Testing and Verification

The automated suite is **simulation-first**: it verifies the software,
protocols, safety state machine and integration paths without commanding real
thrusters. Hardware-in-the-loop (HIL) and on-water tests are separate,
mandatory milestones that cannot be replaced by unit tests.

---

## 1. Test layout

| Location | Focus |
|----------|-------|
| `boat_pi/tests/unit/` | HAL contracts/drivers, GIS, planner, navigation, control, safety, persistence, UI, CLI |
| `boat_pi/tests/integration/` | Full six-phase workflow and simulated mission |
| `screen_pi/tests/` | Arm gate, supervisor, link RX, input map, budget, health, watchdog, config, UI, mission transfer |

The boat suite includes optional-hardware tests (DGPS/HaLow, camera absent,
battery percent optional) and a full simulated mission.

---

## 2. Run the suites

Run each suite from its own package directory so imports and config paths
resolve correctly.

```bash
# Boat
cd boat_pi
python -m pytest -q

# Screen
cd ../screen_pi
python -m pytest -q
```

Verbose or targeted runs:

```bash
cd boat_pi
python -m pytest tests/unit -v
python -m pytest tests/integration -v
python -m pytest -k failsafe -v

cd ../screen_pi
python -m pytest tests/test_armgate.py -v
python -m pytest tests/test_link_rx.py -v
```

---

## 3. Simulation modes

### 3.1 Full local boat workflow

```bash
cd boat_pi
python main.py --simulate --headless \
  --boundary missions/input/sample_survey.kml \
  --max-steps 80000
```

Expected:

- `[PHASE 1/6]` … `[PHASE 6/6]`
- `final state: COMPLETED`
- waypoint count reached equals the plan
- `output/csv/<id>/telemetry.csv`, `summary.csv`, `waypoints.csv`
- `output/reports/<id>.json`
- `missions/planned/<id>.kml`

`--max-steps` defaults to 60000. The sample mission needs about 80000 steps at
5 m spacing and `dt=0.1`; raise it if a longer boundary is used.

### 3.2 Hardware self-test in simulation

```bash
python main.py --simulate --hardware-test
```

This exercises the complete simulated instrument chain. It is a software check,
not a hardware check.

### 3.3 Link test with two processes

The shipped boat config has `require_link_before_arm: true`, so a local mission
fails pre-arm with `link:NEVER_SEEN` unless the screen is running. To test the
real link on one machine:

1. Copy `boat_pi/config` to a temporary directory.
2. Set `link.ground_host: 127.0.0.1` and `link.enabled: true`.
3. Start the boat:

```bash
cd boat_pi
python main.py --simulate --headless --remote --config <temp>/default.yaml
```

4. Start the screen:

```bash
cd screen_pi
python main.py --headless --duration 30 --boat-ip 127.0.0.1
```

Expected: the screen shows `LINK State: UP` and `BOAT State: READY`; the boat
reports `link=CONNECTED`. Kill the boat and the screen should degrade/drop
without its RX loop dying.

For a fully local mission without a link, use a temporary config with
`link.enabled: false` (pre-arm then skips the link gate).

### 3.4 Screen-only checks

```bash
cd screen_pi
python main.py --dry-run
python main.py --headless --duration 3
```

`--dry-run` validates config, paths and the link-budget plan without starting
threads. `--duration` is a bounded smoke test.

---

## 4. Protocol parity

The wire protocol is duplicated by design so each package is self-contained.
The copies must be identical.

```bash
python screen_pi/sync_protocol.py --check
```

If they differ after an intentional protocol change:

```bash
python screen_pi/sync_protocol.py          # boat -> screen
python screen_pi/sync_protocol.py --check
```

Do not edit `screen_pi/gslink/protocol.py` by hand; edit the boat copy and
sync.

---

## 5. Static analysis

```bash
# From the repository root
ruff check boat_pi screen_pi
ruff format --check boat_pi screen_pi     # if formatting is enforced

# Type checks
cd boat_pi
python -m mypy src/usv

cd ../screen_pi
python -m mypy            # mypy.ini limits files = kiosk
```

`black --check` can be used as an additional formatting gate:

```bash
black --check boat_pi screen_pi
```

The vendored `screen_pi/gslink/protocol.py` is excluded from `ruff` because it
is a byte-identical copy of the boat protocol; change the source and re-sync.

---

## 6. What the automated tests prove

They provide strong evidence for:

- Protocol encode/decode, version checks, ACK/retry and deduplication
- KML validation, coordinate transforms, lawnmower planning and waypoint math
- Home acquisition quality gates
- PID/thrust mixing and differential drive behaviour
- Failsafe transitions and forbidden-state rejection
- GNSS/battery rule evaluation and debounce
- Link watchdog loss actions and recovery
- Optional hardware being skipped without breaking the workflow
- CSV/SQLite/report persistence and mission statistics
- Screen arm-gate hold/countdown/cancel semantics
- Safety commands bypassing the arm gate
- Supervisor blocks on down/degraded link, stale telemetry and alarms
- Transient UDP errors not killing the RX loop
- Kiosk config validation, health, budget and watchdog behaviour
- End-to-end attended manual control: screen setpoint → UDP → boat clamp/ramp
  → mixer → PWM pulses, plus the setpoint timeout fail-stop and the refusal to
  START/RESUME while manual control is active

---

## 7. What they do **not** prove

The automated suite cannot validate:

- Real ESC endpoints, deadbands or direction on the physical boat
- Real thruster thrust, steering authority or turn behaviour in water
- GNSS accuracy under multipath, canopy or wave motion
- INA226 shunt accuracy under load
- Radio range, interference, antenna placement or HaLow throughput
- Thermal behaviour of the Pi enclosure in sun
- Water ingress, vibration, EMI or connector reliability
- Recovery behaviour with a real rescue boat

These require HIL and attended water trials.

---

## 8. HIL and water-test plan

### 8.1 Bench HIL

- Propellers removed.
- Real Pi, ESCs, sensors and radio connected.
- Run `--hardware-test` and resolve every FAIL.
- Verify motor direction with a servo tester or low-power commands.
- Inject faults: unplug GNSS, drop the link, remove camera.
- Confirm the boat enters the expected state and stops.

### 8.2 Restrained water test

- Boat tethered or in a test tank.
- Verify thrust direction, steering and throttle response.
- Verify battery current under load.
- Verify PAUSE, HOLD, RETURN_HOME and ABORT.
- Verify the drive-power cut under load.

### 8.3 Attended open-water test

- Short lawnmower mission in a clear area.
- Recovery boat and observer present.
- Progressive distance and duration.
- Record every fault and review the JSON/telemetry afterwards.

Only after these trials should the system be considered deployable for
commercial survey work.

---

## 9. Continuous integration suggestions

A minimal CI job can run:

```bash
ruff check boat_pi screen_pi
python screen_pi/sync_protocol.py --check

cd boat_pi && python -m pytest -q && python -m mypy src/usv
cd ../screen_pi && python -m pytest -q && python -m mypy
```

Use Python 3.11+ on CI; the project is also exercised on Python 3.14 on the
development machine. Pin the Python version used for deployment to the one
installed on the Pis.
