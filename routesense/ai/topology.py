"""Network topology design.

Two halves share one contract:

  build_features(zones, placement)  ->  FEATURES  (model input, local metres)
  design(FEATURES)                  ->  TOPOLOGY  (model output)

`rule_design` is the expert designer used today. The LLM we fine tune learns
the same FEATURES -> TOPOLOGY mapping (see training/), so the trained model is
a drop-in replacement. Whatever produces a topology, `verify_topology` checks
it with deterministic code before it is shown.

TOPOLOGY shape
{
  "routing": {"scheme": "flat_static|vlan|ospf", "reason": str},
  "nodes": [{"id", "type": internet|gateway|core_switch|access_switch|ap,
             "status": existing|new|added|moved (APs only),
             "x", "y", "band", "channel", "backhaul": wired|mesh,
             "serves": [problem area ids], "purpose": str, "moved_from": id}],
  "links": [{"from", "to", "medium": fiber|ethernet|mesh}],
  "vlans": [{"id": int, "name": str, "aps": [ids]}],
  "actions": [{"target": id, "priority": 1..3, "action": str}],
  "notes": [str]
}
"""
from __future__ import annotations

import math
from collections import Counter

from analysis.geo import dist, origin, to_latlon, to_xy

CH_24 = ["1", "6", "11"]
CH_5 = ["36", "44", "52", "60", "100", "108", "149", "157"]
SCHEMES = ("flat_static", "vlan", "ospf")


# ------------------------------------------------------------------ features
def _r(v, n=1):
    return None if v is None else round(float(v), n)


def _spacing(xy_list):
    """Median distance from each sample to its nearest neighbour."""
    if len(xy_list) < 2:
        return 0.0
    nn = sorted(min(dist(a, b) for j, b in enumerate(xy_list) if j != i) for i, a in enumerate(xy_list))
    return nn[len(nn) // 2]


MAX_AREA_M = 150.0      # an area wider than this is split: one AP cannot fix a whole road network
MAX_DESIGN_AREAS = 12   # areas handed to the designer; the rest are reported as deferred


def _split_compact(group, xy, max_m=MAX_AREA_M):
    """Cut a chain of points into pieces no wider than max_m, along its longest direction."""
    xs = [xy[g["point"]][0] for g in group]
    ys = [xy[g["point"]][1] for g in group]
    if len(group) < 2 or math.hypot(max(xs) - min(xs), max(ys) - min(ys)) <= max_m:
        return [group]
    axis = 0 if max(xs) - min(xs) >= max(ys) - min(ys) else 1
    ordered = sorted(group, key=lambda g: xy[g["point"]][axis])
    mid = len(ordered) // 2
    return _split_compact(ordered[:mid], xy, max_m) + _split_compact(ordered[mid:], xy, max_m)


def problem_areas(zones, link_m=None):
    """Group problem points of the same zone that lie close together.

    Points join an area when they are within link_m of each other. By default
    link_m grows with the sample spacing, so a sparse walk over a big campus is
    grouped as sensibly as a dense walk through one building.
    """
    surveyed = [z for z in zones if z.get("lat") is not None and z["zone"] != "green-good"]
    if not surveyed:
        return []
    allpts = [z for z in zones if z.get("lat") is not None]
    o = origin(allpts)
    xy = {z["point"]: to_xy(z["lat"], z["lon"], o) for z in surveyed}
    if link_m is None:
        link_m = max(25.0, 2.5 * _spacing([to_xy(z["lat"], z["lon"], o) for z in allpts]))
    seen, areas = set(), []
    for z in surveyed:
        if z["point"] in seen:
            continue
        chain, stack = [], [z]
        seen.add(z["point"])
        while stack:
            cur = stack.pop()
            chain.append(cur)
            for other in surveyed:
                if other["point"] in seen or other["zone"] != z["zone"]:
                    continue
                if dist(xy[cur["point"]], xy[other["point"]]) <= link_m:
                    seen.add(other["point"])
                    stack.append(other)
        for group in _split_compact(chain, xy):
            areas.append(_area_of(z["zone"], group, xy))
    return _rank_areas(areas)


def _area_of(zone, group, xy):
    """Summary of one compact problem area."""
    cx = sum(xy[g["point"]][0] for g in group) / len(group)
    cy = sum(xy[g["point"]][1] for g in group) / len(group)
    causes = Counter(g.get("cause_layer") or "none" for g in group)
    reasons = Counter(g.get("cause") for g in group)
    users = [g.get("estimated_users") for g in group if g.get("estimated_users") is not None]
    dl = [g.get("dl_mbps") for g in group if g.get("dl_mbps") is not None]
    return {
        "zone": zone,
        "points": sorted(g["point"] for g in group),
        "x": round(cx, 1), "y": round(cy, 1),
        "cause_layer": causes.most_common(1)[0][0],
        "cause": reasons.most_common(1)[0][0],
        "traffic": Counter(g.get("traffic") or "low" for g in group).most_common(1)[0][0],
        "priority": min(g.get("priority", 3) for g in group),
        "avg_users": _r(sum(users) / len(users)) if users else None,
        "avg_dl_mbps": _r(sum(dl) / len(dl)) if dl else None,
        "bssid": Counter(g.get("bssid") for g in group if g.get("bssid")).most_common(1)[0][0]
        if any(g.get("bssid") for g in group) else None,
    }


def _rank_areas(areas):
    """Most important first, and every kind of problem gets a say: up to 4 congested areas
    (where people already are), up to 3 weak-signal areas, then the largest dead zones fill the
    remaining design slots. The rest are marked deferred. Ids follow this order, so the topology
    and the report always refer to the same A-numbers."""
    order = {"red": 0, "yellow": 1, "green-congested": 2}
    key = lambda a: (a["priority"], -len(a["points"]))
    by_zone = {z: sorted([a for a in areas if a["zone"] == z], key=key) for z in order}
    chosen = by_zone["green-congested"][:4] + by_zone["yellow"][:3]
    chosen += by_zone["red"][:max(0, MAX_DESIGN_AREAS - len(chosen))]
    for a in sorted(areas, key=key):             # spare slots, if any kind ran short
        if len(chosen) >= MAX_DESIGN_AREAS:
            break
        if a not in chosen:
            chosen.append(a)
    chosen.sort(key=lambda a: (a["priority"], order.get(a["zone"], 3), -len(a["points"])))
    rest = sorted([a for a in areas if a not in chosen], key=lambda a: (order.get(a["zone"], 3),) + key(a))
    for i, a in enumerate(chosen + rest, 1):
        a["id"] = f"A{i}"
        a["deferred"] = i > len(chosen)
    return chosen + rest


def build_features(zones, placement) -> dict:
    surveyed = [z for z in zones if z.get("lat") is not None and z.get("lon") is not None]
    if not surveyed:
        return {"area": {"points": 0, "span_m": 0, "width_m": 0, "height_m": 0},
                "zone_counts": {}, "existing_aps": [], "problem_areas": [],
                "candidate_sites": [], "radius_m": placement.get("radius_m"), "metrics": {}}
    o = origin(surveyed)
    pts = [to_xy(z["lat"], z["lon"], o) for z in surveyed]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    span = max(dist(a, b) for a in pts for b in pts) if len(pts) > 1 else 0.0

    existing = []
    for e in placement.get("existing") or []:
        x, y = to_xy(e["lat"], e["lon"], o)
        existing.append({
            "id": e["id"], "x": round(x, 1), "y": round(y, 1),
            "band": e.get("band"), "channel": str(e.get("channel") or "") or None,
            "users": e.get("users"), "congested_points": e.get("congested", 0),
            "bssid": e.get("bssid"),
        })
    sites = []
    for r in placement.get("routers") or []:
        x, y = to_xy(r["lat"], r["lon"], o)
        sites.append({"id": r["id"], "x": round(x, 1), "y": round(y, 1), "serves": r.get("serves", [])})

    all_areas = problem_areas(zones)
    online = [z for z in surveyed if z["zone"] != "red"]
    avg = lambda k: _r(sum(z[k] for z in online if z.get(k) is not None) /
                       max(1, sum(1 for z in online if z.get(k) is not None)))
    return {
        "area": {
            "points": len(surveyed), "span_m": round(span, 1),
            "width_m": round(max(xs) - min(xs), 1), "height_m": round(max(ys) - min(ys), 1),
            "min_x": round(min(xs), 1), "max_x": round(max(xs), 1),
            "min_y": round(min(ys), 1), "max_y": round(max(ys), 1),
        },
        "zone_counts": dict(Counter(z["zone"] for z in surveyed)),
        "existing_aps": existing,
        "problem_areas": [a for a in all_areas if not a["deferred"]],
        "deferred_areas": {"count": sum(1 for a in all_areas if a["deferred"]),
                           "points": sum(len(a["points"]) for a in all_areas if a["deferred"]),
                           "ids": [a["id"] for a in all_areas if a["deferred"]]},
        "candidate_sites": sites,
        "radius_m": placement.get("radius_m"),
        "metrics": {
            "avg_dl_mbps": avg("dl_mbps"), "avg_latency_ms": avg("ext_latency_ms"),
            "avg_rssi_dbm": avg("rssi_dbm"),
            "max_users": max((z.get("estimated_users") or 0) for z in surveyed),
            "coverage_before": placement.get("coverage_before"),
            "coverage_after": placement.get("coverage_after"),
        },
        "_origin": list(o),
    }


# ------------------------------------------------------------------ rules
def routing_for_span(span: float) -> dict:
    if span < 100:
        return {"scheme": "flat_static",
                "reason": f"Survey span {span:.0f} m is under 100 m: one flat network with static routes is enough."}
    if span < 500:
        return {"scheme": "vlan",
                "reason": f"Survey span {span:.0f} m is 100 to 500 m: VLANs per zone with inter-VLAN routing on the core switch."}
    return {"scheme": "ospf",
            "reason": f"Survey span {span:.0f} m is over 500 m: OSPF between building routers, VLANs inside each building."}


def _assign_channels(aps, radius):
    """Greedy colouring so neighbouring APs on the same band never share a channel."""
    reach = 2.2 * max(radius or 10, 10)
    for ap in sorted(aps, key=lambda a: a.get("status") != "existing"):
        band = ap.get("band") or "5 GHz"
        pool = CH_24 if band.startswith("2") else CH_5
        near = [o for o in aps if o is not ap and o.get("channel") and o.get("band") == band
                and math.hypot(o["x"] - ap["x"], o["y"] - ap["y"]) <= reach]
        used = {str(o["channel"]) for o in near}
        cur = str(ap.get("channel") or "")
        if cur in pool and cur not in used:
            continue
        free = [c for c in pool if c not in used]
        if not free and band.startswith("2"):
            ap["band"], pool = "5 GHz", CH_5
            used = {str(o["channel"]) for o in aps if o is not ap and o.get("band") == "5 GHz"
                    and math.hypot(o["x"] - ap["x"], o["y"] - ap["y"]) <= reach}
            free = [c for c in pool if c not in used]
        ap["channel"] = (free or pool)[0]


def repair_structure(topology: dict) -> list[str]:
    """Fix bookkeeping slips a small quantised model makes, without changing its design:
    duplicate nodes, links to missing nodes, duplicate links, and APs left unlinked.
    Returns a short list of what was fixed (empty when the model was already clean)."""
    fixes = []
    seen, nodes = set(), []
    for n in topology.get("nodes", []):
        if "id" not in n or n["id"] in seen:
            fixes.append(f"removed duplicate node {n.get('id')}")
            continue
        seen.add(n["id"])
        nodes.append(n)
    topology["nodes"] = nodes
    byid = {n["id"]: n for n in nodes}
    links, pairs = [], set()
    for l in topology.get("links", []):
        a, b = l.get("from"), l.get("to")
        if a not in byid or b not in byid or a == b:
            fixes.append(f"dropped link {a} to {b}")
            continue
        if frozenset((a, b)) in pairs:
            continue
        pairs.add(frozenset((a, b)))
        links.append(l)
    topology["links"] = links

    def reachable():
        adj = {}
        for l in links:
            adj.setdefault(l["from"], set()).add(l["to"])
            adj.setdefault(l["to"], set()).add(l["from"])
        got, stack = {"INET"}, ["INET"]
        while stack:
            for nb in adj.get(stack.pop(), ()):
                if nb not in got:
                    got.add(nb)
                    stack.append(nb)
        return got

    if "INET" not in byid:
        return fixes
    switches = [n for n in nodes if n.get("type") == "access_switch"] or \
               [n for n in nodes if n.get("type") == "core_switch"]
    for ap in [n for n in nodes if n.get("type") == "ap"]:
        live = reachable()
        if ap["id"] in live:
            continue
        if ap.get("backhaul") == "mesh" and ap.get("x") is not None:
            parents = [n for n in nodes if n.get("type") == "ap" and n["id"] in live and n.get("x") is not None]
            if parents:
                p = min(parents, key=lambda n: math.hypot(n["x"] - ap["x"], n["y"] - ap["y"]))
                links.append({"from": p["id"], "to": ap["id"], "medium": "mesh"})
                fixes.append(f"linked {ap['id']} to {p['id']} by mesh")
                continue
        sw = [n for n in switches if n["id"] in live]
        if sw:
            links.append({"from": sw[0]["id"], "to": ap["id"], "medium": "ethernet"})
            fixes.append(f"linked {ap['id']} to {sw[0]['id']}")
    return fixes


def complete_design(topology: dict, f: dict) -> list[str]:
    """Fill the gaps a small model leaves, using the rule designer for just those parts:
    a problem area nobody handles gets the rule designer's AP for it, a wrong routing scheme
    (a fixed size rule) is corrected, and references to areas that do not exist are removed.
    Everything else in the model's design is kept. Returns what was filled in."""
    fixes = []
    area_ids = {a["id"] for a in f.get("problem_areas", [])}
    nodes = topology.setdefault("nodes", [])
    links = topology.setdefault("links", [])
    actions = topology.setdefault("actions", [])
    byid = {n["id"]: n for n in nodes if "id" in n}
    for n in nodes:
        if n.get("type") == "ap" and n.get("serves"):
            keep = [s for s in n["serves"] if s in area_ids]
            if len(keep) != len(n["serves"]):
                fixes.append(f"removed unknown areas from {n['id']}")
                n["serves"] = keep

    want = routing_for_span((f.get("area") or {}).get("span_m") or 0)
    rd = None
    if (topology.get("routing") or {}).get("scheme") != want["scheme"]:
        rd = rule_design(f)
        topology["routing"] = want
        topology["vlans"] = rd.get("vlans", [])
        fixes.append(f"routing set to {want['scheme']}")

    handled = {s for n in nodes if n.get("type") == "ap" for s in n.get("serves") or []} | \
              {a.get("target") for a in actions}
    missing = sorted(area_ids - handled)
    if not missing:
        return fixes
    rd = rd or rule_design(f)
    rd_links = rd.get("links", [])
    switches = [n["id"] for n in nodes if n.get("type") == "access_switch"] or \
               [n["id"] for n in nodes if n.get("type") == "core_switch"]
    for area in missing:
        helpers = [n for n in rd["nodes"] if n.get("type") == "ap" and area in (n.get("serves") or [])]
        if not helpers:
            continue
        h = helpers[0]
        if h["id"] in byid:   # the model has this AP: adopt the rule's role for it
            mine = byid[h["id"]]
            for k in ("status", "x", "y", "moved_from", "purpose"):
                if h.get(k) is not None and (k != "status" or mine.get("status") == "existing"):
                    mine[k] = h[k]
            mine["serves"] = sorted(set(mine.get("serves") or []) | {area})
        else:
            new = {k: v for k, v in h.items() if k not in ("lat", "lon")}
            new["serves"] = [area]
            nodes.append(new)
            byid[new["id"]] = new
            parent = next((l["from"] for l in rd_links if l.get("to") == new["id"]), None)
            if parent not in byid:
                parent = switches[0] if switches else None
            if parent:
                medium = "mesh" if new.get("backhaul") == "mesh" else "ethernet"
                links.append({"from": parent, "to": new["id"], "medium": medium})
        for a in rd.get("actions", []):
            if a.get("target") == h["id"] and a not in actions:
                actions.append(a)
        fixes.append(f"area {area} handled by {h['id']} (rule designer)")
    return fixes


def repair_channels(topology: dict, f: dict) -> int:
    """Give the model's APs clash-free channels. The model decides placement and wiring;
    channel colouring is a small graph puzzle that code solves exactly. Returns APs changed."""
    aps = [n for n in topology.get("nodes", []) if n.get("type") == "ap" and n.get("x") is not None]
    before = {a["id"]: (a.get("band"), str(a.get("channel"))) for a in aps}
    for a in aps:
        a["band"] = a.get("band") or "5 GHz"
    _assign_channels(aps, f.get("radius_m"))
    return sum(before[a["id"]] != (a.get("band"), str(a.get("channel"))) for a in aps)


def rule_design(f: dict) -> dict:
    area = f["area"]
    routing = routing_for_span(area.get("span_m") or 0)
    radius = f.get("radius_m") or 10
    areas = {a["id"]: a for a in f.get("problem_areas", [])}
    nodes = [
        {"id": "INET", "type": "internet", "label": "Internet"},
        {"id": "GW", "type": "gateway", "label": "Campus gateway router"},
        {"id": "CORE", "type": "core_switch", "label": "Core switch"},
    ]
    links = [{"from": "INET", "to": "GW", "medium": "fiber"},
             {"from": "GW", "to": "CORE", "medium": "fiber"}]
    aps = []
    for e in f.get("existing_aps", []):
        aps.append({"id": e["id"], "type": "ap", "status": "existing", "x": e["x"], "y": e["y"],
                    "band": e.get("band") or "5 GHz", "channel": e.get("channel"),
                    "backhaul": "wired", "serves": [], "purpose": "existing coverage"})
    actions = []
    moved = set()
    n_new = 0  # count of new or added APs
    for site in f.get("candidate_sites", []):
        served_pts = set(site.get("serves") or [])
        served_areas = [a for a in areas.values() if served_pts & set(a["points"])]
        if not served_areas:
            continue
        # The most severe problem decides the AP's role: dead > weak > congested
        present = {a["zone"] for a in served_areas}
        main = next(z for z in ("red", "yellow", "green-congested") if z in present)
        nearest = min(aps, key=lambda a: math.hypot(a["x"] - site["x"], a["y"] - site["y"]), default=None)
        near_d = math.hypot(nearest["x"] - site["x"], nearest["y"] - site["y"]) if nearest else 1e9
        ids = [a["id"] for a in served_areas]
        prio = min(a["priority"] for a in served_areas)
        if main == "yellow" and nearest and nearest["status"] == "existing" \
                and nearest["id"] not in moved and near_d <= 3 * radius:
            moved.add(nearest["id"])
            nearest.update({"status": "moved", "site": site["id"],
                            "moved_from": {"x": nearest["x"], "y": nearest["y"]},
                            "x": site["x"], "y": site["y"], "serves": ids,
                            "purpose": "move closer to the weak-signal area"})
            actions.append({"target": nearest["id"], "priority": 2,
                            "action": f"Move {nearest['id']} {near_d:.0f} m towards ({site['x']}, {site['y']}) so {', '.join(ids)} get a strong signal."})
            continue
        n_new += 1
        nid = site["id"]
        if main == "green-congested":
            status, purpose = "added", "capacity: split the load of an overloaded AP"
            band = "5 GHz"
            act = (f"Add {nid} beside the overloaded AP on a non-overlapping 5 GHz channel, "
                   f"enable band steering and 802.11k/v/r so clients in {', '.join(ids)} spread across both.")
        elif main == "red":
            status, purpose = "new", "coverage: light up the dead zone"
            band = "5 GHz"
            dead = [a for a in served_areas if a["zone"] == "red"]
            reason = dead[0]["cause_layer"]
            act = (f"Install {nid} to cover dead zone {', '.join(a['id'] for a in dead)}"
                   + (f" (also helps {', '.join(a['id'] for a in served_areas if a['zone'] != 'red')})"
                      if len(dead) < len(served_areas) else "")
                   + (" and fix the campus uplink there first" if reason in ("campus", "external") else "")
                   + ".")
        else:
            status, purpose, band = "new", "coverage: lift a weak-signal area", "2.4 GHz"
            act = f"Install {nid} to raise signal in {', '.join(ids)}."
        far = near_d > 4 * radius if nearest else False
        backhaul = "mesh" if (main == "red" and far) else "wired"
        if backhaul == "mesh":
            act += f" No cabling nearby: use an 802.11s mesh link to {nearest['id']}."
        aps.append({"id": nid, "type": "ap", "status": status, "x": site["x"], "y": site["y"],
                    "band": band, "channel": None, "backhaul": backhaul,
                    "mesh_parent": nearest["id"] if backhaul == "mesh" else None,
                    "serves": ids, "purpose": purpose})
        actions.append({"target": nid, "priority": prio, "action": act})

    _assign_channels(aps, radius)

    # access switches: split wired APs into up to 3 groups by position
    # (one switch per ~150 m of span, the reach of a copper run plus margin)
    wired = [a for a in aps if a["backhaul"] == "wired"]
    n_sw = max(1, min(3, round((area.get("span_m") or 0) / 150) or 1, len(wired)))
    groups = [[] for _ in range(n_sw)]
    if wired:
        ordered = sorted(wired, key=lambda a: math.atan2(a["y"] - sum(w["y"] for w in wired) / len(wired),
                                                         a["x"] - sum(w["x"] for w in wired) / len(wired)))
        for k, a in enumerate(ordered):
            groups[min(n_sw - 1, k * n_sw // len(ordered))].append(a)
    for i, members in enumerate([g for g in groups if g], 1):
        sid = f"SW{i}"
        cx = sum(m["x"] for m in members) / len(members)
        cy = sum(m["y"] for m in members) / len(members)
        nodes.append({"id": sid, "type": "access_switch", "label": f"Access switch {i}",
                      "x": round(cx, 1), "y": round(cy, 1)})
        links.append({"from": "CORE", "to": sid, "medium": "fiber" if routing["scheme"] != "flat_static" else "ethernet"})
        for m in members:
            links.append({"from": sid, "to": m["id"], "medium": "ethernet"})
    for a in aps:
        if a["backhaul"] == "mesh":
            links.append({"from": a["mesh_parent"], "to": a["id"], "medium": "mesh"})
    nodes.extend(aps)

    vlans = []
    if routing["scheme"] != "flat_static":
        vlans = [
            {"id": 10, "name": "users", "aps": [a["id"] for a in aps]},
            {"id": 20, "name": "staff", "aps": [a["id"] for a in aps]},
            {"id": 99, "name": "management", "aps": [a["id"] for a in aps]},
        ]
    notes = []
    if any(a["zone"] == "green-congested" for a in areas.values()):
        notes.append("Enable WMM (802.11e) so voice and video keep priority in congested areas.")
    if any(a["cause_layer"] in ("campus", "external") for a in areas.values()):
        notes.append("Some dead zones have Wi-Fi but no internet: check the switch uplink and DHCP there before adding radios.")
    if routing["scheme"] == "ospf":
        notes.append("Run OSPF area 0 between building routers; summarise each building's VLANs at its router.")
    for a in areas.values():
        if not any(a["id"] in ap.get("serves", []) for ap in aps):
            actions.append({"target": a["id"], "priority": 3,
                            "action": f"{a['id']} is outside every proposed AP's reach: re-survey it or extend cabling."})
    actions.sort(key=lambda x: x["priority"])
    return {"routing": routing, "nodes": nodes, "links": links, "vlans": vlans,
            "actions": actions, "notes": notes}


# ------------------------------------------------------------------ verify
def verify_topology(topo: dict, f: dict) -> dict:
    checks = []
    nodes = {n["id"]: n for n in topo.get("nodes", []) if "id" in n}
    ids_ok = len(nodes) == len(topo.get("nodes", []))
    checks.append(("node ids are unique", ids_ok, ""))
    bad_links = [l for l in topo.get("links", []) if l.get("from") not in nodes or l.get("to") not in nodes]
    checks.append(("every link joins two real nodes", not bad_links, str(bad_links[:3]) if bad_links else ""))
    # connectivity from the internet
    adj: dict[str, set] = {}
    for l in topo.get("links", []):
        adj.setdefault(l.get("from"), set()).add(l.get("to"))
        adj.setdefault(l.get("to"), set()).add(l.get("from"))
    seen, stack = {"INET"}, ["INET"]
    while stack:
        for nb in adj.get(stack.pop(), ()):
            if nb not in seen:
                seen.add(nb)
                stack.append(nb)
    aps = [n for n in nodes.values() if n.get("type") == "ap"]
    orphan = [a["id"] for a in aps if a["id"] not in seen]
    checks.append(("every AP reaches the internet", "INET" in nodes and not orphan, str(orphan) if orphan else ""))
    ar = f.get("area", {})
    if ar.get("points"):
        pad = 30
        outside = [a["id"] for a in aps if a.get("x") is None or not (
            ar["min_x"] - pad <= a["x"] <= ar["max_x"] + pad and ar["min_y"] - pad <= a["y"] <= ar["max_y"] + pad)]
        checks.append(("APs lie inside the surveyed area", not outside, str(outside) if outside else ""))
    reach = 2.2 * max(f.get("radius_m") or 10, 10)
    clashes = []
    for i, a in enumerate(aps):
        for b in aps[i + 1:]:
            if a.get("band") == b.get("band") and str(a.get("channel")) == str(b.get("channel")) \
                    and a.get("x") is not None and b.get("x") is not None \
                    and math.hypot(a["x"] - b["x"], a["y"] - b["y"]) <= reach:
                clashes.append(f"{a['id']}/{b['id']}")
    checks.append(("neighbouring APs use different channels", not clashes, ", ".join(clashes)))
    bad_ch = [a["id"] for a in aps if str(a.get("channel")) not in (CH_24 + CH_5 + ["", "None"])
              and not str(a.get("channel")).isdigit()]
    checks.append(("channels are valid Wi-Fi channels", not bad_ch, str(bad_ch) if bad_ch else ""))
    want = routing_for_span(ar.get("span_m") or 0)["scheme"]
    got = (topo.get("routing") or {}).get("scheme")
    checks.append(("routing scheme fits the area size", got == want, f"expected {want}, got {got}"))
    area_ids = {a["id"] for a in f.get("problem_areas", [])}
    handled = {s for a in aps for s in a.get("serves", [])} | {x.get("target") for x in topo.get("actions", [])}
    missing = sorted(area_ids - handled)
    checks.append(("every problem area is handled", not missing, ", ".join(missing)))
    unknown = sorted({s for a in aps for s in a.get("serves", [])} - area_ids)
    checks.append(("only real problem areas are referenced", not unknown, ", ".join(unknown)))
    return {"passed": all(c[1] for c in checks),
            "checks": [{"name": n, "ok": bool(ok), "detail": d} for n, ok, d in checks]}


# ------------------------------------------------------------------ render helpers
def attach_latlon(topo: dict, f: dict) -> dict:
    o = f.get("_origin")
    if not o:
        return topo
    for n in topo.get("nodes", []):
        if n.get("x") is not None and n.get("y") is not None:
            n["lat"], n["lon"] = [round(v, 7) for v in to_latlon(n["x"], n["y"], o)]
        mf = n.get("moved_from")
        if isinstance(mf, dict) and mf.get("x") is not None:
            mf["lat"], mf["lon"] = [round(v, 7) for v in to_latlon(mf["x"], mf["y"], o)]
    return topo


def to_mermaid(topo: dict) -> str:
    lines = ["graph TD"]
    for n in topo.get("nodes", []):
        label = n.get("label") or n["id"]
        if n.get("type") == "ap":
            label = f"{n['id']} {n.get('status', '')} AP {n.get('band', '')} ch {n.get('channel', '')}"
            if n.get("site"):
                label += f" at site {n['site']}"
        lines.append(f'  {n["id"]}["{label}"]')
    for l in topo.get("links", []):
        arrow = "-.->" if l.get("medium") == "mesh" else "-->"
        lines.append(f'  {l["from"]} {arrow} {l["to"]}')
    return "\n".join(lines)


AREA_KEYS = ("id", "zone", "x", "y", "cause_layer", "traffic", "priority", "avg_users", "avg_dl_mbps")


def model_input(f: dict) -> dict:
    """The exact JSON the topology model sees.

    Compact on purpose (fewer tokens = faster training and inference): problem
    areas carry a point count instead of point names, and candidate sites name
    the areas they cover. Everything the verifier needs is still here.
    """
    areas = f.get("problem_areas", [])
    out = {
        "area": f.get("area"),
        "radius_m": f.get("radius_m"),
        "zone_counts": f.get("zone_counts"),
        "metrics": f.get("metrics"),
        "existing_aps": [{k: v for k, v in e.items() if k != "bssid"} for e in f.get("existing_aps", [])],
        "problem_areas": [{**{k: a.get(k) for k in AREA_KEYS}, "n_points": len(a.get("points", []))}
                          for a in areas],
        "candidate_sites": [
            {"id": s["id"], "x": s["x"], "y": s["y"],
             "serves_areas": [a["id"] for a in areas if set(s.get("serves") or []) & set(a.get("points", []))]}
            for s in f.get("candidate_sites", [])
        ],
    }
    return out
