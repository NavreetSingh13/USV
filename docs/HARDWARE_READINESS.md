# Hardware Readiness

Status of the software stack relative to the physical Raspberry Pi 5 USV
build. **This document exists to state honestly what is NOT ready.**

## Verdict

> **SOFTWARE-COMPLETE FOR HARDWARE VALIDATION. NOT hardware-ready.**
> No physical, HIL, bench, controlled-water, or autonomous-water test has been
> performed. All real drivers are unimplemented (`TODO(HARDWARE_VALIDATION)`).

## Readiness levels

| Level | Meaning | Reached? |
|---|---|---|
| SOFTWARE VERIFIED | logic + automated tests | ✅ (96 tests, ruff/black/mypy green) |
| SIMULATED | exercised against simulated HAL | ✅ (unit/integration/simulation + deterministic e2e) |
| HARDWARE-READY | HAL contract complete; device never touched | ⚠️ partial — contracts exist, drivers do NOT |
| HIL-TESTED | real electrones under harness | ❌ |
| PHYSICALLY TESTED | bench with real build | ❌ |
| WATER-TESTED | controlled/autonomous water | ❌ |

## What blocks HIL / physical readiness

1. **Real GNSS driver** (NMEA over pyserial) — not written.
2. **Real ESC/thruster driver** — control interface of the bidirectional 50 A
   ESCs unconfirmed.
3. **Real echo-sounder driver** — sensor protocol unknown ("generic").
4. **Real battery-monitor driver** — I2C part/registers unconfirmed.
5. **Real compass driver** — no magnetometer part selected.
6. **Hardware emergency-stop cut** — not wired.
7. **PID gains** — simulation defaults only.
8. **NMEA / serial / I2C negotiation on the actual Pi** — untested.
9. **`simulate=False` path in `Application._init_hardware`** — raises a
   deliberate `USVError` (current behaviour) because no drivers exist.

## What you can do today (all simulated)

```bash
python -m pytest tests/ -q
python main.py --simulate --hardware-test
python main.py --simulate --auto-start --headless --boundary missions/input/sample_survey.kml --line-spacing 50 --max-steps 40000
```

## The path forward (documented in HARDWARE_SETUP.md)

1. Bench-validate the ESC control scheme and pulse endpoints.
2. Identify the echo sounder and its protocol.
3. Identify the battery monitor part and registers.
4. Wire a hardware E-stop.
5. Implement the five real drivers; do NOT guess unknown specs.
6. Run `tests/hil/` on the real Pi.
7. Bench, then controlled water, then autonomous water.
8. On-water PID tuning and a soak test.

## Assumption ledger

Every unverified physical parameter is recorded in
`docs/HARDWARE_ASSUMPTIONS.md` and in code as `TODO(HARDWARE_VALIDATION)`.
No spec in this repository is fabricated; if a value is not known, it is
labelled unknown.