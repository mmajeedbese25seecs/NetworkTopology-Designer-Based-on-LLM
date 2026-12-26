"""Deterministic verifier: checks a report and a placement against the real data.
This is what makes the LLM output trustworthy: code, not the LLM, has the last word."""
from analysis.geo import origin, to_xy, dist
from analysis.placement import coverage_radius


def verify_placement(placement, zones):
    """Recompute coverage independently of placement.plan()."""
    checks = []
    surveyed = [z for z in zones if z.get("lat") is not None]
    o = origin(surveyed)
    xy = {z["point"]: to_xy(z["lat"], z["lon"], o) for z in surveyed}
    m = placement.get("model") or {}
    params = None
    if m.get("P0_dbm") is not None:
        params = {"p0_dbm": m["P0_dbm"], "path_loss_n": m["path_loss_n"],
                  "good_rssi_dbm": m["good_rssi_dbm"]}
    r = coverage_radius(params)
    rx = [to_xy(x["lat"], x["lon"], o) for x in placement["routers"]]
    good = sum(1 for z in surveyed if z["zone"].startswith("green"))
    fixed = sum(1 for z in surveyed if z["zone"] in ("red", "yellow") and
                rx and min(dist(xy[z["point"]], c) for c in rx) <= r)
    after = (good + fixed) / len(surveyed)
    checks.append(("coverage recomputed matches plan",
                   abs(after - placement.get("coverage_after", after)) < 0.01,
                   f"recomputed {after:.3f}, plan says {placement.get('coverage_after')}"))
    checks.append(("coverage does not get worse",
                   placement.get("coverage_after", 0) >= placement.get("coverage_before", 0), ""))
    xs, ys = [p[0] for p in xy.values()], [p[1] for p in xy.values()]
    inside = all(min(xs) - 30 <= c[0] <= max(xs) + 30 and min(ys) - 30 <= c[1] <= max(ys) + 30 for c in rx)
    checks.append(("routers lie inside the surveyed area", inside, ""))
    return checks


def verify_report(report, summary, placement, zones):
    checks = verify_placement(placement, zones)
    names = {z["point"] for z in zones}
    ids = {r["id"] for r in placement["routers"]}
    known_ids = ids | {r["id"] for r in placement.get("existing") or []}
    mentioned = set()
    for p in report.get("problems", []):
        if p.get("point"):
            mentioned.add(p["point"])
        mentioned |= set(p.get("points") or [])
    for s in report.get("solutions", []):
        mentioned |= set(s.get("points", []))
    bad_names = [n for n in mentioned if n not in names]
    checks.append(("every point named exists in the survey", not bad_names, str(bad_names)))
    need = {p["point"] for p in summary["problem_points"]}
    checks.append(("every problem point is addressed", need <= mentioned, str(sorted(need - mentioned))))
    used = {s["router"] for s in report.get("solutions", []) if s.get("router")}
    checks.append(("only real router ids are used", used <= known_ids, str(sorted(used - known_ids))))
    d = report.get("diagram_mermaid", "")
    shown = {r["id"] for r in placement["routers"] if r.get("serves")}
    missing = sorted(i for i in shown if i not in d)
    checks.append(("diagram is Mermaid and shows every router",
                   d.strip().startswith(("graph", "flowchart")) and not missing, str(missing) if missing else ""))
    checks.append(("routing design is stated", bool(report.get("routing_design")), ""))
    return {"passed": all(c[1] for c in checks),
            "checks": [{"name": n, "ok": bool(ok), "detail": det} for n, ok, det in checks]}
