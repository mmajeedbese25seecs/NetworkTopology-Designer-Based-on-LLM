"""Random survey sites for the topology training set.

Each site is a rectangle (40 m to 900 m across) with random access points,
attenuating walls, broken-uplink rooms and a walking route. Readings along the
route come from a log-distance path-loss model with shadowing, the same physics
the simulator and the placement module use, so the training data matches what
the real pipeline produces from a real walk.
"""
from __future__ import annotations

import math
import random

from agent.measure import estimate_load, traffic_level

CH24 = ["1", "6", "11"]
CH5 = ["36", "44", "52", "100", "149", "157"]


def _site(rng: random.Random) -> dict:
    # Size mix covers all three routing rules: <100 m, 100-500 m, >500 m
    kind = rng.choices(["room", "building", "campus", "large"], weights=[2, 4, 4, 2.5])[0]
    w = {"room": rng.uniform(35, 90), "building": rng.uniform(90, 260),
         "campus": rng.uniform(250, 480), "large": rng.uniform(480, 900)}[kind]
    h = w * rng.uniform(0.35, 1.0)
    density = rng.uniform(0.5, 1.3)               # APs per 50 m x 50 m
    n_ap = max(1, min(10, round(w * h / 2500 * density)))
    aps = []
    for i in range(n_ap):
        band = rng.choice(["5 GHz", "5 GHz", "2.4 GHz"])
        users = rng.randint(15, 35) if rng.random() < 0.35 else rng.randint(1, 6)  # ~35% overloaded
        aps.append({
            "bssid": f"syn:{i:02d}", "x": rng.uniform(0, w), "y": rng.uniform(0, h),
            "band": band, "channel": rng.choice(CH5 if band == "5 GHz" else CH24),
            "radio_type": rng.choice(["802.11ax", "802.11ac", "802.11n"]),
            "p0": rng.uniform(-38, -29), "users": users,
        })
    walls = []
    for _ in range(rng.choice([0, 1, 1, 2, 3])):
        ww, wh = w * rng.uniform(0.15, 0.4), h * rng.uniform(0.15, 0.5)
        x0, y0 = rng.uniform(0, w - ww), rng.uniform(0, h - wh)
        walls.append({"x0": x0, "x1": x0 + ww, "y0": y0, "y1": y0 + wh, "db": rng.uniform(10, 24)})
    uplink_dead = []
    if rng.random() < 0.3:
        ww, wh = w * rng.uniform(0.08, 0.2), h * rng.uniform(0.1, 0.3)
        x0, y0 = rng.uniform(0, w - ww), rng.uniform(0, h - wh)
        uplink_dead.append({"x0": x0, "x1": x0 + ww, "y0": y0, "y1": y0 + wh})
    return {"w": w, "h": h, "aps": aps, "walls": walls, "uplink_dead": uplink_dead,
            "n": rng.uniform(1.9, 2.7), "shadow": rng.uniform(1.5, 3.5)}


def _route(site, rng):
    w, h = site["w"], site["h"]
    style = rng.choice(["loop", "zigzag", "random"])
    if style == "loop":
        m = rng.uniform(0.05, 0.15)
        pts = [(w * m, h * m), (w * (1 - m), h * m), (w * (1 - m), h * (1 - m)), (w * m, h * (1 - m)), (w * m, h * m)]
    elif style == "zigzag":
        rows = rng.randint(2, 4)
        pts = []
        for r in range(rows):
            y = h * (r + 0.5) / rows
            pts += [(w * 0.05, y), (w * 0.95, y)] if r % 2 == 0 else [(w * 0.95, y), (w * 0.05, y)]
    else:
        pts = [(rng.uniform(0, w), rng.uniform(0, h)) for _ in range(rng.randint(4, 8))]
    return pts


def _walk(route, step):
    out = []
    for (ax, ay), (bx, by) in zip(route, route[1:]):
        d = math.hypot(bx - ax, by - ay)
        n = max(1, int(d / step))
        for i in range(n):
            t = i / n
            out.append((ax + (bx - ax) * t, ay + (by - ay) * t))
    out.append(route[-1])
    return out


def _inside(r, x, y):
    return r["x0"] <= x <= r["x1"] and r["y0"] <= y <= r["y1"]


def _rssi(site, ap, x, y, rng):
    d = max(1.0, math.hypot(x - ap["x"], y - ap["y"]))
    loss = 0.0
    for wl in site["walls"]:
        if _inside(wl, x, y) != _inside(wl, ap["x"], ap["y"]):
            loss += wl["db"]
    return ap["p0"] - 10 * site["n"] * math.log10(d) - loss + rng.gauss(0, site["shadow"])


def _reading(site, x, y, rng, idx):
    scored = sorted(((_rssi(site, ap, x, y, rng), ap) for ap in site["aps"]), key=lambda t: -t[0])
    rssi, ap = scored[0]
    rssi = round(rssi)
    visible = [s for s in scored if s[0] > -92]
    cochannel = sum(1 for s in visible if s[1]["channel"] == ap["channel"])
    associated = rssi >= -86
    dead_uplink = any(_inside(r, x, y) for r in site["uplink_dead"])
    base = {
        "point": f"P-{idx:03d}", "time": "2026-12-01T12:00:00",
        "ssid": "Site" if associated else None, "bssid": ap["bssid"] if associated else None,
        "rssi_dbm": rssi if associated else None, "channel": ap["channel"] if associated else None,
        "band": ap["band"] if associated else None, "radio_type": ap["radio_type"] if associated else None,
        "aps_visible": len(visible) * rng.randint(2, 4), "cochannel_aps": cochannel,
    }
    if not associated or dead_uplink:
        reason = ("Gateway answers but the internet does not (campus uplink or ISP outage)"
                  if associated else "Wi-Fi association lost: out of every access point's range")
        return {**base, "dl_mbps": 0.0, "ul_mbps": 0.0, "online": 0, "ext_loss_pct": 100.0,
                "gw_latency_ms": round(rng.uniform(2, 6), 1) if associated else None,
                "est_users": 0, "congestion": 1.0, "traffic": rng.choice(["low", "medium", "high"]),
                "offline_reason": reason}
    cap = 400 if ap["band"] == "5 GHz" else 144
    phy = max(6.0, min(cap, cap * (rssi + 88) / 38))
    users = max(1, ap["users"] + rng.randint(-2, 2))
    dl = round(max(0.3, phy * 0.6 / users * rng.uniform(0.8, 1.15)), 2)
    gw = round(2 + users * rng.uniform(0.5, 1.2) + max(0, -70 - rssi) * 0.8 + rng.random() * 3, 1)
    ext = round(gw + rng.uniform(8, 25) + users * rng.uniform(1.5, 3.0), 1)
    est_users, cong = estimate_load(dl, phy, rssi, cochannel, 1)
    return {**base, "rate_mbps": str(round(phy)), "dl_mbps": dl, "ul_mbps": round(dl * rng.uniform(0.3, 0.6), 2),
            "online": 1, "gw_latency_ms": gw, "ext_latency_ms": ext, "ext_loss_pct": 0.0,
            "jitter_ms": round(1 + users * 0.5 + rng.random() * 4, 1), "dns_ms": round(8 + rng.random() * 30, 1),
            "est_users": est_users, "congestion": cong,
            "traffic": traffic_level(est_users, base["aps_visible"]), "offline_reason": None}


def make_survey(seed: int, lat0=33.6428, lon0=72.9935):
    """Returns (readings, points) like a real automatic survey would store."""
    rng = random.Random(seed)
    site = _site(rng)
    span = max(site["w"], site["h"])
    step = max(4.0, span / rng.uniform(25, 70))   # 25 to 70 samples along the longest side
    pts = _walk(_route(site, rng), step)
    readings, points = [], []
    cos = math.cos(math.radians(lat0))
    for i, (x, y) in enumerate(pts, 1):
        x += rng.uniform(-1.5, 1.5)
        y += rng.uniform(-1.5, 1.5)
        r = _reading(site, x, y, rng, i)
        r["lat"] = round(lat0 + y / 111_320.0, 7)
        r["lon"] = round(lon0 + x / (111_320.0 * cos), 7)
        readings.append(r)
        points.append({"point": r["point"], "lat": r["lat"], "lon": r["lon"], "traffic": r["traffic"]})
    return readings, points, site
