# Deployment

Deployment targets for the USV stack. Status-aware: the production path is
the Pi, but **real drivers are not shipped**, so the deployable today is the
simulation / desktop workflow.

## 1. Install (developer / desktop)

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -e ".[dev]"
```

Extra runtime deps on the Pi (real hardware path, future):
```bash
pip install -e ".[hardware]"    # pyserial, smbus2
```

## 2. Console script vs module

Both are equivalent; `usv-run` is the installed entry point:

```bash
usv-run --simulate --auto-start --headless --boundary missions/input/sample_survey.kml
python main.py --simulate --boundary missions/input/sample_survey.kml
```

## 3. Directories & data

| Path | Purpose | Gitignored |
|---|---|---|
| `config/*.yaml` | layered configuration | no (they are the source of truth) |
| `missions/input/*.kml` | user boundaries | no |
| `missions/planned/*.kml` | generated plans | yes |
| `missions/completed/*.kml` | completed-mission exports | yes |
| `output/reports/*.json` | per-mission reports | yes |
| `logs/usv.log` | structured event log | yes |
| `database/usv.db` | SQLite (missions, waypoints, depth, reports) | yes |
| `output/video/` | camera recordings | yes |

All generated dirs are created by `Application.initialize()`.

## 4. systemd unit (Pi target; template only)

`services/usv.service` is a starter template for running
`python /opt/usv/main.py` on boot. **It has not been deployed or tested on a
Pi** — review paths, user, and environment before use. The current CLI has no
`--daemon`; run it under systemd/`nohup` if desired.

## 5. Persistence notes

- Schema is created on `connect()`; `_migrate_report_schema()` adds new
  `mission_reports` columns to an older DB automatically (no data loss).
- WAL mode + synchronous=NORMAL with batched inserts.
- On the Pi, put `database.usv.db` on persistent (not tmpfs) storage.

## 6. Field deployment checklist (NOT yet satisfied)

- [ ] Five real HAL drivers implemented and HIL-tested
- [ ] Hardware E-stop wired and verified
- [ ] ESC bench-tested (endpoints/neutral/direction)
- [ ] GNSS serial + fix verified on the Pi
- [ ] Echo sounder protocol implemented
- [ ] Battery monitor verified
- [ ] Magnetometer fitted and heading verified at rest
- [ ] PID gains tuned on water
- [ ] Mission soak test in controlled water

Until the checklist is complete, deploy **simulation only**.

## 7. Rollback / versioning

- Schema-less code deploys via `pip install -e`; config is `schema_version`-gated
  (`CONFIG_SCHEMA_VERSION`, currently 2) so old configs fail loudly, not
  silently.
- Reports embed `software_version` and `config_schema_version` for audit.
- Git: the repo uses checkpoints; `CHANGELOG.md` tracks user-visible changes.