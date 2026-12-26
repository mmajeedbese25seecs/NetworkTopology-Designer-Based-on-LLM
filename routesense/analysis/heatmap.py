"""Heatmap: fills the gaps between survey points (IDW interpolation).

Run on its own to see a text preview:  python analysis/heatmap.py
"""
from __future__ import annotations

from analysis.geo import origin, to_xy, to_latlon, dist

# Metric aliases accepted by the API / UI
METRIC_ALIASES = {
    "connectivity": "zone_score",
    "upload": "ul_mbps",
    "jitter": "jitter_ms",
    "users": "estimated_users",
    "signal": "rssi_dbm",
    "speed": "dl_mbps",
    "latency": "ext_latency_ms",
    "congestion": "congestion",
    "per_user_speed": "per_user_speed",
    "rssi_dbm": "rssi_dbm",
    "dl_mbps": "dl_mbps",
    "ext_latency_ms": "ext_latency_ms",
}


def resolve_metric(metric: str) -> str:
    return METRIC_ALIASES.get(metric, metric)


def _heatmap_defaults() -> dict:
    try:
        from backend.config import heatmap_params
        p = heatmap_params()
        return {
            "n": int(p["grid_n"]),
            "max_dist": float(p["max_dist_m"]),
            "power": float(p["power"]),
            "pad": float(p["pad_m"]),
        }
    except Exception:
        return {"n": 42, "max_dist": 50.0, "power": 2.0, "pad": 30.0}


def idw_grid(zones, metric="dl_mbps", n=None, max_dist=None, power=None, pad=None,
             progress=None):
    """Inverse-distance-weighted grid of `metric` over the surveyed area.
    Cells farther than max_dist metres from any survey point are left out.
    """
    defaults = _heatmap_defaults()
    n = int(n if n is not None else defaults["n"])
    max_dist = float(max_dist if max_dist is not None else defaults["max_dist"])
    power = float(power if power is not None else defaults["power"])
    pad = float(pad if pad is not None else defaults["pad"])
    metric = resolve_metric(metric)

    pts = [
        z for z in zones
        if z.get(metric) is not None and z.get("lat") is not None and z.get("lon") is not None
    ]
    if not pts:
        return {"metric": metric, "cells": [], "n": n}

    if progress:
        progress(10, "Building grid")

    o = origin(pts)
    xy = [to_xy(z["lat"], z["lon"], o) for z in pts]
    vals = [z[metric] for z in pts]
    xs, ys = [p[0] for p in xy], [p[1] for p in xy]
    x0, x1, y0, y1 = min(xs) - pad, max(xs) + pad, min(ys) - pad, max(ys) + pad
    dx, dy = (x1 - x0) / n, (y1 - y0) / n
    cells = []
    values = [[None] * n for _ in range(n)]  # values[j][i], j = south -> north
    total = n * n
    done = 0
    for i in range(n):
        for j in range(n):
            cx, cy = x0 + (i + 0.5) * dx, y0 + (j + 0.5) * dy
            ds = [dist((cx, cy), p) for p in xy]
            if min(ds) > max_dist:
                done += 1
                continue
            if min(ds) < 0.5:
                v = vals[ds.index(min(ds))]
            else:
                w = [1.0 / d ** power for d in ds]
                v = sum(wi * vi for wi, vi in zip(w, vals)) / sum(w)
            la0, lo0 = to_latlon(x0 + i * dx, y0 + j * dy, o)
            la1, lo1 = to_latlon(x0 + (i + 1) * dx, y0 + (j + 1) * dy, o)
            cells.append({
                "lat0": la0, "lat1": la1, "lon0": lo0, "lon1": lo1,
                "value": round(v, 2),
            })
            values[j][i] = round(v, 3)
            done += 1
        if progress and i % max(1, n // 10) == 0:
            progress(10 + int(80 * done / total), f"Interpolating {metric}")

    if progress:
        progress(95, "Packaging heatmap")
    s_lat, w_lon = to_latlon(x0, y0, o)
    n_lat, e_lon = to_latlon(x1, y1, o)
    finite = [v for row in values for v in row if v is not None]
    return {
        "metric": metric, "cells": cells, "n": n,
        "grid": {"nx": n, "ny": n, "bounds": [s_lat, w_lon, n_lat, e_lon], "values": values},
        "min": min(finite) if finite else None, "max": max(finite) if finite else None,
        "points": [{"lat": z["lat"], "lon": z["lon"], "v": z[metric]} for z in pts],
    }


def available_layers() -> list[dict]:
    return [
        {"id": "connectivity", "label": "Connectivity (zones)", "unit": "", "field": "zone_score"},
        {"id": "upload", "label": "Upload speed", "unit": "Mbps", "field": "ul_mbps"},
        {"id": "jitter", "label": "Jitter", "unit": "ms", "field": "jitter_ms"},
        {"id": "users", "label": "Estimated users", "unit": "", "field": "estimated_users"},
        {"id": "signal", "label": "Signal (RSSI)", "unit": "dBm", "field": "rssi_dbm"},
        {"id": "speed", "label": "Download speed", "unit": "Mbps", "field": "dl_mbps"},
        {"id": "latency", "label": "Internet latency", "unit": "ms", "field": "ext_latency_ms"},
        {"id": "congestion", "label": "Congestion", "unit": "0–1", "field": "congestion"},
        {"id": "per_user_speed", "label": "Per-user speed", "unit": "Mbps", "field": "per_user_speed"},
    ]


if __name__ == "__main__":
    from analysis.zones import load_csv, classify_all
    zs = classify_all(load_csv("readings.csv"), load_csv("points.csv"))
    g = idw_grid(zs)
    print(f"{len(g['cells'])} cells for metric {g['metric']}")
