"""RouteSense backend. Run from the repo root:  uvicorn backend.main:app --reload
Open http://localhost:8000 for the map, /docs for the API."""
import csv, os, sqlite3
from typing import Optional
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from analysis.zones import classify_all

ROOT = os.path.join(os.path.dirname(__file__), "..")
DB = os.path.join(ROOT, "data", "routesense.db")
POINTS = os.path.join(ROOT, "data", "points.csv")
app = FastAPI(title="RouteSense")


class Reading(BaseModel):
    time: str
    point: str
    ssid: Optional[str] = None
    bssid: Optional[str] = None
    rssi_dbm: Optional[float] = None
    signal_pct: Optional[float] = None
    channel: Optional[str] = None
    band: Optional[str] = None
    rate_mbps: Optional[str] = None
    gw_latency_ms: Optional[float] = None
    gw_loss_pct: Optional[float] = None
    ext_latency_ms: Optional[float] = None
    ext_loss_pct: Optional[float] = None
    dl_mbps: Optional[float] = None
    online: int = 1


TEXT_COLS = ("time", "point", "ssid", "bssid", "channel", "band", "rate_mbps")


def conn():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    cols = ", ".join(f"{k} TEXT" if k in TEXT_COLS else f"{k} REAL"
                     for k in Reading.model_fields)
    c.execute("CREATE TABLE IF NOT EXISTS readings "
              f"(id INTEGER PRIMARY KEY AUTOINCREMENT, {cols})")
    return c


@app.post("/readings")
def add_reading(r: Reading):
    d = r.model_dump()
    with conn() as c:
        c.execute(f"INSERT INTO readings ({','.join(d)}) "
                  f"VALUES ({','.join('?' * len(d))})", list(d.values()))
    return {"ok": True}


@app.get("/readings")
def list_readings():
    with conn() as c:
        return [dict(x) for x in c.execute("SELECT * FROM readings ORDER BY id")]


@app.get("/points")
def list_points():
    with open(POINTS, newline="") as f:
        return list(csv.DictReader(f))


@app.get("/zones")
def zones():
    with conn() as c:
        readings = [dict(x) for x in c.execute("SELECT * FROM readings")]
    return classify_all(readings, list_points())


# must be last: serves frontend/index.html at http://localhost:8000
app.mount("/", StaticFiles(directory=os.path.join(ROOT, "frontend"), html=True),
          name="frontend")
