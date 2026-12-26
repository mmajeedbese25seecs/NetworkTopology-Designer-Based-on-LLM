"""Zone classifier: turns raw readings into green / yellow / red zones.

Run on its own:   python analysis/zones.py
Thresholds come from config.yaml (backend.config) with optional overrides.
"""
from __future__ import annotations

import csv
import os
from statistics import median
from typing import Any

BASE = os.path.join(os.path.dirname(__file__), "..", "data")


def _defaults() -> dict:
    try:
        from backend.config import zone_thresholds, get_config
        z = zone_thresholds()
        c = get_config().get("congestion", {})
        return {
            "weak_rssi_dbm": z["weak_rssi_dbm"],
            "no_net_dl_mbps": z["no_net_dl_mbps"],
            "poor_dl_mbps": z["poor_dl_mbps"],
            "high_latency_ms": z["high_latency_ms"],
            "gw_bad_latency_ms": z["gw_bad_latency_ms"],
            "crowded_users": c.get("crowded_users", 8),
            "normal_users": c.get("normal_users", 2),
        }
    except Exception:
        return {
            "weak_rssi_dbm": -70,
            "no_net_dl_mbps": 0.5,
            "poor_dl_mbps": 10,
            "high_latency_ms": 100,
            "gw_bad_latency_ms": 50,
            "crowded_users": 8,
            "normal_users": 2,
        }


# Back-compat module-level names (tests / old scripts may import these)
_d = _defaults()
WEAK_RSSI_DBM = _d["weak_rssi_dbm"]
NO_NET_DL_MBPS = _d["no_net_dl_mbps"]
POOR_DL_MBPS = _d["poor_dl_mbps"]
HIGH_LATENCY_MS = _d["high_latency_ms"]
GW_BAD_LATENCY_MS = _d["gw_bad_latency_ms"]


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _med(rows, key):
    vals = [x for x in (_num(r.get(key)) for r in rows) if x is not None]
    return median(vals) if vals else None


def _mode(rows, key):
    vals = [r.get(key) for r in rows if r.get(key) not in (None, "")]
    if not vals:
        return None
    return max(set(vals), key=vals.count)


def classify_point(rows, thresholds: dict | None = None):
    """rows = all readings taken at ONE point. Returns a dict of results."""
    th = {**_defaults(), **(thresholds or {})}
    rssi = _med(rows, "rssi_dbm")
    dl = _med(rows, "dl_mbps")
    ul = _med(rows, "ul_mbps")
    gw = _med(rows, "gw_latency_ms")
    ext = _med(rows, "ext_latency_ms")
    jitter = _med(rows, "jitter_ms")
    dns = _med(rows, "dns_ms")
    loss = _med(rows, "ext_loss_pct")
    measured_users = _med(rows, "est_users")
    measured_cong = _med(rows, "congestion")
    aps_visible = _med(rows, "aps_visible")
    online = sum(int(float(r.get("online") or 0)) for r in rows) / max(len(rows), 1)

    if online < 0.5 or (dl is not None and dl < th["no_net_dl_mbps"]):
        zone = "red"
    elif rssi is not None and rssi < th["weak_rssi_dbm"]:
        zone = "yellow"
    elif (dl is not None and dl < th["poor_dl_mbps"]) or (
        ext is not None and ext > th["high_latency_ms"]
    ):
        zone = "green-congested"
    else:
        zone = "green-good"

    reason = _mode(rows, "offline_reason")
    if zone == "green-good":
        cause = "none"
        cause_layer = "none"
    elif zone == "red":
        cause = reason or "no connectivity (dead zone)"
        low = cause.lower()
        cause_layer = (
            "external" if "isp" in low or "uplink" in low
            else "campus" if "gateway does not answer" in low or "dns" in low
            else "wireless"
        )
    elif zone == "yellow":
        cause = "weak signal (too far from a router)"
        cause_layer = "wireless"
    elif gw is not None and gw > th["gw_bad_latency_ms"]:
        cause = "wireless link (router itself is slow)"
        cause_layer = "wireless"
    elif ext is not None and ext > th["high_latency_ms"]:
        if gw is not None and gw <= th["gw_bad_latency_ms"] and ext > 2 * th["high_latency_ms"]:
            cause = "external internet (campus path looks fine)"
            cause_layer = "external"
        else:
            cause = "campus network or internet (router is fine)"
            cause_layer = "campus"
    else:
        cause = "congestion or too many users on the access point"
        cause_layer = "wireless"

    if measured_users is not None:
        users = int(round(measured_users))
    else:
        users = th["crowded_users"] if zone == "green-congested" else th["normal_users"]
    if zone == "red":
        users = 0
    # The speed we measured is already our share of the AP; when the user
    # estimate came from the config instead, divide the speed by it.
    if dl is None or not users:
        per_user = None
    elif measured_users is not None:
        per_user = round(dl, 2)
    else:
        per_user = round(dl / users, 2)

    if measured_cong is not None and zone != "red":
        congestion = measured_cong
        if zone == "green-congested":
            congestion = max(congestion, 0.6)
    elif zone == "green-congested":
        congestion = 1.0
    elif zone == "green-good" and dl is not None:
        congestion = max(0.0, min(1.0, 1.0 - dl / max(th["poor_dl_mbps"] * 4, 1)))
    elif zone == "yellow":
        congestion = 0.4
    else:
        congestion = 1.0 if zone == "red" else 0.0

    return {
        "zone": zone,
        "cause": cause,
        "cause_layer": cause_layer,
        "n_readings": len(rows),
        "time": rows[0].get("time"),
        "rssi_dbm": rssi,
        "dl_mbps": dl,
        "ul_mbps": ul,
        "gw_latency_ms": gw,
        "ext_latency_ms": ext,
        "jitter_ms": jitter,
        "dns_ms": dns,
        "loss_pct": loss,
        "online_fraction": round(online, 2),
        "per_user_speed": per_user,
        "congestion": round(congestion, 3),
        "estimated_users": users,
        "aps_visible": aps_visible,
        "bssid": _mode(rows, "bssid"),
        "ssid": _mode(rows, "ssid"),
        "channel": _mode(rows, "channel"),
        "band": _mode(rows, "band"),
        "radio_type": _mode(rows, "radio_type"),
        "auto_traffic": _mode(rows, "traffic"),
    }


def classify_all(readings, points, thresholds: dict | None = None):
    """readings: list of dicts. points: list of dicts (point, lat, lon, traffic)."""
    by_point: dict[str, list] = {}
    for r in readings:
        by_point.setdefault(r["point"], []).append(r)
    out = []
    for p in points:
        rows = by_point.get(p["point"])
        if not rows:
            continue
        res = classify_point(rows, thresholds)
        lat = _num(p.get("lat"))
        lon = _num(p.get("lon"))
        # Prefer live lat/lon from a reading if point file missing coords
        if lat is None:
            lat = _med(rows, "lat")
        if lon is None:
            lon = _med(rows, "lon")
        res.update({
            "point": p["point"],
            "lat": lat,
            "lon": lon,
            "traffic": p.get("traffic", "") or res.get("auto_traffic") or "",
        })
        res["priority"] = (
            1 if res["zone"] == "red" and res["traffic"] == "high"
            else 2 if res["zone"] == "red"
            else 3
        )
        # Recommended action stub (AI report expands)
        res["action"] = _default_action(res)
        out.append(res)
    out.sort(key=lambda z: (z["priority"], z["point"]))
    return out


def _default_action(z: dict) -> str:
    if z["zone"] == "green-good":
        return "No action needed."
    if z["zone"] == "red":
        return "Add or move an access point closer; prioritise if foot traffic is high."
    if z["zone"] == "yellow":
        return "Move nearest AP closer or raise TX power / add a repeater."
    if z["cause_layer"] == "external":
        return "Escalate to ISP / edge firewall; wireless RF looks healthy."
    if z["cause_layer"] == "campus":
        return "Check campus uplink / core switch capacity and QoS."
    return "Split load onto another AP or upgrade capacity (more APs / wider channel)."


def load_csv(name):
    with open(os.path.join(BASE, name), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def enrich_metrics(zones: list[dict]) -> list[dict]:
    """Ensure heatmap-friendly aliases exist on each zone."""
    for z in zones:
        z.setdefault("signal", z.get("rssi_dbm"))
        z.setdefault("speed", z.get("dl_mbps"))
        z.setdefault("latency", z.get("ext_latency_ms"))
        z.setdefault("per_user_speed", z.get("per_user_speed"))
        z.setdefault("congestion", z.get("congestion"))
        z.setdefault("upload", z.get("ul_mbps"))
        z["zone_score"] = {"red": 0, "yellow": 1, "green-congested": 2, "green-good": 3}.get(z.get("zone"))
        z.setdefault("jitter", z.get("jitter_ms"))
        z.setdefault("users", z.get("estimated_users"))
    return zones


if __name__ == "__main__":
    zones = classify_all(load_csv("readings.csv"), load_csv("points.csv"))
    path = os.path.join(BASE, "zones.csv")
    if zones:
        with open(path, "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=list(zones[0].keys()))
            wr.writeheader()
            wr.writerows(zones)
        for z in zones:
            print(f"{z['point']:<14} {z['zone']:<16} {z['cause']}")
        print(f"\nSaved {len(zones)} zones to {path}")
    else:
        print("No zones (missing readings/points).")
