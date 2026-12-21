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


def make_report(summary, zones):
    placement = summary["placement"]
    routers = placement["routers"]
    served = {p for r in routers for p in r["serves"]}
    problems = [{
        "point": p["point"],
        "issue": {
            "red": "no usable internet",
            "yellow": "internet available but weak signal",
            "green-congested": "full signal but slow speed per user",
        }[p["zone"]],
        "cause": p["cause"],
        "zone": p["zone"],
        "action": p.get("action") or "",
    } for p in summary["problem_points"]]

    solutions = []
    for r in routers:
        solutions.append({
            "points": r["serves"],
            "router": r["id"],
            "action": (
                f"Place a new or moved access point {r['id']} at "
                f"({r['lat']}, {r['lon']}); use a channel that does not overlap neighbours."
            ),
        })
    left = [p["point"] for p in summary["problem_points"] if p["point"] not in served]
    if left:
        solutions.append({
            "points": left,
            "router": None,
            "action": (
                "Outside the reach of the proposed routers: add a wired backhaul "
                "AP, or move the nearest existing router closer."
            ),
        })

    lines = [
        "graph TD",
        '  NET["Internet"] --> GW["Gateway router"]',
        '  GW --> SW["Core switch"]',
        '  SW --> EX["Existing access points"]',
    ]
    for r in routers:
        serves = ", ".join(r["serves"]) or "none"
        lines.append(
            f'  SW --> {r["id"]}["Proposed AP {r["id"]}: serves {serves}"]'
        )

    scheme = routing_scheme(_span_m(zones))
    text = (
        f"{summary['points_surveyed']} points surveyed: "
        + ", ".join(f"{v} {k}" for k, v in summary["zone_counts"].items())
        + f". Proposed routers raise good coverage from {placement['coverage_before']:.0%} "
        f"to {placement['coverage_after']:.0%} "
        f"(+{placement.get('improvement_pct', round((placement['coverage_after'] - placement['coverage_before']) * 100, 1))}%)."
    )
    return {
        "summary": text,
        "problems": problems,
        "solutions": solutions,
        "routing_design": scheme["detail"],
        "routing_scheme": scheme,
        "diagram_mermaid": "\n".join(lines),
    }
