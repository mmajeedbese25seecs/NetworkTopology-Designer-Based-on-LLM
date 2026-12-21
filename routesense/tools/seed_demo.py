"""Creates SIMULATED data so the whole pipeline can be shown before the real
survey is finished.

  python tools/seed_demo.py           # writes CSVs
  python tools/seed_demo.py --db      # also loads into SQLite

Writes samples/demo_points.csv and samples/demo_readings.csv with peak + off-peak
timestamps. Every point is named Demo-XX. THIS IS NOT REAL DATA.
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import random
import sys

random.seed(7)
BASE = os.path.join(os.path.dirname(__file__), "..", "samples")
LAT0, LON0 = 33.6428, 72.9935
STEP_M = 12
APS = [(10, 8), (28, 8)]
CROWDED = (10, 8)
M_LAT = 110540.0
M_LON = 111320.0 * math.cos(math.radians(LAT0))
FIELDS = [
    "time", "point", "ssid", "bssid", "rssi_dbm", "signal_pct", "channel",
    "band", "rate_mbps", "gw_latency_ms", "gw_loss_pct", "ext_latency_ms",
    "ext_loss_pct", "dl_mbps", "online", "lat", "lon",
]


def generate_demo():
    points, readings, n = [], [], 0
    for gx in range(5):
        for gy in range(4):
            n += 1
            name = f"Demo-{n:02d}"
            x, y = gx * STEP_M, gy * STEP_M
            lat = round(LAT0 + y / M_LAT, 6)
            lon = round(LON0 + x / M_LON, 6)
            traffic = "high" if gy >= 2 else random.choice(["low", "medium"])
            points.append({
                "point": name, "lat": lat, "lon": lon, "traffic": traffic,
            })
            d = min(math.hypot(x - a[0], y - a[1]) for a in APS)
            near_crowded = math.hypot(x - CROWDED[0], y - CROWDED[1]) <= 16

            # Off-peak (morning) + peak (afternoon) samples
            schedules = [
                ("2026-11-25T08:00:00", 1.25, False),   # off-peak, quieter
                ("2026-11-25T08:30:00", 1.20, False),
                ("2026-11-25T12:00:00", 0.85, True),    # peak, more congestion
                ("2026-11-25T14:00:00", 0.75, True),
                ("2026-11-25T15:30:00", 0.80, True),
            ]
            for time_str, speed_scale, peak in schedules:
                rssi = -40 - 25 * math.log10(max(d, 1)) + random.gauss(0, 1.5)
                dead = d > 26
                if dead:
                    dl, gw, ext, online = 0.0, None, None, 0
                else:
                    dl = max(1.0, 70 * (rssi + 90) / 40 * random.uniform(0.7, 1.1))
                    dl *= speed_scale
                    gw, ext, online = random.uniform(2, 8), random.uniform(15, 40), 1
                    if near_crowded and peak:
                        dl = random.uniform(2, 7)
                        gw = random.uniform(60, 110)
                        ext = random.uniform(120, 190)
                    elif near_crowded and not peak:
                        dl = random.uniform(12, 25)
                        gw = random.uniform(20, 45)
                        ext = random.uniform(40, 80)
                readings.append({
                    "time": time_str, "point": name, "ssid": "DEMO-WIFI",
                    "bssid": "", "rssi_dbm": round(rssi), "signal_pct": "",
                    "channel": 36, "band": "5 GHz", "rate_mbps": "",
                    "gw_latency_ms": gw and round(gw, 1), "gw_loss_pct": 0,
                    "ext_latency_ms": ext and round(ext, 1), "ext_loss_pct": 0,
                    "dl_mbps": round(dl, 2), "online": online,
                    "lat": lat, "lon": lon,
                })
    return points, readings


def write_demo_csvs():
    os.makedirs(BASE, exist_ok=True)
    points, readings = generate_demo()
    with open(os.path.join(BASE, "demo_points.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["point", "lat", "lon", "traffic"])
        w.writeheader()
        w.writerows(points)
    with open(os.path.join(BASE, "demo_readings.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(readings)
    print(f"Wrote {len(points)} demo points and {len(readings)} demo readings (SIMULATED).")
    return points, readings


def seed_db():
    # Ensure repo root is importable
    root = os.path.join(os.path.dirname(__file__), "..")
    sys.path.insert(0, os.path.abspath(root))
    write_demo_csvs()
    from backend.db import init_db, seed_demo_survey
    init_db()
    sid = seed_demo_survey()
    print(f"Seeded SQLite survey id={sid}")
    return sid


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", action="store_true", help="Also load into SQLite")
    a = ap.parse_args()
    if a.db:
        seed_db()
    else:
        write_demo_csvs()
