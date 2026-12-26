"""Automatic survey engine, path-loss fit and topology designer."""
import copy
import time

from fastapi.testclient import TestClient


def _isolate_db(monkeypatch, tmp_path):
    import backend.db as dbmod
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "auto.db")
    monkeypatch.setattr(dbmod, "DATA", tmp_path)
    monkeypatch.setattr(dbmod, "_initialized", False)


def _fast_sim(monkeypatch):
    from backend import config
    cfg = copy.deepcopy(config.get_config())
    cfg["survey"].update({"sim_tick_s": 0.005, "sim_interval_s": 0.03})
    monkeypatch.setattr(config, "_runtime", cfg)


def _run_sim(client):
    sid = client.post("/api/auto/start", json={"mode": "sim"}).json()["survey"]["id"]
    for _ in range(600):
        st = client.get(f"/api/surveys/{sid}/auto/status").json()
        if not st["running"]:
            return sid, st
        time.sleep(0.02)
    raise AssertionError("simulated survey did not finish")


def test_sim_survey_runs_by_itself_and_maps_dead_zones(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    _fast_sim(monkeypatch)
    from backend.main import app
    with TestClient(app) as client:
        sid, st = _run_sim(client)
        assert st["samples"] > 10
        assert st["offline_stretches"] >= 1
        track = client.get(f"/api/surveys/{sid}/track").json()
        assert any(t["online"] == 0 for t in track) and any(t["online"] == 1 for t in track)
        kinds = [e["kind"] for e in client.get(f"/api/surveys/{sid}/events").json()]
        assert "offline" in kinds and "online" in kinds
        zones = client.get("/api/zones", params={"survey_id": sid}).json()
        found = {z["zone"] for z in zones}
        assert {"red", "green-good", "green-congested"} <= found
        # points are named by the backend, never by the user
        assert all(z["point"].startswith("P-") for z in zones)
        # dead zones say why there is no internet
        reasons = {z["cause"] for z in zones if z["zone"] == "red"}
        assert any("association lost" in r for r in reasons)
        assert any("internet does not" in r for r in reasons)
        # live readings cannot be pushed into a simulated survey
        assert client.post("/api/readings", json={"survey_id": sid, "point": "X"}).status_code == 400

        topo = client.post("/api/topology", json={"survey_id": sid}).json()
        assert topo["verification"]["passed"], topo["verification"]
        assert topo["placement"]["model"]["fitted"] is True
        statuses = {n.get("status") for n in topo["topology"]["nodes"] if n["type"] == "ap"}
        assert "existing" in statuses and ({"new", "added", "moved"} & statuses)

        report = client.post("/api/report", json={"survey_id": sid, "mock": True}).json()
        assert report["verification"]["passed"]
        assert set(report["report"]["zone_insights"]) == {"red", "yellow", "green_congested", "green_good"}


def test_topology_verifier_rejects_bad_designs():
    from ai.topology import rule_design, verify_topology
    f = {
        "area": {"points": 4, "span_m": 80, "width_m": 80, "height_m": 40,
                 "min_x": 0, "max_x": 80, "min_y": 0, "max_y": 40},
        "zone_counts": {"red": 2, "green-good": 2},
        "existing_aps": [{"id": "E1", "x": 5, "y": 5, "band": "2.4 GHz", "channel": "6"}],
        "problem_areas": [{"id": "A1", "zone": "red", "points": ["P-003", "P-004"], "x": 70, "y": 30,
                           "cause_layer": "wireless", "cause": "out of range", "traffic": "high", "priority": 1}],
        "candidate_sites": [{"id": "R1", "x": 70, "y": 30, "serves": ["P-003", "P-004"]}],
        "radius_m": 12,
    }
    topo = rule_design(f)
    assert verify_topology(topo, f)["passed"]

    bad = copy.deepcopy(topo)
    bad["routing"]["scheme"] = "ospf"                       # wrong for an 80 m area
    bad["links"] = [l for l in bad["links"] if l["to"] != "R1"]  # orphan AP
    for n in bad["nodes"]:
        if n["id"] == "R1":
            n["x"], n["y"], n["serves"] = 900, 900, ["A9"]   # outside area, fake area
    failed = {c["name"] for c in verify_topology(bad, f)["checks"] if not c["ok"]}
    assert {"routing scheme fits the area size", "every AP reaches the internet",
            "APs lie inside the surveyed area", "only real problem areas are referenced"} <= failed

    clash = copy.deepcopy(topo)
    for n in clash["nodes"]:
        if n.get("type") == "ap":
            n.update({"x": 10, "y": 10, "band": "2.4 GHz", "channel": "6"})
    failed = {c["name"] for c in verify_topology(clash, f)["checks"] if not c["ok"]}
    assert "neighbouring APs use different channels" in failed


def test_path_loss_fit_recovers_the_model():
    import math
    from analysis.geo import to_latlon
    from analysis.placement import fit_path_loss
    o = (33.64, 72.99)
    ap = {"bssid": "aa", "lat": o[0], "lon": o[1]}
    zones = []
    for d in (3, 5, 8, 12, 20, 30, 45, 60):
        lat, lon = to_latlon(d, 0, o)
        zones.append({"bssid": "aa", "lat": lat, "lon": lon, "rssi_dbm": -35 - 10 * 2.5 * math.log10(d)})
    zones.append({"bssid": "zz", "lat": o[0], "lon": o[1], "rssi_dbm": -40})
    fit = fit_path_loss(zones, [ap])
    assert fit and abs(fit["path_loss_n"] - 2.5) < 0.1 and abs(fit["p0_dbm"] + 35) < 1.5


def test_sim_resume_keeps_the_same_campus(monkeypatch, tmp_path):
    """Resuming a simulated survey retraces the original loop, even if the map was moved."""
    _isolate_db(monkeypatch, tmp_path)
    _fast_sim(monkeypatch)
    from backend import autosurvey
    from backend.main import app
    with TestClient(app) as client:
        sid = client.post("/api/auto/start", json={"mode": "sim", "lat": 33.64, "lon": 72.99}).json()["survey"]["id"]
        time.sleep(0.3)
        client.post(f"/api/surveys/{sid}/auto/stop")
        client.post(f"/api/surveys/{sid}/auto/resume", json={"lat": 10.0, "lon": 10.0})
        w = autosurvey.get(sid).source.world
        assert (w.lat0, w.lon0) == (33.64, 72.99)
        client.post(f"/api/surveys/{sid}/auto/stop")
        # the anchor is bookkeeping, not a timeline event
        assert "anchor" not in [e["kind"] for e in client.get(f"/api/surveys/{sid}/events").json()]


def test_model_design_gaps_are_filled_and_wiring_tidied():
    """A model design that forgets an area, duplicates a node and leaves an AP unlinked is tidied."""
    from ai.topology import complete_design, repair_channels, repair_structure, verify_topology
    from training.synth import make_survey
    from analysis.zones import classify_all
    from backend.services import run_placement
    from ai.topology import build_features, rule_design
    readings, points, _ = make_survey(7)
    zones = classify_all(readings, points)
    f = build_features(zones, run_placement(zones))
    topo = rule_design(f)
    assert verify_topology(topo, f)["passed"]
    aps = [n for n in topo["nodes"] if n["type"] == "ap" and n.get("serves")]
    lost = aps[0]["serves"][0]
    for n in aps:                                  # forget one area everywhere
        n["serves"] = [s for s in n["serves"] if s != lost]
    topo["actions"] = [a for a in topo["actions"] if a.get("target") not in {lost, aps[0]["id"]}]
    topo["nodes"].append(dict(aps[-1]))            # duplicate node
    topo["links"] = [l for l in topo["links"] if l["to"] != aps[-1]["id"]]   # unlinked AP
    assert not verify_topology(topo, f)["passed"]
    repair_structure(topo)
    filled = complete_design(topo, f)
    repair_channels(topo, f)
    assert any(lost in x for x in filled)
    assert verify_topology(topo, f)["passed"], verify_topology(topo, f)
