"""Simulated campus walk for demos and tests.

A virtual surveyor walks a loop around a centre point while three access points
serve the area. One AP is overloaded (green-congested), the far corner of the
loop is out of every AP's reach (red, Wi-Fi lost), and one corridor has Wi-Fi
but no internet (red, uplink fault). The radio numbers come from a
log-distance path-loss model, so the result looks like a real walk.
"""
from __future__ import annotations

import math
import random
from datetime import datetime

from agent.measure import estimate_load, traffic_level

# Positions are metres east (x) / north (y) of the survey centre.
APS = [
    {"bssid": "sim:ap:01", "x": -95, "y": 40, "channel": "1", "band": "2.4 GHz",
     "radio_type": "802.11ax", "users": 3, "p0": -31},
    {"bssid": "sim:ap:02", "x": 20, "y": -62, "channel": "36", "band": "5 GHz",
     "radio_type": "802.11ax", "users": 26, "p0": -30},
    {"bssid": "sim:ap:03", "x": 10, "y": 68, "channel": "6", "band": "2.4 GHz",
     "radio_type": "802.11n", "users": 5, "p0": -32},
    {"bssid": "sim:ap:04", "x": -40, "y": -60, "channel": "149", "band": "5 GHz",
     "radio_type": "802.11ac", "users": 4, "p0": -31},
]
# Loop walked by the surveyor (metres). The eastern leg is far from all APs.
ROUTE = [(-110, -50), (-110, 75), (40, 75), (150, 75), (170, -10),
         (150, -70), (40, -70), (-110, -50)]
# Corridor where Wi-Fi works but the uplink is broken.
UPLINK_DEAD = {"x0": -110, "x1": -60, "y0": -60, "y1": -10}
# Concrete block east of x=115 m: every signal loses 22 dB crossing into it.
WALL_X = 115
WALL_DB = 22
PATH_LOSS_N = 2.3
OFFLINE_RSSI = -86
SSID = "Campus-WiFi (simulated)"


def _rssi(ap, x, y):
    d = max(1.0, math.hypot(x - ap["x"], y - ap["y"]))
    wall = WALL_DB if (x > WALL_X) != (ap["x"] > WALL_X) else 0
    return ap["p0"] - 10 * PATH_LOSS_N * math.log10(d) - wall


class SimWorld:
    def __init__(self, lat0: float, lon0: float, speed_mps: float = 6.0, seed: int | None = None):
        self.lat0, self.lon0 = lat0, lon0
        self.speed = speed_mps          # metres per tick (time is accelerated)
        self.rng = random.Random(seed)
        self.seg = 0
        self.t = 0.0                    # position along current segment (0..1)
        self.x, self.y = ROUTE[0]
        self.laps = 0

    # ---- geometry
    def latlon(self, x=None, y=None):
        x = self.x if x is None else x
        y = self.y if y is None else y
        lat = self.lat0 + y / 111_320.0
        lon = self.lon0 + x / (111_320.0 * math.cos(math.radians(self.lat0)))
        return round(lat, 7), round(lon, 7)

    def step(self):
        """Advance the surveyor along the loop by one tick."""
        remaining = self.speed
        while remaining > 0:
            a, b = ROUTE[self.seg], ROUTE[(self.seg + 1) % len(ROUTE)]
            seg_len = math.hypot(b[0] - a[0], b[1] - a[1])
            left = (1 - self.t) * seg_len
            if remaining < left:
                self.t += remaining / seg_len
                remaining = 0
            else:
                remaining -= left
                self.seg = (self.seg + 1) % (len(ROUTE) - 1)
                self.t = 0.0
                if self.seg == 0:
                    self.laps += 1
            a, b = ROUTE[self.seg], ROUTE[(self.seg + 1) % len(ROUTE)]
            self.x = a[0] + (b[0] - a[0]) * self.t
            self.y = a[1] + (b[1] - a[1]) * self.t
        # small lateral wobble so the track looks hand walked
        return self.latlon(self.x + self.rng.uniform(-1, 1), self.y + self.rng.uniform(-1, 1))

    # ---- radio
    def _best_ap(self):
        scored = [(_rssi(ap, self.x, self.y) + self.rng.gauss(0, 1.8), ap) for ap in APS]
        scored.sort(key=lambda t: t[0], reverse=True)
        return scored

    def _in_uplink_dead(self):
        r = UPLINK_DEAD
        return r["x0"] <= self.x <= r["x1"] and r["y0"] <= self.y <= r["y1"]

    def online(self) -> bool:
        rssi, _ = self._best_ap()[0]
        return rssi >= OFFLINE_RSSI and not self._in_uplink_dead()

    def sample(self, point: str) -> dict:
        scored = self._best_ap()
        rssi, ap = scored[0]
        rssi = round(rssi)
        visible = [s for s in scored if s[0] > -92]
        cochannel = sum(1 for s in visible if s[1]["channel"] == ap["channel"])
        associated = rssi >= OFFLINE_RSSI
        uplink_dead = self._in_uplink_dead()
        now = datetime.now().isoformat(timespec="seconds")
        base = {
            "time": now, "point": point,
            "ssid": SSID if associated else None,
            "bssid": ap["bssid"] if associated else None,
            "rssi_dbm": rssi if associated else None,
            "signal_pct": max(0, min(100, 2 * (rssi + 100))) if associated else None,
            "channel": ap["channel"] if associated else None,
            "band": ap["band"] if associated else None,
            "radio_type": ap["radio_type"] if associated else None,
            "aps_visible": len(visible) * 3 + self.rng.randint(0, 2),
            "cochannel_aps": cochannel,
        }
        if not associated or uplink_dead:
            gw_ok = associated and uplink_dead
            reason = (
                "Gateway answers but the internet does not (campus uplink or ISP outage)"
                if gw_ok else "Wi-Fi association lost: out of every access point's range"
            )
            return {**base,
                    "rate_mbps": None,
                    "gw_latency_ms": round(3 + self.rng.random() * 2, 1) if gw_ok else None,
                    "gw_loss_pct": 0.0 if gw_ok else 100.0,
                    "ext_latency_ms": None, "ext_loss_pct": 100.0,
                    "jitter_ms": None, "dns_ms": None,
                    "dl_mbps": 0.0, "ul_mbps": 0.0, "online": 0,
                    "est_users": 0, "congestion": 1.0, "traffic": "medium",
                    "offline_reason": reason}
        cap = 400 if ap["band"] == "5 GHz" else 144
        phy = max(6.0, min(cap, cap * (rssi + 88) / 38))
        users = ap["users"] + self.rng.randint(-1, 2)
        dl = phy * 0.6 / max(1, users) * self.rng.uniform(0.85, 1.1)
        dl = round(max(0.3, dl), 2)
        ul = round(dl * self.rng.uniform(0.35, 0.6), 2)
        gw = round(2 + users * 0.9 + self.rng.random() * 3 + max(0, -70 - rssi) * 0.8, 1)
        ext = round(gw + 14 + users * 2.4 + self.rng.random() * 8, 1)
        est_users, congestion = estimate_load(dl, phy, rssi, cochannel, 1)
        return {**base,
                "rate_mbps": str(round(phy)),
                "gw_latency_ms": gw, "gw_loss_pct": 0.0 if rssi > -78 else 10.0,
                "ext_latency_ms": ext, "ext_loss_pct": 0.0 if rssi > -80 else 15.0,
                "jitter_ms": round(1 + users * 0.6 + self.rng.random() * 4, 1),
                "dns_ms": round(8 + self.rng.random() * 25 + users, 1),
                "dl_mbps": dl, "ul_mbps": ul, "online": 1,
                "est_users": est_users, "congestion": congestion,
                "traffic": traffic_level(est_users, base["aps_visible"]),
                "offline_reason": None}
