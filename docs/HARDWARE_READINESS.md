# Hardware Readiness

Status of the software stack relative to the physical Raspberry Pi 5 USV
build. **This document exists to state honestly what is NOT ready.**

## Verdict

> **CODE-READY FOR PHYSICAL VALIDATION. NOT hardware-ready.**
> The real HAL drivers are implemented (`src/usv/hal/real/`) and unit-tested
> against injected fakes, and the real-mode startup path is exercised by
> automated tests. **No physical, HIL, bench, controlled-water, or
> autonomous-water test has been performed**, and every physical parameter
> remains `TODO(HARDWARE_VALIDATION)` until measured on the boat.

## Readiness levels

| Level | Meaning | Reached? |
|---|---|---|
| SOFTWARE VERIFIED | logic + automated tests | ✅ (166 tests, ruff/black/mypy green) |
| SIMULATED | exercised against simulated HAL | ✅ (unit/integration/simulation + deterministic e2e) |
| HARDWARE-READY | drivers implemented + startup path tested with fakes | ✅ (real drivers ship; device never touched) |
| HIL-TESTED | real electronics under harness | ❌ (gate: `USV_HIL=1` smoke test exists and runs on the Pi) |
| PHYSICALLY TESTED | bench with real build | ❌ |
| WATER-TESTED | controlled/autonomous water | ❌ |

## What blocks HIL / physical readiness

1. **On-boat parameter verification** — UART path/baud, I2C address/shunt,
   ESC pulse endpoints/direction, E-stop polarity, camera/receiver presence.
2. **Prolonged bench validation of the thruster signing/ramp** (props OFF).
3. **PID gains** — simulation defaults only; field-tuning required.
4. **NMEA / serial / I2C negotiation on the actual Pi** — untested.
5. **Hardware emergency-stop cut** — must be a hard-wired thruster power cut,
   not software (SAFETY.md §4).

## What you can do today

Simulation (any machine):
```bash
python -m pytest tests/ -q
python main.py --simulate --hardware-test
python main.py --headless --boundary missions/input/sample_survey.kml --line-spacing 50 --max-steps 60000
```

On the Raspberry Pi (after `sudo bash scripts/setup_pi.sh` + reboot):
```bash
python3 main.py --no-simulate --hardware-test      # readbacks ONLY — no thrust
USV_HIL=1 python3 -m pytest tests/hil/ -q           # gated HIL smoke test
```

## The path forward (documented in HARDWARE_SETUP.md)

1. Bench-validate the ESC control scheme and pulse endpoints.
2. Identify the echo sounder and its protocol.
3. Identify the battery monitor part and registers.
4. Wire a hardware E-stop.
5. Run `tests/hil/` on the real Pi.
6. Bench, then controlled water, then autonomous water.
7. On-water PID tuning and a soak test.

## Assumption ledger

Every unverified physical parameter is recorded in
`docs/HARDWARE_ASSUMPTIONS.md` and in code as `TODO(HARDWARE_VALIDATION)`.
No spec in this repository is fabricated; if a value is not known, it is
labelled unknown.