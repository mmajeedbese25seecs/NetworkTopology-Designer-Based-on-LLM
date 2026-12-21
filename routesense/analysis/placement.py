"""Router placement: where should new / moved routers go?

Supports automatic weighted k-means planning and recompute from caller-supplied
router positions (for live drag in the GUI).
"""
from __future__ import annotations

import math
from analysis.geo import origin, to_xy, to_latlon, dist


def _params(overrides: dict | None = None) -> dict:
    try:
        from backend.config import placement_params
        p = placement_params(overrides)
    except Exception:
        p = {
            "p0_dbm": -40.0,
            "path_loss_n": 3.0,
            "good_rssi_dbm": -70.0,
            "max_k": 5,
            "target_coverage": 0.9,
        }
        if overrides:
            p.update({k: v for k, v in overrides.items() if v is not None})
    return p


# Back-compat exports
P0_DBM = -40.0
PATH_LOSS_N = 3.0
GOOD_RSSI_DBM = -70.0


def predicted_rssi(d, params: dict | None = None):
    p = params or _params()
    return p["p0_dbm"] - 10 * p["path_loss_n"] * math.log10(max(d, 1.0))


def coverage_radius(params: dict | None = None):
    p = params or _params()
    return 10 ** ((p["p0_dbm"] - p["good_rssi_dbm"]) / (10 * p["path_loss_n"]))


def weight(z):
    if z["zone"] == "red":
        return {"high": 3.0, "medium": 2.5}.get(z.get("traffic"), 2.0)
    if z["zone"] == "yellow":
        return 1.5
    return 1.0


def _kmeans(items, k, iters=60):
    centers = [max(items, key=lambda t: t[2])[:2]]
    while len(centers) < k:
        far = max(items, key=lambda t: min(dist(t[:2], c) for c in centers))
        centers.append(far[:2])
    for _ in range(iters):
        groups = [[] for _ in centers]
        for it in items:
            groups[min(range(len(centers)), key=lambda i: dist(it[:2], centers[i]))].append(it)
        new = []
        for g, c in zip(groups, centers):
            if not g:
                new.append(c)
                continue
            sw = sum(t[2] for t in g)
            new.append((sum(t[0] * t[2] for t in g) / sw, sum(t[1] * t[2] for t in g) / sw))
        if all(dist(a, b) < 0.01 for a, b in zip(new, centers)):
            break
        centers = new
    return centers


def _evaluate(surveyed, centers_xy, xy, radius, params):
    need = [z for z in surveyed if z["zone"] in ("red", "yellow", "green-congested")]
    good_before = sum(1 for z in surveyed if z["zone"].startswith("green"))
    coverage_before = round(good_before / len(surveyed), 3) if surveyed else 0.0

    routers = []
    for i, c in enumerate(centers_xy, 1):
        serves = []
        if centers_xy:
            for z in need:
                d = dist(xy[z["point"]], c)
                nearest = min(range(len(centers_xy)),
                              key=lambda j: dist(xy[z["point"]], centers_xy[j]))
                if d <= radius and nearest == i - 1:
                    serves.append(z["point"])
        # lat/lon filled by caller via to_latlon outside if needed
        routers.append({"id": f"R{i}", "x": c[0], "y": c[1], "serves": serves})

    fixed = sum(
        1 for z in need
        if z["zone"] in ("red", "yellow") and centers_xy
        and min(dist(xy[z["point"]], c) for c in centers_xy) <= radius
    )
    relieved = sum(
        1 for z in need
        if z["zone"] == "green-congested" and centers_xy
        and min(dist(xy[z["point"]], c) for c in centers_xy) <= radius
    )
    coverage_after = round((good_before + fixed) / len(surveyed), 3) if surveyed else 0.0
    improvement_pct = round((coverage_after - coverage_before) * 100, 1)
    return {
        "radius_m": round(radius, 1),
        "needing": len(need),
        "coverage_before": coverage_before,
        "coverage_after": coverage_after,
        "improvement_pct": improvement_pct,
        "capacity_relieved": relieved,
        "model": {
            "P0_dbm": params["p0_dbm"],
            "path_loss_n": params["path_loss_n"],
            "good_rssi_dbm": params["good_rssi_dbm"],
        },
        "routers_xy": routers,
    }


def plan(zones, max_k=None, target=None, existing_routers=None, params=None,
         progress=None):
    """Automatic placement. existing_routers: optional list of {id,lat,lon,kind}."""
    params = _params(params)
    max_k = int(max_k if max_k is not None else params["max_k"])
    target = float(target if target is not None else params["target_coverage"])

    surveyed = [z for z in zones if z.get("lat") is not None and z.get("lon") is not None]
    if not surveyed:
        return {
            "routers": [], "existing": existing_routers or [], "needing": 0,
            "coverage_before": 0, "coverage_after": 0, "improvement_pct": 0,
            "radius_m": round(coverage_radius(params), 1), "capacity_relieved": 0,
            "model": {},
        }

    if progress:
        progress(15, "Scoring problem points")

    o = origin(surveyed)
    xy = {z["point"]: to_xy(z["lat"], z["lon"], o) for z in surveyed}
    need = [z for z in surveyed if z["zone"] in ("red", "yellow", "green-congested")]
    radius = coverage_radius(params)
    base_existing = []
    for i, er in enumerate(existing_routers or [], 1):
        base_existing.append({
            "id": er.get("id") or f"E{i}",
            "lat": er["lat"],
            "lon": er["lon"],
            "kind": er.get("kind", "existing"),
            "draggable": er.get("draggable", True),
        })

    if not need:
        return {
            "routers": [],
            "existing": base_existing,
            "radius_m": round(radius, 1),
            "needing": 0,
            "coverage_before": 1.0,
            "coverage_after": 1.0,
            "improvement_pct": 0.0,
            "capacity_relieved": 0,
            "model": {
                "P0_dbm": params["p0_dbm"],
                "path_loss_n": params["path_loss_n"],
                "good_rssi_dbm": params["good_rssi_dbm"],
            },
        }

    items = [(*xy[z["point"]], weight(z)) for z in need]
    best = None
    for k in range(1, min(max_k, len(need)) + 1):
        if progress:
            progress(20 + int(60 * k / max(max_k, 1)), f"Trying {k} router(s)")
        centers = _kmeans(items, k)
        covered = sum(t[2] for t in items if min(dist(t[:2], c) for c in centers) <= radius)
        frac = covered / sum(t[2] for t in items)
        if best is None or frac > best[0]:
            best = (frac, centers)
        if frac >= target:
            best = (frac, centers)
            break
    centers = best[1]
    ev = _evaluate(surveyed, centers, xy, radius, params)
    routers = []
    for r in ev["routers_xy"]:
        lat, lon = to_latlon(r["x"], r["y"], o)
        routers.append({
            "id": r["id"],
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "serves": r["serves"],
            "kind": "suggested",
            "draggable": True,
        })
    if progress:
        progress(95, "Finalising placement")
    return {
        "routers": routers,
        "existing": base_existing,
        "radius_m": ev["radius_m"],
        "needing": ev["needing"],
        "coverage_before": ev["coverage_before"],
        "coverage_after": ev["coverage_after"],
        "improvement_pct": ev["improvement_pct"],
        "capacity_relieved": ev["capacity_relieved"],
        "model": ev["model"],
    }


def recompute(zones, routers, params=None):
    """Recompute coverage from explicit router list [{id,lat,lon,kind?}]."""
    params = _params(params)
    surveyed = [z for z in zones if z.get("lat") is not None and z.get("lon") is not None]
    if not surveyed:
        return plan(zones, params=params)

    o = origin(surveyed)
    xy = {z["point"]: to_xy(z["lat"], z["lon"], o) for z in surveyed}
    radius = coverage_radius(params)
    centers = [to_xy(r["lat"], r["lon"], o) for r in routers if r.get("lat") is not None]
    ev = _evaluate(surveyed, centers, xy, radius, params)

    out_routers = []
    for i, r in enumerate(routers):
        serves = ev["routers_xy"][i]["serves"] if i < len(ev["routers_xy"]) else []
        out_routers.append({
            "id": r.get("id") or f"R{i + 1}",
            "lat": r["lat"],
            "lon": r["lon"],
            "serves": serves,
            "kind": r.get("kind", "suggested"),
            "draggable": r.get("draggable", True),
        })

    existing = [r for r in out_routers if r["kind"] == "existing"]
    suggested = [r for r in out_routers if r["kind"] != "existing"]
    return {
        "routers": suggested,
        "existing": existing,
        "all_routers": out_routers,
        "radius_m": ev["radius_m"],
        "needing": ev["needing"],
        "coverage_before": ev["coverage_before"],
        "coverage_after": ev["coverage_after"],
        "improvement_pct": ev["improvement_pct"],
        "capacity_relieved": ev["capacity_relieved"],
        "model": ev["model"],
    }


def default_existing_from_zones(zones):
    """Heuristic: place 2 existing APs near densest green-good points for demo."""
    goods = [z for z in zones if z["zone"] == "green-good"
             and z.get("lat") is not None]
    if len(goods) >= 2:
        a, b = goods[0], goods[len(goods) // 2]
        return [
            {"id": "E1", "lat": a["lat"], "lon": a["lon"], "kind": "existing"},
            {"id": "E2", "lat": b["lat"], "lon": b["lon"], "kind": "existing"},
        ]
    if len(goods) == 1:
        return [{"id": "E1", "lat": goods[0]["lat"], "lon": goods[0]["lon"],
                 "kind": "existing"}]
    # Fallback near survey centroid
    surveyed = [z for z in zones if z.get("lat") is not None]
    if not surveyed:
        return []
    o = origin(surveyed)
    return [{"id": "E1", "lat": o[0], "lon": o[1], "kind": "existing"}]


if __name__ == "__main__":
    from analysis.zones import load_csv, classify_all
    zs = classify_all(load_csv("readings.csv"), load_csv("points.csv"))
    p = plan(zs)
    print(f"Radius {p['radius_m']} m | coverage {p['coverage_before']} -> {p.get('coverage_after')}")
    for r in p["routers"]:
        print(r["id"], r["lat"], r["lon"], "serves", r["serves"])
