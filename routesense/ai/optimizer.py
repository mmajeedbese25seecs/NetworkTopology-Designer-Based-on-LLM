"""Optimal network designer.

Produces the same TOPOLOGY contract as `ai.topology.rule_design`, but plans for every
problem sample in the survey, not only the 12 areas the model is shown. It chains the
algorithms used across RouteSense:

  1. zones.classify_point        each sample is red / yellow / green-congested / green-good
  2. placement.fit_path_loss     coverage radius r from the fitted log-distance model
  3. capacity planning           one 5 GHz AP beside every congested hot spot (load split)
  4. move-before-buy             an existing AP near a weak area is moved, not replaced
  5. weighted greedy set cover   new APs where they fix the most weighted problem samples
  6. weighted k-means (Lloyd)    each new AP slides to the centre of the samples it serves
  7. Prim-style mesh backhaul    APs with no cable nearby join the nearest reachable AP
  8. k-means switch grouping     wired APs split between access switches by position
  9. greedy graph colouring      clash-free 2.4 / 5 GHz channels (topology._assign_channels)
 10. span-based routing          flat / VLAN / OSPF (topology.routing_for_span)
"""
from __future__ import annotations

import math

from analysis.geo import origin, to_xy
from ai.topology import _assign_channels, routing_for_span

ZONE_W = {"red": 3.0, "yellow": 2.0, "green-congested": 2.0}
PRIO_W = {1: 1.5, 2: 1.0, 3: 0.7}
MAX_NEW = 20          # new coverage APs at most (keeps the plan buildable and the diagram legible)
MIN_GAIN = 5.0        # an AP must fix at least ~2 dead samples' worth of weight
MESH_M_FACTOR = 4.0   # farther than 4 r from any cabled AP -> mesh backhaul


def _d(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _centroid(pts, w):
    tw = sum(w) or 1.0
    return (sum(p[0] * k for p, k in zip(pts, w)) / tw, sum(p[1] * k for p, k in zip(pts, w)) / tw)


def _kmeans(xy, k, iters=40):
    """Plain k-means with farthest-point seeding (deterministic)."""
    if k <= 1 or len(xy) <= k:
        return [0] * len(xy) if k <= 1 else list(range(len(xy)))
    cx, cy = sum(p[0] for p in xy) / len(xy), sum(p[1] for p in xy) / len(xy)
    centers = [max(xy, key=lambda p: _d(p, (cx, cy)))]
    while len(centers) < k:
        centers.append(max(xy, key=lambda p: min(_d(p, c) for c in centers)))
    lab = [0] * len(xy)
    for _ in range(iters):
        lab = [min(range(k), key=lambda j: _d(p, centers[j])) for p in xy]
        new = []
        for j in range(k):
            m = [p for p, l in zip(xy, lab) if l == j]
            new.append((sum(p[0] for p in m) / len(m), sum(p[1] for p in m) / len(m)) if m else centers[j])
        if new == centers:
            break
        centers = new
    return lab


def optimal_design(f: dict, zones: list[dict], user_routers: list[dict] | None = None) -> dict:
    r = float(f.get("radius_m") or 15.0)
    area = f["area"]
    routing = routing_for_span(area.get("span_m") or 0)
    o = tuple(f.get("_origin") or origin([z for z in zones if z.get("lat") is not None]))

    # ---- problem samples, weighted by severity and priority
    probs = []
    for z in zones:
        if z.get("lat") is None or z.get("zone") not in ZONE_W:
            continue
        probs.append({"pid": z["point"], "zone": z["zone"], "xy": to_xy(z["lat"], z["lon"], o),
                      "w": ZONE_W[z["zone"]] * PRIO_W.get(z.get("priority", 2), 1.0)})
    areas = f.get("problem_areas", [])
    area_of = {p: a["id"] for a in areas for p in a["points"]}
    area_by_id = {a["id"]: a for a in areas}

    existing = [{"id": e["id"], "type": "ap", "status": "existing", "x": e["x"], "y": e["y"],
                 "band": e.get("band") or "5 GHz", "channel": e.get("channel"), "backhaul": "wired",
                 "serves": [], "purpose": "existing coverage", "_bssid": e.get("bssid")}
                for e in f.get("existing_aps", [])]
    planned: list[dict] = []      # new / added / moved APs: {"xy", "kind", "pts"}
    fixed: set = set()
    actions = []

    def covered_by(xy, pool, kinds=("red", "yellow")):
        return [p for p in pool if p["zone"] in kinds and _d(p["xy"], xy) <= r]

    if user_routers:
        # The user dragged APs on the map: keep their positions, re-derive roles and wiring.
        for u in user_routers:
            xy = to_xy(u["lat"], u["lon"], o)
            ex = next((e for e in existing if e["id"] == u.get("id")), None)
            if ex is not None:
                if _d(xy, (ex["x"], ex["y"])) > 2:
                    ex.update({"status": "moved", "moved_from": {"x": ex["x"], "y": ex["y"]},
                               "x": round(xy[0], 1), "y": round(xy[1], 1)})
                continue
            planned.append({"xy": xy, "kind": "new", "id": u.get("id")})
    else:
        # ---- 3. capacity: one 5 GHz AP per congested hot spot (clusters merged within r)
        cong = [p for p in probs if p["zone"] == "green-congested"]
        hot: list[list] = []
        for p in sorted(cong, key=lambda p: -p["w"]):
            g = next((g for g in hot if _d(_centroid([q["xy"] for q in g], [q["w"] for q in g]), p["xy"]) <= r), None)
            (g.append(p) if g else hot.append([p]))
        for g in hot:
            c = _centroid([q["xy"] for q in g], [q["w"] for q in g])
            planned.append({"xy": c, "kind": "added"})
            fixed |= {q["pid"] for q in g}

        # ---- 4. move-before-buy: weak (yellow) clusters near an existing AP
        weak_areas = [a for a in areas if a["zone"] == "yellow"]
        for a in sorted(weak_areas, key=lambda a: -len(a["points"])):
            if not existing:
                break
            c = (a["x"], a["y"])
            free = [e for e in existing if e["status"] == "existing"]
            if not free:
                break
            e = min(free, key=lambda e: _d((e["x"], e["y"]), c))
            de = _d((e["x"], e["y"]), c)
            if de > 3 * r:
                continue
            # slide towards the weak area, stopping 0.5 r short so its old clients keep signal
            t = max(0.0, (de - 0.5 * r) / de) if de else 0.0
            nxy = (e["x"] + (c[0] - e["x"]) * t, e["y"] + (c[1] - e["y"]) * t)
            gain = covered_by(nxy, [p for p in probs if p["pid"] not in fixed])
            if not gain:
                continue
            e.update({"status": "moved", "moved_from": {"x": e["x"], "y": e["y"]},
                      "x": round(nxy[0], 1), "y": round(nxy[1], 1)})
            fixed |= {p["pid"] for p in gain}

        # ---- 5. weighted greedy set cover for the remaining red / yellow samples
        todo = [p for p in probs if p["pid"] not in fixed and p["zone"] in ("red", "yellow")]
        cands = [p["xy"] for p in todo]
        if todo:
            xs, ys = [p["xy"][0] for p in todo], [p["xy"][1] for p in todo]
            step = r / 2
            gx = min(xs)
            while gx <= max(xs):
                gy = min(ys)
                while gy <= max(ys):
                    if any(_d((gx, gy), p["xy"]) <= r for p in todo):
                        cands.append((gx, gy))
                    gy += step
                gx += step
        left = {p["pid"]: p for p in todo}
        new_sites = []
        while left and len(new_sites) < MAX_NEW:
            best, bgain = None, 0.0
            for c in cands:
                g = sum(p["w"] for p in left.values() if _d(p["xy"], c) <= r)
                if g > bgain:
                    best, bgain = c, g
            if best is None or bgain < MIN_GAIN:
                break
            new_sites.append(best)
            for pid in [pid for pid, p in left.items() if _d(p["xy"], best) <= r]:
                del left[pid]

        # ---- 6. weighted k-means refinement (Lloyd), accepted only if coverage does not drop
        def total(sites):
            return sum(p["w"] for p in todo if any(_d(p["xy"], s) <= r for s in sites))
        score = total(new_sites)
        for _ in range(6):
            moved_any = False
            for i, s in enumerate(new_sites):
                mine = [p for p in todo if _d(p["xy"], s) <= 1.3 * r
                        and min(range(len(new_sites)), key=lambda j: _d(p["xy"], new_sites[j])) == i]
                if not mine:
                    continue
                c = _centroid([p["xy"] for p in mine], [p["w"] for p in mine])
                trial = new_sites[:i] + [c] + new_sites[i + 1:]
                ts = total(trial)
                if ts >= score and _d(c, s) > 0.5:
                    new_sites, score, moved_any = trial, ts, True
            if not moved_any:
                break
        planned += [{"xy": s, "kind": "new"} for s in new_sites]

    # ---- build AP nodes for planned sites
    aps = list(existing)
    counters = {"new": 0, "added": 0}
    for s in planned:
        kind = s["kind"]
        counters[kind] += 1
        nid = s.get("id") or (f"NEW{counters['new']}" if kind == "new" else f"CAP{counters['added']}")
        aps.append({"id": nid, "type": "ap", "status": kind, "x": round(s["xy"][0], 1), "y": round(s["xy"][1], 1),
                    "band": "5 GHz", "channel": None, "backhaul": "wired", "serves": [], "purpose": ""})

    # ---- roles: what each changed AP fixes
    claimed: set = set()
    for a in sorted(aps, key=lambda a: {"added": 0, "moved": 1, "new": 2}.get(a["status"], 3)):
        if a["status"] == "existing":
            continue
        xy = (a["x"], a["y"])
        kinds = ("green-congested",) if a["status"] == "added" else ("red", "yellow")
        pts = [p for p in probs if p["zone"] in kinds and _d(p["xy"], xy) <= (1.6 * r if a["status"] == "added" else r)]
        if a["status"] == "new" and user_routers:
            pts += [p for p in probs if p["zone"] == "green-congested" and _d(p["xy"], xy) <= r]
        claimed |= {p["pid"] for p in pts}
        ids = sorted({area_of[p["pid"]] for p in pts if p["pid"] in area_of}, key=lambda s: int(s[1:]))
        a["serves"] = ids
        a["_fix"] = len(pts)
        a["_extra"] = sum(1 for p in pts if p["pid"] not in area_of)
        n_red = sum(1 for p in pts if p["zone"] == "red")
        n_yel = sum(1 for p in pts if p["zone"] == "yellow")
        where = f" ({', '.join(ids)})" if ids else ""
        if a["status"] == "added":
            a["purpose"] = "capacity: split the load of an overloaded AP"
            act = (f"Add {a['id']} beside the overloaded AP on its own 5 GHz channel{where}; enable band "
                   f"steering and 802.11k/v/r so the {len(pts)} congested samples spread across both.")
            prio = 1
        elif a["status"] == "moved":
            mf = a["moved_from"]
            a["purpose"] = "move closer to the weak-signal area"
            act = (f"Move {a['id']} {_d((mf['x'], mf['y']), xy):.0f} m towards the weak area{where}: "
                   f"lifts {n_yel + n_red} weak samples above -70 dBm without buying hardware.")
            prio = 2
        else:
            if n_red >= n_yel:
                a["purpose"], a["band"] = "coverage: light up a dead zone", "5 GHz"
            else:
                a["purpose"], a["band"] = "coverage: lift a weak-signal area", "2.4 GHz"
            act = f"Install {a['id']}{where}: fixes {n_red} dead and {n_yel} weak samples within {r:.0f} m."
            prio = 1 if n_red >= 4 else 2
        actions.append({"target": a["id"], "priority": prio, "action": act})

    # ---- 7. backhaul: cable where an existing AP is near, otherwise a Prim-style mesh tree
    cabled = [a for a in aps if a["status"] in ("existing", "moved")]
    reach = MESH_M_FACTOR * r
    pending = [a for a in aps if a["status"] in ("new", "added")]
    if cabled:
        for a in pending:
            if min(_d((a["x"], a["y"]), (c["x"], c["y"])) for c in cabled) > reach:
                a["backhaul"] = "mesh"
        tree = [a for a in aps if a["backhaul"] == "wired"]
        mesh = [a for a in aps if a["backhaul"] == "mesh"]
        while mesh:
            a, parent = min(((m, min(tree, key=lambda t: _d((m["x"], m["y"]), (t["x"], t["y"])))) for m in mesh),
                            key=lambda mp: _d((mp[0]["x"], mp[0]["y"]), (mp[1]["x"], mp[1]["y"])))
            a["mesh_parent"] = parent["id"]
            actions[[x["target"] for x in actions].index(a["id"])]["action"] += \
                f" No cabling nearby: 802.11s mesh link to {parent['id']}."
            tree.append(a)
            mesh.remove(a)

    _assign_channels(aps, r)

    # ---- 8. switches by k-means over wired APs
    nodes = [{"id": "INET", "type": "internet", "label": "Internet"},
             {"id": "GW", "type": "gateway", "label": "Campus gateway router"},
             {"id": "CORE", "type": "core_switch", "label": "Core switch"}]
    links = [{"from": "INET", "to": "GW", "medium": "fiber"}, {"from": "GW", "to": "CORE", "medium": "fiber"}]
    wired = [a for a in aps if a["backhaul"] == "wired"]
    k = max(1, min(4, round((area.get("span_m") or 0) / 150) or 1, len(wired)))
    lab = _kmeans([(a["x"], a["y"]) for a in wired], k)
    groups = [[a for a, l in zip(wired, lab) if l == j] for j in range(k)]
    groups = sorted([g for g in groups if g], key=lambda g: sum(a["x"] for a in g) / len(g))
    for i, g in enumerate(groups, 1):
        sid = f"SW{i}"
        nodes.append({"id": sid, "type": "access_switch", "label": f"Access switch {i}",
                      "x": round(sum(a["x"] for a in g) / len(g), 1), "y": round(sum(a["y"] for a in g) / len(g), 1)})
        links.append({"from": "CORE", "to": sid, "medium": "fiber" if routing["scheme"] != "flat_static" else "ethernet"})
        links += [{"from": sid, "to": a["id"], "medium": "ethernet"} for a in g]
    links += [{"from": a["mesh_parent"], "to": a["id"], "medium": "mesh"} for a in aps if a["backhaul"] == "mesh"]

    # ---- metrics and notes
    total_p = len(probs)
    fixed_all = claimed
    n_good = sum(1 for z in zones if z.get("lat") is not None and z.get("zone") == "green-good")
    n_all = sum(1 for z in zones if z.get("lat") is not None) or 1
    metrics = {
        "problem_samples": total_p,
        "fixed_samples": len(fixed_all),
        "fixed_pct": round(100 * len(fixed_all) / max(1, total_p), 1),
        "good_before_pct": round(100 * n_good / n_all, 1),
        "good_after_pct": round(100 * (n_good + len(fixed_all)) / n_all, 1),
        "new_aps": sum(1 for a in aps if a["status"] == "new"),
        "capacity_aps": sum(1 for a in aps if a["status"] == "added"),
        "moved_aps": sum(1 for a in aps if a["status"] == "moved"),
        "mesh_aps": sum(1 for a in aps if a["backhaul"] == "mesh"),
        "radius_m": round(r, 1),
    }
    notes = [
        f"Optimised plan: {metrics['new_aps']} new, {metrics['capacity_aps']} capacity and {metrics['moved_aps']} moved APs "
        f"fix {metrics['fixed_samples']} of {total_p} problem samples ({metrics['fixed_pct']}%); good samples "
        f"{metrics['good_before_pct']}% -> {metrics['good_after_pct']}%.",
        f"Coverage radius {r:.0f} m comes from the path-loss model fitted to this survey (RSSI >= -70 dBm).",
        "Sites chosen by weighted greedy set cover, then refined with weighted k-means; channels by graph colouring.",
    ]
    if metrics["capacity_aps"]:
        notes.append("Enable WMM (802.11e) so voice and video keep priority in congested areas.")
    if metrics["mesh_aps"]:
        notes.append(f"{metrics['mesh_aps']} AP(s) use 802.11s mesh backhaul where no cable runs nearby (outdoor roads, grounds).")
    if routing["scheme"] == "ospf":
        notes.append("Run OSPF area 0 between building routers; summarise each building's VLANs at its router.")
    left_pts = total_p - len(fixed_all)
    if left_pts:
        notes.append(f"{left_pts} isolated problem samples (single points on long roads) are left: one AP each would not pay off.")

    served = {s for a in aps for s in a["serves"]}
    for aid, a in area_by_id.items():
        if aid not in served:
            actions.append({"target": aid, "priority": 3,
                            "action": f"{aid} ({len(a['points'])} isolated sample(s)) is not worth a dedicated AP: "
                                      f"re-survey it or extend a nearby AP's cabling."})
    actions.sort(key=lambda x: x["priority"])
    for a in aps:
        for kk in [kk for kk in a if kk.startswith("_")]:
            a.pop(kk)
        a.setdefault("mesh_parent", None)
    vlans = [] if routing["scheme"] == "flat_static" else [
        {"id": 10, "name": "users", "aps": [a["id"] for a in aps]},
        {"id": 20, "name": "staff", "aps": [a["id"] for a in aps]},
        {"id": 99, "name": "management", "aps": [a["id"] for a in aps]},
    ]
    nodes += aps
    return {"routing": routing, "nodes": nodes, "links": links, "vlans": vlans,
            "actions": actions, "notes": notes, "metrics": metrics}
