"""Rule-based report in the SAME JSON format the LLM must return.
Used as an offline fallback / mock mode and as a reference for the verifier."""
import math
from analysis.geo import origin, to_xy, dist


def _span_m(zones):
    usable = [z for z in zones if z.get("lat") is not None and z.get("lon") is not None]
    if len(usable) < 2:
        return 0.0
    o = origin(usable)
    xy = [to_xy(z["lat"], z["lon"], o) for z in usable]
    return max(dist(a, b) for a in xy for b in xy)


def routing_scheme(span: float) -> dict:
    """Pick flat/static, VLAN or OSPF from surveyed area span (metres)."""
    if span < 100:
        return {
            "scheme": "flat_static",
            "label": "Flat / static routes",
            "rule": "Survey span < 100 m → one flat network with static routes is enough.",
            "detail": "Small area: one flat network with static routes is enough.",
        }
    if span < 500:
        return {
            "scheme": "vlan",
            "label": "VLANs + inter-VLAN routing",
            "rule": "Survey span 100–500 m → VLANs per zone with inter-VLAN routing on the core switch.",
            "detail": "Medium area: use VLANs per zone with inter-VLAN routing on the core switch.",
        }
    return {
        "scheme": "ospf",
        "label": "OSPF between buildings",
        "rule": "Survey span ≥ 500 m → OSPF between building routers, VLANs inside each building.",
        "detail": "Large area: use OSPF between building routers, with VLANs inside each building.",
    }


def routing_design(span):
    return routing_scheme(span)["detail"]


ISSUE = {
    "red": "no usable internet",
    "yellow": "internet available but weak signal",
    "green-congested": "full signal but slow speed per user",
}


def make_report(summary, zones, topology=None):
    placement = summary["placement"]
    routers = placement["routers"]
    areas = summary.get("problem_areas") or [
        {"id": p["point"], "points": [p["point"]], "zone": p["zone"], "cause": p["cause"]}
        for p in summary["problem_points"]
    ]
    problems = [{
        "point": a["points"][0],
        "points": a["points"],
        "area": a.get("id"),
        "zone": a["zone"],
        "issue": ISSUE[a["zone"]],
        "cause": a["cause"],
    } for a in areas]

    solutions = []
    served = set()
    if topology:
        by_area = {a.get("id"): a for a in areas}
        for n in topology.get("nodes", []):
            if n.get("type") != "ap" or n.get("status") == "existing":
                continue
            pts = sorted({pt for aid in n.get("serves", []) for pt in by_area.get(aid, {}).get("points", [])})
            served |= set(pts)
            act = next((a["action"] for a in topology.get("actions", []) if a["target"] == n["id"]), n.get("purpose", ""))
            solutions.append({"points": pts, "router": n["id"], "action": act})
    else:
        for r in routers:
            served |= set(r["serves"])
            solutions.append({
                "points": r["serves"], "router": r["id"],
                "action": f"Place a new or moved access point {r['id']} at ({r['lat']}, {r['lon']}); "
                          "use a channel that does not overlap neighbours.",
            })
    left = sorted({pt for a in areas for pt in a["points"]} - served)
    if left:
        solutions.append({
            "points": left, "router": None,
            "action": "Outside the reach of the proposed APs: add a wired backhaul AP, "
                      "or move the nearest existing AP closer.",
        })

    if topology:
        from ai.topology import to_mermaid
        diagram = to_mermaid(topology)
        scheme = routing_scheme(_span_m(zones))
    else:
        lines = ["graph TD", '  NET["Internet"] --> GW["Gateway router"]',
                 '  GW --> SW["Core switch"]', '  SW --> EX["Existing access points"]']
        for r in routers:
            lines.append(f'  SW --> {r["id"]}["Proposed AP {r["id"]}: serves {", ".join(r["serves"]) or "none"}"]')
        diagram = "\n".join(lines)
        scheme = routing_scheme(_span_m(zones))

    counts = summary["zone_counts"]
    text = (
        f"{summary['points_surveyed']} points surveyed: "
        + ", ".join(f"{v} {k}" for k, v in counts.items())
        + f". The proposed design raises usable coverage from {placement['coverage_before']:.0%} "
        f"to {placement['coverage_after']:.0%} "
        f"(+{placement.get('improvement_pct', round((placement['coverage_after'] - placement['coverage_before']) * 100, 1))}%)."
    )
    by_zone = lambda z: [a for a in areas if a["zone"] == z]
    insights = {
        "red": (f"{len(by_zone('red'))} dead area(s). " + "; ".join(
            f"{a.get('id')}: {a['cause']}" for a in by_zone("red")[:4])) if by_zone("red")
        else "No dead zones were found on the walked route.",
        "yellow": (f"{len(by_zone('yellow'))} weak-signal area(s): the nearest AP is too far. "
                   "Moving it or adding an AP lifts these above the weak threshold.")
        if by_zone("yellow") else "No weak-signal areas.",
        "green_congested": (f"{len(by_zone('green-congested'))} area(s) have full signal but a small share of "
                            "airtime per user. A second AP on a free channel with band steering splits the load.")
        if by_zone("green-congested") else "No congestion detected.",
        "green_good": f"{counts.get('green-good', 0)} point(s) are healthy; keep their APs and channels as they are.",
    }
    return {
        "summary": text,
        "zone_insights": insights,
        "problems": problems,
        "solutions": solutions,
        "routing_design": scheme["detail"],
        "routing_scheme": scheme,
        "diagram_mermaid": diagram,
    }
