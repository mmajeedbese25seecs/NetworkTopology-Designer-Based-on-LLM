"""Turns zones + placement into the compact, factual summary the LLM receives.
The LLM only ever sees this summary, never raw data, so it cannot invent numbers."""
from collections import Counter

from ai.topology import problem_areas


def build_summary(zones, placement):
    counts = Counter(z["zone"] for z in zones)
    problems = [z for z in zones if z["zone"] != "green-good"]
    problems.sort(key=lambda z: (z["priority"], z["zone"]))
    before = placement.get("coverage_before") or 0
    after = placement.get("coverage_after") or 0
    improvement = placement.get("improvement_pct")
    if improvement is None:
        improvement = round((after - before) * 100, 1)
    return {
        "points_surveyed": len(zones),
        "problem_areas": [
            {k: a[k] for k in ("id", "zone", "points", "cause", "cause_layer", "traffic",
                               "priority", "avg_users", "avg_dl_mbps", "deferred")}
            for a in problem_areas(zones)
        ],
        "zone_counts": dict(counts),
        "causes": dict(Counter(z["cause"] for z in problems)),
        "problem_points": [
            {
                "point": z["point"],
                "zone": z["zone"],
                "cause": z["cause"],
                "cause_layer": z.get("cause_layer"),
                "rssi_dbm": z["rssi_dbm"],
                "dl_mbps": z["dl_mbps"],
                "per_user_speed": z.get("per_user_speed"),
                "traffic": z["traffic"],
                "priority": z["priority"],
                "action": z.get("action"),
            }
            for z in problems
        ],
        "placement": {
            "radius_m": placement.get("radius_m"),
            "coverage_before": before,
            "coverage_after": after,
            "improvement_pct": improvement,
            "capacity_relieved": placement.get("capacity_relieved"),
            "routers": placement.get("routers", []),
        },
    }
