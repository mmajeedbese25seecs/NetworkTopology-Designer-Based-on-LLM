"""Generate a realistic (SIMULATED) Wi-Fi survey walk of NUST H-12 as an uploadable CSV.

    python tools/make_nust_survey.py            ->  data/nust_campus_survey.csv

The walk follows real campus roads (OpenStreetMap, tools/data/nust_osm.json) and enters the
real building outlines. Network behaviour per place:

  buildings        always green (departments, SEECS, RIMMS, IAEC, IGIS, CIPS, hostels);
                   users per AP fall from the morning peak to 5 pm
  cafes            Concordia 1 and 2: online but congested (slow, high latency)
  roads            no router: red, except yellow (weak) where the road passes right beside a building
  parkings         red, except yellow (weak) when the lot is next to a building
  grounds          playgrounds and open grounds: always red
  Masjid           one weak router in a corner: most of the building is dead

The day runs 09:00 to about 17:00. The data is simulated, not measured.
"""
from __future__ import annotations

import csv
import heapq
import json
import math
import os
import random
from collections import defaultdict
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OSM_FILE = os.path.join(HERE, "data", "nust_osm.json")
OUT = os.path.join(ROOT, "data", "nust_campus_survey.csv")

LAT0, LON0 = 33.6435, 72.9890
KX = 111_320.0 * math.cos(math.radians(LAT0))
KY = 110_540.0
SSID = "NUST-WiFi"
DAY = datetime(2026, 12, 21, 9, 0, 0)          # a Monday
END_HOUR = 17.0
WALK_MPS = 1.25
SPACING = {"road": 22.0, "parking": 20.0, "ground": 22.0, "dept": 14.0,
           "c1": 14.0, "c2": 14.0, "masjid": 12.0}
ROAD_TYPES = {"service", "footway", "residential", "unclassified", "path", "track",
              "living_street", "pedestrian"}

rng = random.Random(2026)


# ------------------------------------------------------------------ geometry
def xy(lat, lon):
    return ((lon - LON0) * KX, (lat - LAT0) * KY)


def latlon(x, y):
    return (round(LAT0 + y / KY, 7), round(LON0 + x / KX, 7))


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def centroid(poly):
    return (sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly))


def inside(pt, poly):
    x, y = pt
    c = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-12) + x1:
            c = not c
    return c


def rect(lat, lon, w, h):
    cx, cy = xy(lat, lon)
    return [(cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2), (cx + w / 2, cy + h / 2), (cx - w / 2, cy + h / 2)]


# ------------------------------------------------------------------ map data
osm = json.load(open(OSM_FILE, encoding="utf-8"))["elements"]
polys = {}
for e in osm:
    if e["type"] == "way" and e.get("geometry") and "highway" not in e.get("tags", {}):
        pts = [xy(p["lat"], p["lon"]) for p in e["geometry"]]
        if len(pts) > 3 and dist(pts[0], pts[-1]) < 0.5:
            pts = pts[:-1]
        polys[e["id"]] = pts

# Two places are multipolygons the cached extract does not hold; outlines taken from the
# OpenStreetMap basemap relative to the neighbouring labelled buildings.
polys["NBS"] = rect(33.64420, 72.99120, 70, 45)          # NUST Business School
polys["HELIPAD"] = rect(33.64470, 72.98945, 60, 45)      # helipad ground
polys["CONVOCATION"] = rect(33.64285, 72.99225, 50, 50)  # convocation ground

graph = defaultdict(dict)
loop = None
for e in osm:
    t = e.get("tags", {})
    if e["type"] != "way" or t.get("highway") not in ROAD_TYPES | {"unclassified"}:
        continue
    pts = [xy(p["lat"], p["lon"]) for p in e["geometry"]]
    keys = [(round(p["lat"], 7), round(p["lon"], 7)) for p in e["geometry"]]
    for (ka, pa), (kb, pb) in zip(zip(keys, pts), zip(keys[1:], pts[1:])):
        d = dist(pa, pb)
        graph[ka][kb] = d
        graph[kb][ka] = d
    if t.get("name") == "Indus Loop" and len(pts) > 100 and dist(pts[0], pts[-1]) > 1:
        loop = pts                                         # the big campus ring
def _main_component():
    """Keep only the connected road network (drops a few isolated stubs)."""
    best = set()
    seen = set()
    for s in graph:
        if s in seen:
            continue
        comp, stack = {s}, [s]
        while stack:
            for v in graph[stack.pop()]:
                if v not in comp:
                    comp.add(v)
                    stack.append(v)
        seen |= comp
        if len(comp) > len(best):
            best = comp
    return best


_keep = _main_component()
graph = defaultdict(dict, {k: {v: w for v, w in nb.items() if v in _keep} for k, nb in graph.items() if k in _keep})
node_xy = {k: xy(*k) for k in graph}
if loop[0] != loop[-1]:
    loop = loop + [loop[0]]
LOOP_CW = sum((b[0] - a[0]) * (b[1] + a[1]) for a, b in zip(loop, loop[1:])) > 0


def nearest_node(p):
    return min(node_xy, key=lambda k: dist(node_xy[k], p))


def road_path(a, b):
    """Shortest walk on the campus road network from point a to point b."""
    s, t = nearest_node(a), nearest_node(b)
    best, prev, pq = {s: 0.0}, {}, [(0.0, s)]
    while pq:
        d, u = heapq.heappop(pq)
        if u == t:
            break
        if d > best[u]:
            continue
        for v, w in graph[u].items():
            nd = d + w
            if nd < best.get(v, 1e18):
                best[v], prev[v] = nd, u
                heapq.heappush(pq, (nd, v))
    path, u = [t], t
    while u != s:
        u = prev[u]
        path.append(u)
    return [a] + [node_xy[k] for k in reversed(path)] + [b]


def loop_path(a, b, direction="short"):
    """Walk along the Indus Loop ring from the point nearest a to the point nearest b."""
    ring = loop[:-1]
    n = len(ring)
    i = min(range(n), key=lambda k: dist(ring[k], a))
    j = min(range(n), key=lambda k: dist(ring[k], b))

    def walk(step):
        out, k = [ring[i]], i
        while k != j:
            k = (k + step) % n
            out.append(ring[k])
        return out

    fwd, back = walk(1), walk(-1)
    length = lambda p: sum(dist(u, v) for u, v in zip(p, p[1:]))
    if direction == "short":
        seg = fwd if length(fwd) <= length(back) else back
    else:                                    # "cw" or "ccw" on the map
        seg = fwd if (direction == "cw") == LOOP_CW else back
    return road_path(a, seg[0])[:-1] + seg


def interior_walk(poly, frm):
    """A loop inside a building or lot: enter at the edge nearest the walker, go round, leave."""
    c = centroid(poly)
    shrink = 0.55 if len(poly) > 4 else 0.5
    ring = [(c[0] + (x - c[0]) * shrink, c[1] + (y - c[1]) * shrink) for x, y in poly]
    k = min(range(len(ring)), key=lambda i: dist(ring[i], frm))
    ring = ring[k:] + ring[:k]
    return ring + [ring[0], c]


# ------------------------------------------------------------------ access points
AP_CH5 = ["36", "40", "44", "48", "149", "153", "157", "161"]
aps = []          # dicts: id, x, y, bssid, channel, band, building, kind


def add_aps(key, kind, per_m2=650.0, corner=False):
    poly = polys[key]
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))) / 2
    if corner:                                      # one router in a corner (masjid)
        pts = [max(poly, key=lambda p: p[0] + p[1])]
    else:
        n = max(1, round(area / per_m2))
        step = math.sqrt(area / n)
        pts = []
        y = min(ys) + step / 2
        while y < max(ys):
            x = min(xs) + step / 2
            while x < max(xs):
                if inside((x, y), poly):
                    pts.append((x, y))
                x += step
            y += step
        pts = pts or [centroid(poly)]
    for p in pts:
        i = len(aps)
        two4 = kind in ("c1", "c2")
        aps.append({"id": f"{key}-{i}", "x": p[0], "y": p[1], "building": key, "kind": kind,
                    "bssid": "a4:6c:2a:%02x:%02x:%02x" % (i // 256, i % 256, rng.randrange(256)),
                    "band": "2.4 GHz" if two4 else "5 GHz",
                    "channel": ["1", "6", "11"][i % 3] if two4 else AP_CH5[i % len(AP_CH5)]})


# id -> (label, network kind, users per AP at the morning peak)
DEPTS = {
    661630148: ("SEECS UG Block", 40), 208969441: ("IAEC", 26), 209668231: ("RIMMS", 22),
    1056118368: ("Central Library", 32), 209141896: ("NUST Main Office", 12),
    209836876: ("NUST Auditorium", 20), 1473385368: ("NUST Law School", 16), "NBS": ("NUST Business School", 30),
    208827279: ("ASAB", 20), 738027653: ("SADA", 24), 536942055: ("S3H", 22), 209832837: ("NUST Old Gym", 10),
    661630147: ("SEECS PG Block", 18), 209836754: ("SEECS Faculty Block", 10), 1253900709: ("IGIS", 18),
    1359811158: ("CIPS", 18), 208959445: ("NUST Ibrahim Mess", 14),
    # hostels
    209835326: ("Zainab Hostel", 24), 1152594118: ("Khadija Hostel", 24), 209832719: ("Rumi II Hostel", 22),
    1213729204: ("Fatima I Hostel", 22), 1035938240: ("Fatima III Hostel", 20),
    209091615: ("Ghazali Hostel", 26), 209090692: ("Attar Hostel", 24),
}
for k in DEPTS:
    add_aps(k, "dept")
add_aps(209650351, "c2", per_m2=900)      # Concordia 2
add_aps(208966900, "c1", per_m2=900)      # Concordia 1
add_aps(208960114, "masjid", corner=True)


def nearest_ap(p, building=None):
    pool = [a for a in aps if building is None or a["building"] == building]
    return min(pool, key=lambda a: dist((a["x"], a["y"]), p))


BUILDINGS = [polys[k] for k in {a["building"] for a in aps}]   # every place with routers
ROAD_BESIDE_M = 12.0       # a road sample this close to a building wall gets a weak signal
PARKING_NEAR_M = 20.0      # a lot this close to a building gets a weak signal


def seg_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy + 1e-12)))
    return dist(p, (a[0] + t * dx, a[1] + t * dy))


def poly_dist(p, poly):
    if inside(p, poly):
        return 0.0
    return min(seg_dist(p, a, b) for a, b in zip(poly, poly[1:] + poly[:1]))


def dist_to_building(p):
    return min(poly_dist(p, poly) for poly in BUILDINGS)


def _lot_near_building(lot):
    return min(min(poly_dist(v, b) for v in lot) for b in BUILDINGS) <= PARKING_NEAR_M


# ------------------------------------------------------------------ the walk
P = {
    "SEECS_UG": 661630148, "SEECS_PARK": 209651866, "C2": 209650351, "MASJID": 208960114,
    "IAEC_RIMMS_PARK": 209666241, "IAEC": 208969441, "RIMMS": 209668231, "LIB": 1056118368,
    "MAIN": 209141896, "AUD": 209836876, "LAW": 1473385368, "NBS": "NBS", "NBS_PARK": 209851873,
    "HELI": "HELIPAD", "CIPS_PARK": 1359811159, "ASAB": 208827279, "SADA": 738027653, "C1": 208966900,
    "SADA_PARK": 1359817911, "S3H": 536942055, "GYM": 209832837, "MAIN_PARK": 209836914,
    "CONV": "CONVOCATION",
    "SEECS_PG": 661630147, "SEECS_FAC": 209836754, "IGIS": 1253900709, "CIPS": 1359811158,
    "IBRAHIM": 208959445, "ZAINAB": 209835326, "KHADIJA": 1152594118, "RUMI": 209832719,
    "FATIMA1": 1213729204, "FATIMA3": 1035938240, "GHAZALI": 209091615, "ATTAR": 209090692,
}
GATE15 = xy(33.642092, 72.985711)
GREEN_MASJID_ROUTE = xy(33.644790, 72.986340)
ADMIN_FRONT = xy(33.644629, 72.984815)
IQBAL = xy(33.645454, 72.985562)
SCHOLAR_NW = xy(33.64470, 72.98815)
C2_ROAD = xy(33.643005, 72.988427)

KIND_OF = {"SEECS_PARK": "parking", "IAEC_RIMMS_PARK": "parking", "NBS_PARK": "parking", "CIPS_PARK": "parking",
           "SADA_PARK": "parking", "MAIN_PARK": "parking", "HELI": "ground", "CONV": "ground",
           "C1": "c1", "C2": "c2", "MASJID": "masjid"}
PARKING_BY_BUILDING = {P[k] for k, v in KIND_OF.items() if v == "parking" and _lot_near_building(polys[P[k]])}

ITINERARY = [
    ("in", "SEECS_UG"), ("go", "SEECS_PG"), ("in", "SEECS_PG"), ("go", "SEECS_FAC"), ("in", "SEECS_FAC"),
    ("go", "SEECS_PARK"), ("in", "SEECS_PARK"),
    ("go", "C2"), ("in", "C2"),
    ("go", "GHAZALI"), ("in", "GHAZALI"), ("go", "ATTAR"), ("in", "ATTAR"),
    ("loop", GATE15, "short"),
    ("go", "FATIMA1"), ("in", "FATIMA1"), ("go", "FATIMA3"), ("in", "FATIMA3"),
    ("go", "MASJID"), ("in", "MASJID"),
    ("go", "IAEC_RIMMS_PARK"), ("in", "IAEC_RIMMS_PARK"),
    ("go", "IAEC"), ("in", "IAEC"),
    ("go", "RIMMS"), ("in", "RIMMS"),
    ("go", "CIPS"), ("in", "CIPS"),
    ("go", "MASJID"), ("to", GREEN_MASJID_ROUTE), ("to", ADMIN_FRONT),
    ("loop", IQBAL, "short"),
    ("to", SCHOLAR_NW), ("go", "CONV"), ("in", "CONV"),
    ("go", "LIB"), ("in", "LIB"), ("go", "MAIN"), ("in", "MAIN"), ("go", "AUD"), ("in", "AUD"),
    ("go", "LAW"), ("in", "LAW"),
    ("go", "NBS"), ("in", "NBS"), ("go", "NBS_PARK"), ("in", "NBS_PARK"),
    ("go", "HELI"), ("in", "HELI"), ("go", "IGIS"), ("in", "IGIS"), ("go", "IBRAHIM"), ("in", "IBRAHIM"),
    ("go", "CIPS_PARK"), ("in", "CIPS_PARK"),
    ("to", IQBAL),
    ("loop", "ASAB", "short"), ("in", "ASAB"), ("go", "SADA"), ("in", "SADA"),
    ("go", "C1"), ("in", "C1"),
    ("go", "SADA_PARK"), ("in", "SADA_PARK"),
    ("loop", "GYM", "short"),
    ("go", "S3H"), ("in", "S3H"), ("go", "GYM"), ("in", "GYM"),
    ("go", "RUMI"), ("in", "RUMI"), ("go", "ZAINAB"), ("in", "ZAINAB"), ("go", "KHADIJA"), ("in", "KHADIJA"),
    ("loop", "MAIN_PARK", "short"), ("in", "MAIN_PARK"),
    # once round the rest of the Indus Loop, through the CIPS lot, and back to Concordia 2
    ("loop", "CIPS_PARK", "cw"), ("in", "CIPS_PARK"),
    ("loop", C2_ROAD, "ccw"), ("to", C2_ROAD),
]


def target_xy(t):
    return t if isinstance(t, tuple) else centroid(polys[P[t]])


def build_legs():
    legs, pos = [], None
    for step in ITINERARY:
        op, t = step[0], step[1]
        if op == "in":
            poly = polys[P[t]]
            start = pos or centroid(poly)
            kind = KIND_OF.get(t, "dept")
            pts = interior_walk(poly, start)
            legs.append((kind, ([pos] if pos else []) + pts, P[t]))
        elif op == "go":
            dest = target_xy(t)
            poly = polys[P[t]]
            edge = min(poly, key=lambda p: dist(p, pos))
            legs.append(("road", road_path(pos, edge), None))
            pts = legs[-1][1]
        elif op == "to":
            legs.append(("road", road_path(pos, t), None))
        elif op == "loop":
            legs.append(("road", loop_path(pos, target_xy(t), step[2]), None))
        pos = legs[-1][1][-1]
    return legs


def resample(legs):
    """Samples along the whole walk, spaced by place type, continuous across legs."""
    out, carry = [], 0.0
    for kind, pts, place in legs:
        gap = SPACING[kind]
        need = gap - carry if out else 0.0
        for a, b in zip(pts, pts[1:]):
            seg = dist(a, b)
            while seg > 0 and need <= seg:
                f = need / seg if seg else 0
                p = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
                if not out or dist(p, out[-1]["xy"]) > 4:
                    out.append({"xy": p, "kind": kind, "place": place})
                a, seg, need = p, seg - need, gap
            need -= seg
        carry = gap - need
    return out


# ------------------------------------------------------------------ network behaviour
def users_factor(hour):
    if hour <= 11.5:
        return 1.0
    return max(0.3, 1.0 - 0.7 * (hour - 11.5) / (END_HOUR - 11.5))


def visible(p):
    near = [a for a in aps if dist((a["x"], a["y"]), p) < 70]
    return near


def online_row(p, ap, rssi, users, dl, ext, cong):
    near = visible(p)
    return {
        "ssid": SSID, "bssid": ap["bssid"], "rssi_dbm": round(rssi), "signal_pct": max(0, min(100, 2 * (round(rssi) + 100))),
        "channel": ap["channel"], "band": ap["band"],
        "rate_mbps": str(round(rng.uniform(300, 866), 1) if ap["band"] == "5 GHz" else round(rng.uniform(72, 144), 1)),
        "radio_type": "802.11ac" if ap["band"] == "5 GHz" else "802.11n",
        "gw_latency_ms": round(rng.uniform(2, 9) + (25 if cong > 0.8 else 0), 1), "gw_loss_pct": 0,
        "ext_latency_ms": round(ext, 1), "ext_loss_pct": round(max(0, rng.gauss(0.5, 0.5)) + (8 if cong > 0.8 else 0), 1),
        "dl_mbps": round(dl, 2), "ul_mbps": round(dl * rng.uniform(0.3, 0.55), 2),
        "jitter_ms": round(rng.uniform(2, 9) * (4 if cong > 0.8 else 1), 1), "dns_ms": round(rng.uniform(14, 45) * (3 if cong > 0.8 else 1), 1),
        "aps_visible": len(near), "cochannel_aps": max(0, sum(1 for a in near if a["channel"] == ap["channel"]) - 1),
        "est_users": int(round(users)), "congestion": round(cong, 2), "online": 1, "offline_reason": "",
    }


def offline_row(p, reason, ap=None, rssi=None):
    near = visible(p)
    return {"ssid": SSID if ap else "", "bssid": ap["bssid"] if ap else "", "rssi_dbm": round(rssi) if rssi is not None else "",
            "signal_pct": max(0, 2 * (round(rssi) + 100)) if rssi is not None else "", "channel": ap["channel"] if ap else "",
            "band": ap["band"] if ap else "", "rate_mbps": "", "radio_type": "", "gw_latency_ms": "", "gw_loss_pct": 100 if not ap else "",
            "ext_latency_ms": "", "ext_loss_pct": 100, "dl_mbps": 0, "ul_mbps": 0, "jitter_ms": "", "dns_ms": "",
            "aps_visible": len(near), "cochannel_aps": "", "est_users": "", "congestion": "", "online": 0, "offline_reason": reason}


_c2_count = [0]
NO_AP = "Wi-Fi association lost: out of every access point's range"
OVERLOADED = "Connected to Wi-Fi but the access point is overloaded: requests time out"


def reading(s, hour):
    p, kind, place = s["xy"], s["kind"], s["place"]
    f = users_factor(hour)
    if kind == "dept":
        ap = nearest_ap(p, place)
        d = max(dist((ap["x"], ap["y"]), p), 1.0)
        rssi = max(-67, -36 - 22 * math.log10(d) + rng.gauss(0, 2))
        users = max(3, DEPTS[place][1] * f + rng.gauss(0, 2.5))
        dl = max(12.5, 48 - 0.55 * users + rng.gauss(0, 4))
        return online_row(p, ap, rssi, users, dl, rng.uniform(22, 65), min(0.55, users / 75))
    if kind == "c2":                            # cafe: always online, always congested
        ap = nearest_ap(p, place)
        rssi = -52 - rng.uniform(0, 12)
        users = rng.uniform(85, 130) * (0.6 + 0.4 * f)
        return online_row(p, ap, rssi, users, rng.uniform(1.2, 4.5), rng.uniform(180, 420), rng.uniform(0.86, 0.97))
    if kind == "c1":                            # cafe: always online, always congested
        ap = nearest_ap(p, place)
        rssi = -50 - rng.uniform(0, 12)
        users = rng.uniform(60, 95) * (0.6 + 0.4 * f)
        return online_row(p, ap, rssi, users, rng.uniform(2.5, 8.5), rng.uniform(115, 260), rng.uniform(0.72, 0.9))
    if kind == "masjid":
        ap = nearest_ap(p, place)
        d = max(dist((ap["x"], ap["y"]), p), 1.0)
        rssi = -38 - 26 * math.log10(d) + rng.gauss(0, 2.5)
        if rssi < -80:
            return offline_row(p, NO_AP)
        return online_row(p, ap, rssi, rng.uniform(6, 14), rng.uniform(3, 8) if rssi < -70 else rng.uniform(10, 18),
                          rng.uniform(60, 120), 0.4)
    if kind == "ground":                     # playgrounds / open grounds: always red
        return offline_row(p, NO_AP)
    if kind == "parking":                    # red, unless the lot sits next to a building
        return weak_row(p) if place in PARKING_BY_BUILDING else offline_row(p, NO_AP)
    # road: red, unless it passes right beside a building
    return weak_row(p) if dist_to_building(p) <= ROAD_BESIDE_M else offline_row(p, NO_AP)


def weak_row(p):
    """Spill-over from a building's routers through the wall: online but weak (yellow)."""
    ap = nearest_ap(p)
    rssi = rng.uniform(-79, -72)
    return online_row(p, ap, rssi, rng.uniform(4, 12), rng.uniform(2.0, 7.5), rng.uniform(70, 140), 0.45)


RED_GAP = {"road": 75.0, "parking": 45.0, "ground": 45.0}   # metres between two red dots


def always_red(s):
    """Samples whose reading is red by rule (no router in reach)."""
    k = s["kind"]
    if k == "ground":
        return True
    if k == "parking":
        return s["place"] not in PARKING_BY_BUILDING
    if k == "road":
        return dist_to_building(s["xy"]) > ROAD_BESIDE_M
    return False


def thin_reds(samples):
    """Keep every green/yellow sample, but only one red dot every RED_GAP metres, so the map
    shows a sparse line of red along dead roads instead of a solid red trail."""
    out, last_red = [], None
    for s in samples:
        if always_red(s):
            if last_red is not None and dist(s["xy"], last_red["xy"]) < RED_GAP[s["kind"]] \
                    and last_red["kind"] == s["kind"]:
                continue
            last_red = s
        out.append(s)
    return out


def main():
    legs = build_legs()
    samples = thin_reds(resample(legs))
    walk_kinds = {"road", "parking", "ground"}
    walk_m = sum(dist(a["xy"], b["xy"]) for a, b in zip(samples, samples[1:]) if b["kind"] in walk_kinds)
    n_in = sum(1 for s in samples if s["kind"] not in walk_kinds)
    n_walk = len(samples) - n_in
    pause = 4.0                                   # seconds a road sample takes on average
    dwell = max(20.0, ((END_HOUR - 9.0) * 3600 - walk_m / WALK_MPS - n_walk * pause) / max(n_in, 1))

    rows, t, prev = [], DAY, None
    for i, s in enumerate(samples, 1):
        if prev is not None:
            step = dist(prev["xy"], s["xy"]) / WALK_MPS
            t += timedelta(seconds=step + (dwell * rng.uniform(0.8, 1.2) if s["kind"] not in walk_kinds
                                           else rng.uniform(0.5, 1.5) * pause))
        hour = t.hour + t.minute / 60
        lat, lon = latlon(*s["xy"])
        r = {"time": t.strftime("%Y-%m-%dT%H:%M:%S"), "point": f"P-{i:03d}", "lat": lat, "lon": lon}
        r.update(reading(s, hour))
        r["place"] = DEPTS[s["place"]][0] if s["kind"] == "dept" else s["kind"]
        rows.append(r)
        prev = s

    cols = ["time", "point", "lat", "lon", "ssid", "bssid", "rssi_dbm", "signal_pct", "channel", "band", "rate_mbps",
            "radio_type", "gw_latency_ms", "gw_loss_pct", "ext_latency_ms", "ext_loss_pct", "dl_mbps", "ul_mbps",
            "jitter_ms", "dns_ms", "aps_visible", "cochannel_aps", "est_users", "congestion", "online", "offline_reason"]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    # summary
    from collections import Counter
    by = defaultdict(Counter)
    for r in rows:
        state = "offline" if not r["online"] else ("weak" if r["rssi_dbm"] < -70 else "slow" if r["dl_mbps"] < 10 else "good")
        by[r["place"]][state] += 1
    km = sum(dist(a["xy"], b["xy"]) for a, b in zip(samples, samples[1:])) / 1000
    print(f"Wrote {OUT}")
    print(f"{len(rows)} readings · {km:.1f} km walked · {rows[0]['time'][11:16]} to {rows[-1]['time'][11:16]} · {len(aps)} APs")
    for place, c in sorted(by.items(), key=lambda kv: -sum(kv[1].values())):
        print(f"  {place:22} {dict(c)}")


if __name__ == "__main__":
    main()
