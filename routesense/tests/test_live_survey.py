"""Browser survey flow: empty start, measure into the right survey, downloads."""
import io
import time
import zipfile

from fastapi.testclient import TestClient


def _isolate_db(monkeypatch, tmp_path):
    import backend.db as dbmod
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "survey.db")
    monkeypatch.setattr(dbmod, "DATA", tmp_path)
    monkeypatch.setattr(dbmod, "_initialized", False)


def _fake_sample(point, progress=None):
    if progress:
        progress(50, "Reading signal strength")
        progress(100, "Sample complete")
    return {
        "time": "2026-12-10T09:00:00",
        "point": point,
        "ssid": "TEST-WIFI",
        "bssid": "aa:bb",
        "rssi_dbm": -55,
        "signal_pct": 80,
        "channel": "6",
        "band": "2.4 GHz",
        "rate_mbps": "144",
        "gw_latency_ms": 4,
        "gw_loss_pct": 0,
        "ext_latency_ms": 18,
        "ext_loss_pct": 0,
        "dl_mbps": 42,
        "online": 1,
    }


def _wait_job(client, job_id):
    for _ in range(50):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] == "done":
            return job
        if job["status"] == "error":
            raise AssertionError(job.get("error") or job)
        time.sleep(0.05)
    raise AssertionError("measure job did not finish")


def test_starts_empty_then_measures_the_chosen_survey(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    import agent.measure as measure
    monkeypatch.setattr(measure, "measure_sample", _fake_sample)

    from backend.main import app
    with TestClient(app) as client:
        listed = client.get("/api/surveys")
        assert listed.status_code == 200
        assert listed.json() == []

        first = client.post("/api/surveys/start", json={"name": "Library", "notes": "morning"})
        assert first.status_code == 200
        sid = first.json()["id"]
        assert first.json()["source"] == "live"

        other = client.post("/api/surveys/start", json={"name": "Later walk"})
        assert other.status_code == 200
        other_id = other.json()["id"]

        missing = client.post("/api/readings", json={"point": "P-01", "rssi_dbm": -50, "dl_mbps": 10})
        assert missing.status_code == 400

        started = client.post(f"/api/surveys/{sid}/measure", json={
            "point": "P-01", "lat": 33.6428, "lon": 72.9935, "traffic": "high", "samples": 2,
        })
        assert started.status_code == 200
        _wait_job(client, started.json()["job_id"])

        readings = client.get(f"/api/surveys/{sid}/readings").json()
        assert len(readings) == 2
        assert {r["point"] for r in readings} == {"P-01"}
        assert readings[0]["lat"] == 33.6428
        assert client.get(f"/api/surveys/{other_id}/readings").json() == []
        points = client.get(f"/api/surveys/{sid}/points").json()
        assert points[0]["point"] == "P-01"
        assert points[0]["traffic"] == "high"

        demo = client.post("/api/demo/seed")
        assert demo.status_code == 200
        demo_id = demo.json()["survey_id"]
        blocked = client.post("/api/readings", json={
            "survey_id": demo_id, "point": "X", "rssi_dbm": -40, "dl_mbps": 5, "online": 1,
        })
        assert blocked.status_code == 400

        finished = client.post(f"/api/surveys/{sid}/finish")
        assert finished.status_code == 200
        assert finished.json()["summary"]["readings"] == 2

        csv_r = client.get("/api/export/csv", params={"survey_id": sid, "what": "readings"})
        csv_z = client.get("/api/export/csv", params={"survey_id": sid, "what": "zones"})
        csv_p = client.get("/api/export/points", params={"survey_id": sid})
        pdf = client.get("/api/export/pdf", params={"survey_id": sid})
        bundle = client.get("/api/export/bundle", params={"survey_id": sid})

        assert csv_r.status_code == 200 and "text/csv" in csv_r.headers["content-type"]
        assert b"P-01" in csv_r.content
        assert csv_z.status_code == 200 and "text/csv" in csv_z.headers["content-type"]
        assert csv_p.status_code == 200 and "text/csv" in csv_p.headers["content-type"]
        assert b"P-01" in csv_p.content
        assert pdf.status_code == 200 and pdf.headers["content-type"].startswith("application/pdf")
        assert pdf.content.startswith(b"%PDF")
        assert bundle.status_code == 200 and bundle.headers["content-type"].startswith("application/zip")
        names = zipfile.ZipFile(io.BytesIO(bundle.content)).namelist()
        assert sorted(names) == ["points.csv", "readings.csv", "report.pdf", "zones.csv"]
