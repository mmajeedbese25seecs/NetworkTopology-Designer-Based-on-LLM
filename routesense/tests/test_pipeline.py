"""Run:  python -m pytest -v
Checks every stage of the pipeline with small hand-made data."""
from analysis.zones import classify_point, classify_all
from analysis.heatmap import idw_grid
from analysis.placement import plan, coverage_radius, predicted_rssi
from ai.summary import build_summary
from ai.template_report import make_report
from ai.verify import verify_report, verify_placement


def rd(point, rssi, dl, gw=3, ext=20, online=1):
    return {"point": point, "rssi_dbm": rssi, "dl_mbps": dl, "gw_latency_ms": gw,
            "ext_latency_ms": ext, "online": online}


# ---------- zones ----------
def test_good_point_is_green_good():
    assert classify_point([rd("A", -55, 60)])["zone"] == "green-good"

def test_weak_signal_is_yellow():
    assert classify_point([rd("A", -78, 20)])["zone"] == "yellow"

def test_offline_is_red():
    assert classify_point([rd("A", -90, 0, None, None, 0)])["zone"] == "red"

def test_strong_signal_but_slow_is_congested():
    r = classify_point([rd("A", -50, 3, gw=90, ext=150)])
    assert r["zone"] == "green-congested" and "wireless" in r["cause"]

def test_red_on_busy_path_gets_priority_1():
    pts = [{"point": "A", "lat": "33.6", "lon": "72.9", "traffic": "high"}]
    z = classify_all([rd("A", -90, 0, None, None, 0)], pts)
    assert z[0]["priority"] == 1


# ---------- placement ----------
def make_zones():
    base = {"lat": 33.6428, "lon": 72.9935, "traffic": "high", "cause": "x", "priority": 3}
    zs = []
    for i, (zone, dlat, dlon) in enumerate([("green-good", 0, 0), ("yellow", 0.0002, 0.0002),
                                            ("red", 0.0002, 0.00022), ("red", -0.0003, 0.0003)]):
        zs.append({**base, "point": f"P{i}", "zone": zone, "lat": 33.6428 + dlat,
                   "lon": 72.9935 + dlon, "rssi_dbm": -60, "dl_mbps": 20,
                   "gw_latency_ms": 3, "ext_latency_ms": 20})
    return zs

def test_radius_is_consistent_with_model():
    assert abs(predicted_rssi(coverage_radius()) - (-70)) < 0.1

def test_placement_improves_coverage():
    p = plan(make_zones())
    assert p["routers"] and p["coverage_after"] > p["coverage_before"]

def test_no_problems_means_no_routers():
    zs = [z for z in make_zones() if z["zone"] == "green-good"]
    assert plan(zs)["routers"] == []


# ---------- heatmap ----------
def test_heatmap_has_cells_and_stays_near_data():
    g = idw_grid(make_zones(), "dl_mbps")
    assert g["cells"] and all(c["value"] == 20 for c in g["cells"])


# ---------- AI verification ----------
def test_template_report_passes_verification():
    zs = make_zones(); p = plan(zs); s = build_summary(zs, p)
    r = make_report(s, zs)
    assert verify_report(r, s, p, zs)["passed"]

def test_verifier_catches_invented_point_and_router():
    zs = make_zones(); p = plan(zs); s = build_summary(zs, p)
    r = make_report(s, zs)
    r["problems"].append({"point": "Atlantis", "issue": "x", "cause": "x"})
    r["solutions"][0]["router"] = "R99"
    res = verify_report(r, s, p, zs)
    failed = {c["name"] for c in res["checks"] if not c["ok"]}
    assert not res["passed"]
    assert "every point named exists in the survey" in failed
    assert "only real router ids are used" in failed

def test_verifier_catches_wrong_coverage_claim():
    zs = make_zones(); p = plan(zs)
    p["coverage_after"] = p["coverage_after"] - 0.3     # a number that does not match the data
    name, ok, _ = verify_placement(p, zs)[0]
    assert name == "coverage recomputed matches plan" and not ok
