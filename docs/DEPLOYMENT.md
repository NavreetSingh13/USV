# Deployment

Deployment targets for the USV stack. Status-aware: the production path is
the Pi, but **no physical validation has been done**, so the deployable today
is the simulation / desktop workflow (real drivers ship but remain unverified
on hardware).

## 1. Install (developer / desktop)

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
```

There is no packaging metadata (`pyproject.toml`) — the project is deliberately
**packaging-free**. `main.py` and `conftest.py` add `src/` to `sys.path`, so
nothing else is required to run the app or the tests. On the Raspberry Pi the
same `requirements.txt` covers the real-driver deps (pyserial, smbus2, pigpio).

## 2. Module entry point

There is no installed console script. Run `main.py` (or import the `usv`
package as an API):

```bash
python main.py --headless --boundary missions/input/sample_survey.kml --line-spacing 50
python main.py                              # GUI: native KML dialog + live display
```

## 3. Directories & data

| Path | Purpose | Gitignored |
|---|---|---|
| `config/*.yaml` | layered configuration | no (they are the source of truth) |
| `missions/input/*.kml` | user boundaries | no |
| `missions/planned/*.kml` | generated plans | yes |
| `missions/completed/*.kml` | completed-mission exports | yes |
| `output/csv/<mission_id>/` | waypoints / telemetry / summary CSVs | yes |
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

## 6. Field deployment checklist (drivers ship; HIL/bench NOT yet satisfied)

- [x] Five real HAL drivers implemented + unit-tested via injected fakes
- [ ] Hardware E-stop wired and verified
- [ ] ESC bench-tested (endpoints/neutral/direction)
- [ ] GNSS serial + fix verified on the Pi
- [ ] Echo sounder protocol verified on the Pi
- [ ] Battery monitor verified
- [ ] Magnetometer fitted and heading verified at rest
- [ ] PID gains tuned on water
- [ ] Mission soak test in controlled water

Until the checklist is complete, deploy **simulation only**.

## 7. Rollback / versioning

- Deployable is the whole repo (no binary build); run `git checkout <tag>` to
  roll back and re-run. Config is `schema_version`-gated
  (`CONFIG_SCHEMA_VERSION`, currently 3) so old configs fail loudly, not
  silently.
- Reports embed `software_version` and `config_schema_version` for audit.
- Git: the repo uses checkpoints; `CHANGELOG.md` tracks user-visible changes.