-- SQLite schema mirroring src/usv/models/core.py.
-- Not yet wired into the code (the reference implementation currently
-- persists via JSON reports + rotating log files) — this is the schema
-- to build a `usv/reporting/db.py` persistence layer against next.

CREATE TABLE IF NOT EXISTS missions (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    survey_area_geojson TEXT NOT NULL,
    planned_speed_mps REAL NOT NULL,
    line_spacing_m  REAL NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS waypoints (
    mission_id  TEXT NOT NULL REFERENCES missions(id),
    idx         INTEGER NOT NULL,
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    leg_type    TEXT NOT NULL,
    PRIMARY KEY (mission_id, idx)
);

CREATE TABLE IF NOT EXISTS gnss_records (
    mission_id  TEXT NOT NULL REFERENCES missions(id),
    timestamp   TEXT NOT NULL,
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    alt_m       REAL NOT NULL,
    fix_quality INTEGER NOT NULL,
    hdop        REAL NOT NULL,
    num_sats    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS depth_records (
    mission_id  TEXT NOT NULL REFERENCES missions(id),
    timestamp   TEXT NOT NULL,
    depth_m     REAL NOT NULL,
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    quality     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS health_events (
    mission_id  TEXT REFERENCES missions(id),
    timestamp   TEXT NOT NULL,
    subsystem   TEXT NOT NULL,
    status      TEXT NOT NULL,
    fault_code  TEXT,
    message     TEXT,
    severity    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mission_reports (
    mission_id              TEXT PRIMARY KEY REFERENCES missions(id),
    start_time              TEXT NOT NULL,
    end_time                TEXT NOT NULL,
    planned_area_m2         REAL,
    covered_area_m2         REAL,
    planned_track_length_m  REAL,
    actual_track_length_m   REAL,
    num_depth_samples       INTEGER,
    avg_depth_m             REAL,
    final_state             TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gnss_mission ON gnss_records(mission_id);
CREATE INDEX IF NOT EXISTS idx_depth_mission ON depth_records(mission_id);
CREATE INDEX IF NOT EXISTS idx_health_mission ON health_events(mission_id);
