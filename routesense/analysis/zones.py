"""Zone classifier: turns raw readings into green / yellow / red zones.

Run on its own:   python analysis/zones.py
Reads  data/readings.csv + data/points.csv, writes data/zones.csv
Thresholds are at the top so you can tune them after seeing real data.
"""
import csv, os
from statistics import median

BASE = os.path.join(os.path.dirname(__file__), "..", "data")

# ---- tunable thresholds ----
WEAK_RSSI_DBM = -70        # weaker than this  -> yellow (weak signal)
NO_NET_DL_MBPS = 0.5       # slower than this  -> counts as no usable internet
POOR_DL_MBPS = 10          # strong signal but slower than this -> green-congested
HIGH_LATENCY_MS = 100      # strong signal but slower than this -> green-congested
GW_BAD_LATENCY_MS = 50     # router itself slow -> wireless link is the cause


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _med(rows, key):
    vals = [x for x in (_num(r.get(key)) for r in rows) if x is not None]
    return median(vals) if vals else None


def classify_point(rows):
    """rows = all readings taken at ONE point. Returns a dict of results."""
    rssi = _med(rows, "rssi_dbm")
    dl = _med(rows, "dl_mbps")
    gw = _med(rows, "gw_latency_ms")
    ext = _med(rows, "ext_latency_ms")
    online = sum(int(float(r.get("online") or 0)) for r in rows) / len(rows)

    if online < 0.5 or (dl is not None and dl < NO_NET_DL_MBPS):
        zone = "red"
    elif rssi is not None and rssi < WEAK_RSSI_DBM:
        zone = "yellow"
    elif (dl is not None and dl < POOR_DL_MBPS) or \
         (ext is not None and ext > HIGH_LATENCY_MS):
        zone = "green-congested"
    else:
        zone = "green-good"

    if zone == "green-good":
        cause = "none"
    elif gw is not None and gw > GW_BAD_LATENCY_MS:
        cause = "wireless link (router itself is slow)"
    elif ext is not None and ext > HIGH_LATENCY_MS:
        cause = "campus network or internet (router is fine)"
    else:
        cause = "weak signal or no connectivity"

    return {"zone": zone, "cause": cause, "n_readings": len(rows),
            "rssi_dbm": rssi, "dl_mbps": dl, "gw_latency_ms": gw,
            "ext_latency_ms": ext, "online_fraction": round(online, 2)}


def classify_all(readings, points):
    """readings: list of dicts. points: list of dicts (point, lat, lon, traffic)."""
    by_point = {}
    for r in readings:
        by_point.setdefault(r["point"], []).append(r)
    out = []
    for p in points:
        rows = by_point.get(p["point"])
        if not rows:
            continue                       # stop not surveyed yet
        res = classify_point(rows)
        res.update({"point": p["point"], "lat": _num(p["lat"]),
                    "lon": _num(p["lon"]), "traffic": p.get("traffic", "")})
        # red zones on busy paths come first
        res["priority"] = (1 if res["zone"] == "red" and res["traffic"] == "high"
                           else 2 if res["zone"] == "red" else 3)
        out.append(res)
    return out


def load_csv(name):
    with open(os.path.join(BASE, name), newline="") as f:
        return list(csv.DictReader(f))


if __name__ == "__main__":
    zones = classify_all(load_csv("readings.csv"), load_csv("points.csv"))
    path = os.path.join(BASE, "zones.csv")
    with open(path, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(zones[0].keys()))
        wr.writeheader(); wr.writerows(zones)
    for z in zones:
        print(f"{z['point']:<14} {z['zone']:<16} {z['cause']}")
    print(f"\nSaved {len(zones)} zones to {path}")
