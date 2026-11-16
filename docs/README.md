# USV Documentation

This folder is the operator and engineering reference for the two-Pi USV.
Start with the one-file field guide
[`../COMPLETE_WORKFLOW.md`](../COMPLETE_WORKFLOW.md) for setup, wireless
connection and every command. The root [`../README.md`](../README.md) gives the
system overview; the documents below add engineering detail.

| Document | Read it when you need to… |
|----------|---------------------------|
| [`HARDWARE_SETUP.md`](HARDWARE_SETUP.md) | Wire the boat, calibrate ESCs, verify sensors, or run bench checks |
| [`SAFETY.md`](SAFETY.md) | Understand the state machine, arm interlock, failsafes and safety invariants |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | Copy the software to either Pi, choose addressing (auto-discovery or fixed), configure HaLow, install services |
| [`OPERATIONS.md`](OPERATIONS.md) | Run a survey from power-on to data download, including emergencies |
| [`TESTING.md`](TESTING.md) | Run the automated suites, simulation, lint/type checks, or plan HIL testing |
| [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) | Diagnose a symptom quickly |
| [`RANGE_TEST.md`](RANGE_TEST.md) | Plan a progressive Wi-Fi/HaLow range test and interpret the link budget |

## Golden rules

1. **The boat's local failsafe is the primary safety layer.** It never depends
   on the ground station to stop; the screen interlock is additional.
2. **Propellers off for every bench test.** Verify direction and endpoints
   before the boat ever moves.
3. **The boat owns propulsion.** The screen sends mission verbs and, only in
   explicit `MANUAL` mode, bounded setpoints that the boat clamps, ramps and
   times out on its own.
4. **Test in simulation first.** `python main.py --simulate` needs no hardware.
5. **Never claim water readiness from unit tests alone.** Hardware-in-the-loop
   and attended water trials are separate, mandatory milestones.

## Quick command reference

```bash
# Boat — simulated mission
cd boat_pi
python main.py --simulate --headless \
  --boundary missions/input/sample_survey.kml --max-steps 80000

# Boat — real hardware, ground-station mode
python main.py --no-simulate --remote

# Boat — readback-only self-test (never commands thrust)
python main.py --no-simulate --hardware-test --tolerant-hardware

# Screen — kiosk, headless, config check
cd ../screen_pi
python main.py
python main.py --headless --duration 30
python main.py --dry-run

# Repository checks
cd ..
ruff check boat_pi screen_pi
python screen_pi/sync_protocol.py --check
```
