"""SQLite persistence layer for mission, telemetry, and bathymetry data.

Stores missions, waypoints, GNSS records, depth records, health events,
and mission reports in a transactional SQLite database. Uses batch inserts
with WAL mode for crash-safety and performance.

Thread safety: the Application may drive the mission from a background thread
(in GUI mode the mission runs off the tkinter main thread), so the single
connection is created with ``check_same_thread=False`` and every database
operation is serialized through a re-entrant lock.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from usv.models import (
    DepthRecord,
    GNSSRecord,
    HealthStatus,
    Mission,
    MissionReport,
)


class USVDatabase:
    def __init__(self, db_path: str | Path, batch_size: int = 100):
        self._path = Path(db_path)
        self._batch_size = batch_size
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._gnss_batch: list[tuple] = []
        self._depth_batch: list[tuple] = []
        self._health_batch: list[tuple] = []

    def connect(self) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self._path, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._create_schema()
            self._migrate_report_schema()

    def _migrate_report_schema(self) -> None:
        """Add columns added after the initial schema (forward-compatible)."""
        assert self._conn is not None
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(mission_reports)")}
        additions = {
            "num_waypoints_total": "INTEGER",
            "num_waypoints_reached": "INTEGER",
            "survey_completion_pct": "REAL",
            "mission_duration_s": "REAL",
            "software_version": "TEXT",
            "config_schema_version": "INTEGER",
            "start_position_json": "TEXT",
            "end_position_json": "TEXT",
            "home_position_json": "TEXT",
        }
        for name, decl in additions.items():
            if name not in cols:
                self._conn.execute(
                    f"ALTER TABLE mission_reports ADD COLUMN {name} {decl}"
                )
        self._conn.commit()

    def _create_schema(self) -> None:
        assert self._conn is not None
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS missions (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                survey_area_geojson TEXT NOT NULL,
                planned_speed_mps REAL NOT NULL,
                line_spacing_m REAL NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS waypoints (
                mission_id TEXT NOT NULL REFERENCES missions(id),
                idx INTEGER NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                leg_type TEXT NOT NULL,
                altitude_m REAL,
                PRIMARY KEY (mission_id, idx)
            );

            CREATE TABLE IF NOT EXISTS gnss_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id TEXT NOT NULL REFERENCES missions(id),
                timestamp TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                alt_m REAL NOT NULL,
                fix_quality INTEGER NOT NULL,
                hdop REAL NOT NULL,
                num_sats INTEGER NOT NULL,
                speed_mps REAL,
                course_deg REAL,
                vdop REAL,
                heading_deg REAL,
                horizontal_accuracy_m REAL
            );

            CREATE TABLE IF NOT EXISTS depth_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id TEXT NOT NULL REFERENCES missions(id),
                timestamp TEXT NOT NULL,
                depth_m REAL NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                quality TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS health_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id TEXT REFERENCES missions(id),
                timestamp TEXT NOT NULL,
                subsystem TEXT NOT NULL,
                status TEXT NOT NULL,
                fault_code TEXT,
                message TEXT,
                severity TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mission_reports (
                mission_id TEXT PRIMARY KEY REFERENCES missions(id),
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                planned_area_m2 REAL,
                covered_area_m2 REAL,
                planned_track_length_m REAL,
                actual_track_length_m REAL,
                num_depth_samples INTEGER,
                avg_depth_m REAL,
                num_waypoints_total INTEGER,
                num_waypoints_reached INTEGER,
                survey_completion_pct REAL,
                mission_duration_s REAL,
                final_state TEXT NOT NULL,
                software_version TEXT,
                config_schema_version INTEGER,
                start_position_json TEXT,
                end_position_json TEXT,
                home_position_json TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_gnss_mission ON gnss_records(mission_id);
            CREATE INDEX IF NOT EXISTS idx_depth_mission ON depth_records(mission_id);
            CREATE INDEX IF NOT EXISTS idx_health_mission ON health_events(mission_id);
            """)

    def store_mission(self, mission: Mission) -> None:
        assert self._conn is not None
        import json

        with self._lock:
            survey_geojson = json.dumps(mission.survey_area.to_dict())
            self._conn.execute(
                "INSERT OR REPLACE INTO missions "
                "(id, name, survey_area_geojson, planned_speed_mps, line_spacing_m, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (
                    mission.id,
                    mission.name,
                    survey_geojson,
                    mission.planned_speed_mps,
                    mission.line_spacing_m,
                    mission.created_at,
                ),
            )
            self._conn.execute(
                "DELETE FROM waypoints WHERE mission_id = ?", (mission.id,)
            )
            for wp in mission.waypoints:
                self._conn.execute(
                    "INSERT INTO waypoints (mission_id, idx, lat, lon, leg_type, altitude_m) "
                    "VALUES (?,?,?,?,?,?)",
                    (mission.id, wp.index, wp.lat, wp.lon, wp.leg_type, wp.altitude_m),
                )
            self._conn.commit()

    def record_gnss(self, mission_id: str, rec: GNSSRecord) -> None:
        with self._lock:
            self._gnss_batch.append(
                (
                    mission_id,
                    rec.timestamp,
                    rec.lat,
                    rec.lon,
                    rec.alt_m,
                    rec.fix_quality,
                    rec.hdop,
                    rec.num_sats,
                    rec.speed_mps,
                    rec.course_deg,
                    rec.vdop,
                    rec.heading_deg,
                    rec.horizontal_accuracy_m,
                )
            )
            if len(self._gnss_batch) >= self._batch_size:
                self.flush()

    def record_depth(self, mission_id: str, rec: DepthRecord) -> None:
        with self._lock:
            self._depth_batch.append(
                (mission_id, rec.timestamp, rec.depth_m, rec.lat, rec.lon, rec.quality)
            )
            if len(self._depth_batch) >= self._batch_size:
                self.flush()

    def record_health(self, mission_id: str | None, hs: HealthStatus) -> None:
        assert self._conn is not None
        with self._lock:
            self._conn.execute(
                "INSERT INTO health_events "
                "(mission_id, timestamp, subsystem, status, fault_code, message, severity) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    mission_id,
                    hs.timestamp,
                    hs.subsystem,
                    hs.status,
                    hs.fault_code,
                    hs.message,
                    hs.severity.value,
                ),
            )
            self._conn.commit()

    def store_report(self, report: MissionReport) -> None:
        assert self._conn is not None
        import json

        with self._lock:
            start_json = (
                json.dumps(report.start_position) if report.start_position else None
            )
            end_json = json.dumps(report.end_position) if report.end_position else None
            home_json = (
                json.dumps(report.home_position) if report.home_position else None
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO mission_reports "
                "(mission_id, start_time, end_time, planned_area_m2, covered_area_m2, "
                " planned_track_length_m, actual_track_length_m, num_depth_samples, avg_depth_m, "
                " num_waypoints_total, num_waypoints_reached, survey_completion_pct, "
                " mission_duration_s, final_state, software_version, config_schema_version, "
                " start_position_json, end_position_json, home_position_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    report.mission_id,
                    report.start_time,
                    report.end_time,
                    report.statistics.planned_area_m2,
                    report.statistics.covered_area_m2,
                    report.statistics.planned_track_length_m,
                    report.statistics.actual_track_length_m,
                    report.statistics.num_depth_samples,
                    report.statistics.avg_depth_m,
                    report.statistics.num_waypoints_total,
                    report.statistics.num_waypoints_reached,
                    report.statistics.survey_completion_pct,
                    report.statistics.mission_duration_s,
                    report.final_state,
                    report.software_version,
                    report.config_schema_version,
                    start_json,
                    end_json,
                    home_json,
                ),
            )
            self._conn.commit()

    def flush(self) -> None:
        assert self._conn is not None
        with self._lock:
            if self._gnss_batch:
                self._conn.executemany(
                    "INSERT INTO gnss_records "
                    "(mission_id, timestamp, lat, lon, alt_m, fix_quality, hdop, num_sats, "
                    " speed_mps, course_deg, vdop, heading_deg, horizontal_accuracy_m) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    self._gnss_batch,
                )
                self._gnss_batch.clear()
            if self._depth_batch:
                self._conn.executemany(
                    "INSERT INTO depth_records "
                    "(mission_id, timestamp, depth_m, lat, lon, quality) "
                    "VALUES (?,?,?,?,?,?)",
                    self._depth_batch,
                )
                self._depth_batch.clear()
            if self._health_batch:
                self._conn.executemany(
                    "INSERT INTO health_events "
                    "(mission_id, timestamp, subsystem, status, fault_code, message, severity) "
                    "VALUES (?,?,?,?,?,?,?)",
                    self._health_batch,
                )
                self._health_batch.clear()
            self._conn.commit()

    def query_gnss(self, mission_id: str) -> list[GNSSRecord]:
        assert self._conn is not None
        with self._lock:
            cur = self._conn.execute(
                "SELECT timestamp, lat, lon, alt_m, fix_quality, hdop, num_sats, "
                " speed_mps, course_deg, vdop, heading_deg, horizontal_accuracy_m "
                "FROM gnss_records WHERE mission_id = ? ORDER BY id",
                (mission_id,),
            )
            rows = cur.fetchall()
        return [
            GNSSRecord(
                timestamp=r[0],
                lat=r[1],
                lon=r[2],
                alt_m=r[3],
                fix_quality=r[4],
                hdop=r[5],
                num_sats=r[6],
                speed_mps=r[7] or 0.0,
                course_deg=r[8] or 0.0,
                vdop=r[9] or 0.0,
                heading_deg=r[10],
                horizontal_accuracy_m=r[11],
            )
            for r in rows
        ]

    def query_depth(self, mission_id: str) -> list[DepthRecord]:
        assert self._conn is not None
        with self._lock:
            cur = self._conn.execute(
                "SELECT timestamp, depth_m, lat, lon, quality "
                "FROM depth_records WHERE mission_id = ? ORDER BY id",
                (mission_id,),
            )
            rows = cur.fetchall()
        return [
            DepthRecord(timestamp=r[0], depth_m=r[1], lat=r[2], lon=r[3], quality=r[4])
            for r in rows
        ]

    def count_depth(self, mission_id: str) -> int:
        assert self._conn is not None
        with self._lock:
            cur = self._conn.execute(
                "SELECT COUNT(*) FROM depth_records WHERE mission_id = ?", (mission_id,)
            )
            return int(cur.fetchone()[0])

    def count_gnss(self, mission_id: str) -> int:
        assert self._conn is not None
        with self._lock:
            cur = self._conn.execute(
                "SELECT COUNT(*) FROM gnss_records WHERE mission_id = ?", (mission_id,)
            )
            return int(cur.fetchone()[0])

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self.flush()
                self._conn.close()
                self._conn = None
