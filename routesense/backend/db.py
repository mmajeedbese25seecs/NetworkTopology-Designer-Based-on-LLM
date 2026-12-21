"""SQLite persistence for surveys, points and readings."""
from __future__ import annotations

import csv
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = DATA / "routesense.db"

READING_FIELDS = (
    "time", "point", "ssid", "bssid", "rssi_dbm", "signal_pct", "channel",
    "band", "rate_mbps", "gw_latency_ms", "gw_loss_pct", "ext_latency_ms",
    "ext_loss_pct", "dl_mbps", "online", "lat", "lon",
)
TEXT_COLS = {"time", "point", "ssid", "bssid", "channel", "band", "rate_mbps"}


_initialized = False

_SCHEMA = """
CREATE TABLE IF NOT EXISTS surveys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    period TEXT NOT NULL DEFAULT 'all',
    source TEXT NOT NULL DEFAULT 'upload',
                notes TEXT,
                status TEXT NOT NULL DEFAULT 'open'
            );
CREATE TABLE IF NOT EXISTS points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    survey_id INTEGER NOT NULL REFERENCES surveys(id) ON DELETE CASCADE,
    point TEXT NOT NULL,
    lat REAL,
    lon REAL,
    traffic TEXT DEFAULT '',
    UNIQUE(survey_id, point)
);
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    survey_id INTEGER NOT NULL REFERENCES surveys(id) ON DELETE CASCADE,
    time TEXT,
    point TEXT NOT NULL,
    ssid TEXT,
    bssid TEXT,
    rssi_dbm REAL,
    signal_pct REAL,
    channel TEXT,
    band TEXT,
    rate_mbps TEXT,
    gw_latency_ms REAL,
    gw_loss_pct REAL,
    ext_latency_ms REAL,
    ext_loss_pct REAL,
    dl_mbps REAL,
    online REAL,
    lat REAL,
    lon REAL
);
CREATE INDEX IF NOT EXISTS idx_readings_survey ON readings(survey_id);
CREATE INDEX IF NOT EXISTS idx_readings_point ON readings(survey_id, point);
CREATE INDEX IF NOT EXISTS idx_readings_time ON readings(survey_id, time);
"""


def _connect() -> sqlite3.Connection:
    global _initialized
    DATA.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    if not _initialized:
        c.executescript(_SCHEMA)
        _initialized = True
    return c


def init_db() -> None:
    global _initialized
    with _connect() as c:
        c.executescript(_SCHEMA)
        cols = [r[1] for r in c.execute("PRAGMA table_info(surveys)")]
        if "status" not in cols:
            c.execute("ALTER TABLE surveys ADD COLUMN status TEXT DEFAULT 'open'")
    _initialized = True


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def list_surveys() -> list[dict]:
    with _connect() as c:
        rows = c.execute(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM readings r WHERE r.survey_id = s.id) AS reading_count,
                   (SELECT COUNT(*) FROM points p WHERE p.survey_id = s.id) AS point_count
            FROM surveys s ORDER BY s.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def get_survey(survey_id: int) -> dict | None:
    with _connect() as c:
        return row_to_dict(
            c.execute("SELECT * FROM surveys WHERE id = ?", (survey_id,)).fetchone()
        )


def create_survey(name: str, period: str = "all", source: str = "upload",
                  notes: str | None = None, status: str = "open") -> int:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as c:
        cur = c.execute(
            "INSERT INTO surveys (name, created_at, period, source, notes, status) VALUES (?,?,?,?,?,?)",
            (name, now, period, source, notes, status),
        )
        return int(cur.lastrowid)


def set_survey_status(survey_id: int, status: str) -> None:
    with _connect() as c:
        c.execute("UPDATE surveys SET status = ? WHERE id = ?", (status, survey_id))


def delete_point(survey_id: int, point: str) -> None:
    with _connect() as c:
        c.execute("DELETE FROM readings WHERE survey_id = ? AND point = ?", (survey_id, point))
        c.execute("DELETE FROM points WHERE survey_id = ? AND point = ?", (survey_id, point))


def delete_survey(survey_id: int) -> bool:
    with _connect() as c:
        cur = c.execute("DELETE FROM surveys WHERE id = ?", (survey_id,))
        return cur.rowcount > 0


def upsert_point(survey_id: int, point: str, lat: float | None, lon: float | None,
                 traffic: str = "") -> None:
    with _connect() as c:
        c.execute(
            """
            INSERT INTO points (survey_id, point, lat, lon, traffic)
            VALUES (?,?,?,?,?)
            ON CONFLICT(survey_id, point) DO UPDATE SET
              lat=excluded.lat, lon=excluded.lon, traffic=excluded.traffic
            """,
            (survey_id, point, lat, lon, traffic or ""),
        )


def insert_points(survey_id: int, points: Iterable[dict]) -> int:
    n = 0
    with _connect() as c:
        for p in points:
            c.execute(
                """
                INSERT INTO points (survey_id, point, lat, lon, traffic)
                VALUES (?,?,?,?,?)
                ON CONFLICT(survey_id, point) DO UPDATE SET
                  lat=excluded.lat, lon=excluded.lon, traffic=excluded.traffic
                """,
                (survey_id, p["point"], _num(p.get("lat")), _num(p.get("lon")),
                 p.get("traffic") or ""),
            )
            n += 1
    return n


def list_points(survey_id: int) -> list[dict]:
    with _connect() as c:
        rows = c.execute(
            "SELECT point, lat, lon, traffic FROM points WHERE survey_id = ? ORDER BY point",
            (survey_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def insert_reading(survey_id: int, reading: dict) -> int:
    cols = ["survey_id"] + [f for f in READING_FIELDS if f in reading or f in ("lat", "lon")]
    # Always include known reading fields; missing → None
    cols = ["survey_id"] + list(READING_FIELDS)
    vals = [survey_id] + [_num(reading.get(f)) if f not in TEXT_COLS else reading.get(f)
                          for f in READING_FIELDS]
    # online is numeric-ish
    placeholders = ",".join("?" * len(cols))
    with _connect() as c:
        cur = c.execute(
            f"INSERT INTO readings ({','.join(cols)}) VALUES ({placeholders})",
            vals,
        )
        return int(cur.lastrowid)


def insert_readings(survey_id: int, readings: Iterable[dict]) -> int:
    n = 0
    with _connect() as c:
        for reading in readings:
            vals = [survey_id] + [
                reading.get(f) if f in TEXT_COLS else _num(reading.get(f))
                for f in READING_FIELDS
            ]
            c.execute(
                f"INSERT INTO readings (survey_id,{','.join(READING_FIELDS)}) "
                f"VALUES ({','.join('?' * (1 + len(READING_FIELDS)))})",
                vals,
            )
            n += 1
    return n


def list_readings(survey_id: int, period: str | None = None) -> list[dict]:
    with _connect() as c:
        rows = c.execute(
            "SELECT * FROM readings WHERE survey_id = ? ORDER BY id",
            (survey_id,),
        ).fetchall()
        out = [dict(r) for r in rows]
    if period and period not in ("all", "", None):
        out = [r for r in out if _period_of(r.get("time")) == period]
    return out


def count_readings(survey_id: int | None = None) -> int:
    with _connect() as c:
        if survey_id is None:
            return int(c.execute("SELECT COUNT(*) FROM readings").fetchone()[0])
        return int(
            c.execute(
                "SELECT COUNT(*) FROM readings WHERE survey_id = ?", (survey_id,)
            ).fetchone()[0]
        )


def latest_survey_id() -> int | None:
    with _connect() as c:
        row = c.execute("SELECT id FROM surveys ORDER BY id DESC LIMIT 1").fetchone()
        return int(row["id"]) if row else None


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _period_of(time_str: Optional[str]) -> str:
    """Heuristic: hour 10–16 (inclusive start) = peak, else offpeak."""
    if not time_str:
        return "offpeak"
    try:
        # Accept ISO-ish timestamps
        t = time_str.replace("Z", "+00:00")
        if "T" in t:
            hour = datetime.fromisoformat(t).hour
        else:
            hour = int(str(time_str)[11:13])
        return "peak" if 10 <= hour < 17 else "offpeak"
    except Exception:
        return "offpeak"


def load_csv_dicts(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def seed_demo_survey(name: str = "Sample survey (SIMULATED)") -> int:
    """Load samples/demo_*.csv into a new survey. Regenerates CSVs if missing."""
    samples = ROOT / "samples"
    demo_points = samples / "demo_points.csv"
    demo_readings = samples / "demo_readings.csv"
    if not demo_points.is_file() or not demo_readings.is_file():
        from tools.seed_demo import write_demo_csvs
        write_demo_csvs()
    # Remove prior demo surveys to keep one clean demo
    with _connect() as c:
        ids = [r["id"] for r in c.execute(
            "SELECT id FROM surveys WHERE source = 'demo'"
        ).fetchall()]
        for sid in ids:
            c.execute("DELETE FROM surveys WHERE id = ?", (sid,))

    sid = create_survey(name, period="all", source="demo",
                        notes="SIMULATED data from tools/seed_demo.py — not a real survey.")
    points = load_csv_dicts(demo_points)
    readings = load_csv_dicts(demo_readings)
    insert_points(sid, points)
    insert_readings(sid, readings)
    return sid


def ensure_demo_if_empty() -> int | None:
    if list_surveys():
        return None
    return seed_demo_survey()
