"""RouteSense backend.

Run from the repo root:
  uvicorn backend.main:app --reload

Open http://localhost:8000 for the dashboard, /docs for the API.
"""
from __future__ import annotations

import csv
import io
import sys
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import (
    FastAPI, File, Form, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import db
from backend.config import get_config, update_config, reset_config
from backend.jobs import run_in_background, get_job
from backend.ws import hub, broadcast_threadsafe
from backend.services import (
    load_zones, build_summary_cards, cause_breakdown, run_placement,
    generate_report, validate_readings_rows, validate_points_rows, resolve_survey_id,
)
from analysis.heatmap import idw_grid, available_layers
from ai.template_report import routing_scheme
from analysis.geo import origin, to_xy, dist


@asynccontextmanager
async def lifespan(_app: FastAPI):
    import asyncio
    from backend.ws import set_loop
    set_loop(asyncio.get_running_loop())
    db.init_db()
    yield
    from backend import autosurvey
    autosurvey.stop_all()


app = FastAPI(title="RouteSense", version="2.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- models ----------
class ReadingIn(BaseModel):
    time: Optional[str] = None
    point: str
    ssid: Optional[str] = None
    bssid: Optional[str] = None
    rssi_dbm: Optional[float] = None
    signal_pct: Optional[float] = None
    channel: Optional[str] = None
    band: Optional[str] = None
    rate_mbps: Optional[str] = None
    gw_latency_ms: Optional[float] = None
    gw_loss_pct: Optional[float] = None
    ext_latency_ms: Optional[float] = None
    ext_loss_pct: Optional[float] = None
    dl_mbps: Optional[float] = None
    online: float = 1
    lat: Optional[float] = None
    lon: Optional[float] = None
    survey_id: Optional[int] = None


class ThresholdOverrides(BaseModel):
    weak_rssi_dbm: Optional[float] = None
    no_net_dl_mbps: Optional[float] = None
    poor_dl_mbps: Optional[float] = None
    high_latency_ms: Optional[float] = None
    gw_bad_latency_ms: Optional[float] = None
    grid_n: Optional[int] = None


class PlacementRequest(BaseModel):
    survey_id: Optional[int] = None
    period: str = "all"
    routers: Optional[list[dict[str, Any]]] = None
    include_existing: bool = True
    thresholds: Optional[ThresholdOverrides] = None


class ReportRequest(BaseModel):
    survey_id: Optional[int] = None
    period: str = "all"
    mock: Optional[bool] = None
    routers: Optional[list[dict[str, Any]]] = None
    thresholds: Optional[ThresholdOverrides] = None


class ConfigUpdate(BaseModel):
    survey: Optional[dict[str, Any]] = None
    topology: Optional[dict[str, Any]] = None
    report: Optional[dict[str, Any]] = None
    zones: Optional[dict[str, Any]] = None
    heatmap: Optional[dict[str, Any]] = None
    placement: Optional[dict[str, Any]] = None
    congestion: Optional[dict[str, Any]] = None
    llm: Optional[dict[str, Any]] = None
    app: Optional[dict[str, Any]] = None


class StartSurvey(BaseModel):
    name: str
    notes: Optional[str] = None


class AutoStart(BaseModel):
    name: Optional[str] = None
    mode: str = "live"          # live | sim
    interval_s: Optional[float] = None
    lat: Optional[float] = None
    lon: Optional[float] = None


class PositionIn(BaseModel):
    lat: float
    lon: float
    accuracy: Optional[float] = None


class MeasureRequest(BaseModel):
    point: str
    lat: Optional[float] = None
    lon: Optional[float] = None
    traffic: str = ""
    samples: int = 2


class JobRequest(BaseModel):
    survey_id: Optional[int] = None
    period: str = "all"
    metric: str = "speed"
    thresholds: Optional[ThresholdOverrides] = None
    routers: Optional[list[dict[str, Any]]] = None
    mock: Optional[bool] = None


def _th_dict(t: ThresholdOverrides | None) -> dict:
    if not t:
        return {}
    return {k: v for k, v in t.model_dump().items() if v is not None}


# ---------- health / config ----------
@app.get("/api/health")
def health():
    return {"ok": True, "app": "RouteSense"}


@app.get("/api/models")
def api_models():
    from ai.model_client import report_provider
    cfg = get_config()
    t = cfg.get("topology") or {}
    return {
        "topology_designer": t.get("designer", "rules"),
        "topology_model": t.get("model"),
        "report_provider": report_provider(),
        "gemini_key": bool(__import__("os").environ.get("GEMINI_API_KEY")),
    }


@app.get("/api/config")
def api_get_config():
    return get_config()


@app.put("/api/config")
def api_put_config(body: ConfigUpdate):
    overlay = {k: v for k, v in body.model_dump().items() if v is not None}
    return update_config(overlay)


@app.post("/api/config/reset")
def api_reset_config():
    return reset_config()


# ---------- surveys ----------
@app.get("/api/surveys")
def api_list_surveys():
    return db.list_surveys()


@app.get("/api/surveys/{survey_id}")
def api_get_survey(survey_id: int):
    s = db.get_survey(survey_id)
    if not s:
        raise HTTPException(404, f"Survey {survey_id} not found.")
    return s


@app.delete("/api/surveys/{survey_id}")
def api_delete_survey(survey_id: int):
    if not db.delete_survey(survey_id):
        raise HTTPException(404, f"Survey {survey_id} not found.")
    return {"ok": True}


@app.get("/api/surveys/{survey_id}/readings")
def api_survey_readings(
    survey_id: int,
    period: str = Query("all", pattern="^(all|peak|offpeak)$"),
):
    if not db.get_survey(survey_id):
        raise HTTPException(404, f"Survey {survey_id} not found.")
    return db.list_readings(survey_id, period=None if period == "all" else period)


@app.get("/api/surveys/{survey_id}/points")
def api_survey_points(survey_id: int):
    if not db.get_survey(survey_id):
        raise HTTPException(404, f"Survey {survey_id} not found.")
    return db.list_points(survey_id)


@app.post("/api/surveys/upload")
async def api_upload_survey(
    name: str = Form("Uploaded survey"),
    period: str = Form("all"),
    readings_file: UploadFile = File(...),
    points_file: Optional[UploadFile] = File(None),
):
    try:
        raw = (await readings_file.read()).decode("utf-8-sig")
        readings = list(csv.DictReader(io.StringIO(raw)))
    except Exception as e:
        raise HTTPException(400, f"Could not parse readings CSV: {e}") from e

    errors = validate_readings_rows(readings)
    if errors:
        raise HTTPException(400, {"message": "Invalid readings CSV", "errors": errors})

    points: list[dict] = []
    if points_file is not None and points_file.filename:
        try:
            praw = (await points_file.read()).decode("utf-8-sig")
            points = list(csv.DictReader(io.StringIO(praw)))
        except Exception as e:
            raise HTTPException(400, f"Could not parse points CSV: {e}") from e
        perr = validate_points_rows(points)
        if perr:
            raise HTTPException(400, {"message": "Invalid points CSV", "errors": perr})
    else:
        # Synthesize points from readings that carry lat/lon
        seen = {}
        for r in readings:
            p = (r.get("point") or "").strip()
            if not p or p in seen:
                continue
            seen[p] = {
                "point": p,
                "lat": r.get("lat") or "",
                "lon": r.get("lon") or "",
                "traffic": r.get("traffic") or "",
            }
        points = list(seen.values())
        if not points:
            raise HTTPException(
                400,
                "No points_file provided and readings lack lat/lon to synthesise points.",
            )

    sid = db.create_survey(name=name, period=period, source="upload")
    db.insert_points(sid, points)
    db.insert_readings(sid, readings)
    return {
        "ok": True,
        "survey_id": sid,
        "points": len(points),
        "readings": len(readings),
    }


@app.post("/api/demo/seed")
def api_seed_demo():
    from tools.seed_demo import write_demo_csvs
    write_demo_csvs()
    sid = db.seed_demo_survey()
    return {
        "ok": True,
        "survey_id": sid,
        "message": "Sample survey loaded (SIMULATED). This is not a real walk.",
    }


@app.get("/api/agent/status")
def api_agent_status():
    from agent.measure import wifi_status
    return wifi_status()


@app.post("/api/surveys/start")
def api_start_survey(body: StartSurvey):
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "Give the survey a name before starting.")
    sid = db.create_survey(name, source="live", notes=body.notes, status="open")
    return db.get_survey(sid)


# ---------- automatic survey ----------
@app.post("/api/auto/start")
def api_auto_start(body: AutoStart):
    from backend import autosurvey
    from datetime import datetime
    mode = body.mode if body.mode in ("live", "sim") else "live"
    name = (body.name or "").strip() or (
        ("Simulated walk " if mode == "sim" else "Survey ") + datetime.now().strftime("%d %b %H:%M")
    )
    sid = db.create_survey(name, source="live" if mode == "live" else "sim",
                           notes=f"Automatic survey ({mode})", status="open")
    eng = autosurvey.start(sid, mode=mode, lat=body.lat, lon=body.lon, interval_s=body.interval_s)
    return {"survey": db.get_survey(sid), "status": eng.snapshot()}


@app.post("/api/surveys/{survey_id}/auto/stop")
def api_auto_stop(survey_id: int):
    from backend import autosurvey
    if not db.get_survey(survey_id):
        raise HTTPException(404, f"Survey {survey_id} not found.")
    snap = autosurvey.stop(survey_id)
    db.set_survey_status(survey_id, "complete")
    _, zones = load_zones(survey_id, "all")
    return {
        "status": snap,
        "survey": db.get_survey(survey_id),
        "summary": build_summary_cards(zones, db.count_readings(survey_id)),
    }


@app.post("/api/surveys/{survey_id}/auto/resume")
def api_auto_resume(survey_id: int, body: AutoStart):
    from backend import autosurvey
    s = db.get_survey(survey_id)
    if not s:
        raise HTTPException(404, f"Survey {survey_id} not found.")
    if s.get("source") == "demo":
        raise HTTPException(400, "This is a sample survey. Start a new survey to measure for real.")
    mode = "sim" if s.get("source") == "sim" else "live"
    db.set_survey_status(survey_id, "open")
    eng = autosurvey.start(survey_id, mode=mode, lat=body.lat, lon=body.lon, interval_s=body.interval_s)
    return {"survey": db.get_survey(survey_id), "status": eng.snapshot()}


@app.get("/api/surveys/{survey_id}/auto/status")
def api_auto_status(survey_id: int):
    from backend import autosurvey
    eng = autosurvey.get(survey_id)
    return eng.snapshot() if eng else {"survey_id": survey_id, "running": False, "phase": "idle"}


@app.post("/api/surveys/{survey_id}/position")
def api_position(survey_id: int, body: PositionIn):
    from backend import autosurvey
    eng = autosurvey.get(survey_id)
    if not eng:
        return {"ok": False, "running": False}
    eng.source.set_position(body.lat, body.lon, body.accuracy)
    return {"ok": True, "running": eng.state.get("running", False)}


@app.get("/api/surveys/{survey_id}/track")
def api_track(survey_id: int):
    if not db.get_survey(survey_id):
        raise HTTPException(404, f"Survey {survey_id} not found.")
    return db.list_track(survey_id)


@app.get("/api/surveys/{survey_id}/events")
def api_events(survey_id: int):
    if not db.get_survey(survey_id):
        raise HTTPException(404, f"Survey {survey_id} not found.")
    return db.list_events(survey_id)


@app.post("/api/topology")
def api_topology(body: PlacementRequest):
    from backend.services import design_topology
    _, zones = load_zones(body.survey_id, body.period, _th_dict(body.thresholds))
    if not zones:
        raise HTTPException(404, "No survey data yet.")
    placement = run_placement(zones, routers=body.routers, include_existing=body.include_existing)
    out = design_topology(zones, placement, body.routers)
    return {**out, "placement": placement}


@app.post("/api/surveys/{survey_id}/measure")
def api_measure(survey_id: int, body: MeasureRequest):
    survey = db.get_survey(survey_id)
    if not survey:
        raise HTTPException(404, f"Survey {survey_id} not found.")
    if survey.get("source") == "demo":
        raise HTTPException(400, "This is a sample survey. Start a new survey to measure for real.")
    point = (body.point or "").strip()
    if not point:
        raise HTTPException(400, "Name this stop before measuring.")
    samples = max(1, min(int(body.samples or 1), 5))
    traffic = (body.traffic or "").strip().lower()

    def work(progress):
        from agent.measure import measure_sample
        ids = []
        last = None
        for i in range(samples):
            def step(pct, msg, i=i):
                progress(int((i * 100 + pct) / samples), f"Sample {i + 1} of {samples}: {msg}")

            try:
                reading = measure_sample(point, progress=step)
            except Exception as e:
                raise RuntimeError(str(e)) from None
            reading["lat"] = body.lat
            reading["lon"] = body.lon
            reading["point"] = point
            rid = db.insert_reading(survey_id, reading)
            ids.append(rid)
            last = {**reading, "id": rid}
            broadcast_threadsafe(survey_id, {
                "type": "reading",
                "survey_id": survey_id,
                "id": rid,
                "reading": last,
            })
        db.upsert_point(survey_id, point, body.lat, body.lon, traffic)
        progress(100, "Stop saved")
        return {"point": point, "reading_ids": ids, "samples": samples}

    jid = run_in_background("measure", work)
    return {"job_id": jid, "kind": "measure"}


@app.post("/api/surveys/{survey_id}/finish")
def api_finish_survey(survey_id: int):
    survey = db.get_survey(survey_id)
    if not survey:
        raise HTTPException(404, f"Survey {survey_id} not found.")
    db.set_survey_status(survey_id, "complete")
    _, zones = load_zones(survey_id, "all")
    return {
        "survey": db.get_survey(survey_id),
        "summary": build_summary_cards(zones, db.count_readings(survey_id)),
    }


@app.delete("/api/surveys/{survey_id}/points/{point}")
def api_delete_point(survey_id: int, point: str):
    if not db.get_survey(survey_id):
        raise HTTPException(404, f"Survey {survey_id} not found.")
    db.delete_point(survey_id, point)
    return {"ok": True}


# ---------- readings (agent + live) ----------
@app.post("/api/readings")
@app.post("/readings")  # back-compat for agent/agent.py
async def api_add_reading(r: ReadingIn):
    if r.survey_id is None:
        raise HTTPException(
            400,
            "survey_id is required. Start a survey in the browser, then measure there.",
        )
    survey = db.get_survey(r.survey_id)
    if not survey:
        raise HTTPException(404, f"Survey {r.survey_id} not found.")
    if survey.get("source") in ("demo", "sim"):
        raise HTTPException(400, "Live readings cannot be added to a sample or simulated survey.")
    data = r.model_dump()
    data.pop("survey_id", None)
    rid = db.insert_reading(r.survey_id, data)
    if r.lat is not None and r.lon is not None:
        db.upsert_point(r.survey_id, r.point, r.lat, r.lon, "")
    payload = {"type": "reading", "survey_id": r.survey_id, "id": rid, "reading": {**data, "id": rid}}
    try:
        await hub.broadcast(r.survey_id, payload)
    except Exception:
        pass
    return {"ok": True, "id": rid, "survey_id": r.survey_id}


@app.get("/api/readings")
@app.get("/readings")
def api_list_readings(survey_id: Optional[int] = None, period: str = "all"):
    sid = resolve_survey_id(survey_id)
    if sid is None:
        return []
    return db.list_readings(sid, period=None if period == "all" else period)


# ---------- analysis endpoints ----------
@app.get("/api/summary")
def api_summary(
    survey_id: Optional[int] = None,
    period: str = Query("all", pattern="^(all|peak|offpeak)$"),
    weak_rssi_dbm: Optional[float] = None,
    poor_dl_mbps: Optional[float] = None,
    no_net_dl_mbps: Optional[float] = None,
):
    th = {
        k: v for k, v in {
            "weak_rssi_dbm": weak_rssi_dbm,
            "poor_dl_mbps": poor_dl_mbps,
            "no_net_dl_mbps": no_net_dl_mbps,
        }.items() if v is not None
    }
    sid, zones = load_zones(survey_id, period, th)
    if sid is None:
        return build_summary_cards([], 0)
    return build_summary_cards(zones, db.count_readings(sid))


@app.get("/api/zones")
@app.get("/zones")
def api_zones(
    survey_id: Optional[int] = None,
    period: str = Query("all", pattern="^(all|peak|offpeak)$"),
    weak_rssi_dbm: Optional[float] = None,
    poor_dl_mbps: Optional[float] = None,
    no_net_dl_mbps: Optional[float] = None,
    high_latency_ms: Optional[float] = None,
    demo: bool = False,
):
    if demo and survey_id is None:
        # Ensure demo exists
        surveys = [s for s in db.list_surveys() if s.get("source") == "demo"]
        if not surveys:
            from tools.seed_demo import write_demo_csvs
            write_demo_csvs()
            survey_id = db.seed_demo_survey()
        else:
            survey_id = surveys[0]["id"]
    th = {
        k: v for k, v in {
            "weak_rssi_dbm": weak_rssi_dbm,
            "poor_dl_mbps": poor_dl_mbps,
            "no_net_dl_mbps": no_net_dl_mbps,
            "high_latency_ms": high_latency_ms,
        }.items() if v is not None
    }
    sid, zones = load_zones(survey_id, period, th)
    return zones


@app.get("/api/causes")
def api_causes(
    survey_id: Optional[int] = None,
    period: str = "all",
    weak_rssi_dbm: Optional[float] = None,
    poor_dl_mbps: Optional[float] = None,
):
    th = {
        k: v for k, v in {
            "weak_rssi_dbm": weak_rssi_dbm,
            "poor_dl_mbps": poor_dl_mbps,
        }.items() if v is not None
    }
    _, zones = load_zones(survey_id, period, th)
    return cause_breakdown(zones)


@app.get("/api/layers")
def api_layers():
    return available_layers()


@app.get("/api/heatmap")
@app.get("/heatmap")
def api_heatmap(
    metric: str = "speed",
    survey_id: Optional[int] = None,
    period: str = "all",
    grid_n: Optional[int] = None,
    weak_rssi_dbm: Optional[float] = None,
    poor_dl_mbps: Optional[float] = None,
    demo: bool = False,
):
    if demo and survey_id is None:
        surveys = [s for s in db.list_surveys() if s.get("source") == "demo"]
        survey_id = surveys[0]["id"] if surveys else db.seed_demo_survey()
    th = {
        k: v for k, v in {
            "weak_rssi_dbm": weak_rssi_dbm,
            "poor_dl_mbps": poor_dl_mbps,
        }.items() if v is not None
    }
    _, zones = load_zones(survey_id, period, th)
    return idw_grid(zones, metric=metric, n=grid_n)


@app.post("/api/placement")
def api_placement(body: PlacementRequest):
    _, zones = load_zones(body.survey_id, body.period, _th_dict(body.thresholds))
    if not zones:
        return {
            "routers": [], "existing": [], "needing": 0,
            "coverage_before": 0, "coverage_after": 0, "improvement_pct": 0,
            "radius_m": 0, "capacity_relieved": 0,
        }
    return run_placement(zones, routers=body.routers, include_existing=body.include_existing)


@app.get("/api/placement")
@app.get("/placement")
def api_placement_get(
    survey_id: Optional[int] = None,
    period: str = "all",
    demo: bool = False,
):
    if demo and survey_id is None:
        surveys = [s for s in db.list_surveys() if s.get("source") == "demo"]
        survey_id = surveys[0]["id"] if surveys else db.seed_demo_survey()
    _, zones = load_zones(survey_id, period)
    if not zones:
        return {"routers": [], "existing": [], "needing": 0,
                "coverage_before": 0, "coverage_after": 0, "improvement_pct": 0}
    return run_placement(zones)


@app.post("/api/report")
def api_report(body: ReportRequest):
    _, zones = load_zones(body.survey_id, body.period, _th_dict(body.thresholds))
    if not zones:
        raise HTTPException(404, "No survey data to report on. Seed demo or upload a CSV.")
    placement = run_placement(zones, routers=body.routers)
    return generate_report(zones, placement, mock=body.mock)


@app.get("/api/report")
@app.get("/report")
def api_report_get(
    survey_id: Optional[int] = None,
    period: str = "all",
    mock: bool = True,
    demo: bool = False,
):
    if demo and survey_id is None:
        surveys = [s for s in db.list_surveys() if s.get("source") == "demo"]
        survey_id = surveys[0]["id"] if surveys else db.seed_demo_survey()
    _, zones = load_zones(survey_id, period)
    if not zones:
        raise HTTPException(404, "No survey data to report on.")
    placement = run_placement(zones)
    return generate_report(zones, placement, mock=mock)


@app.get("/api/routing-scheme")
def api_routing_scheme(survey_id: Optional[int] = None, period: str = "all"):
    _, zones = load_zones(survey_id, period)
    usable = [z for z in zones if z.get("lat") is not None and z.get("lon") is not None]
    span = 0.0
    if len(usable) >= 2:
        o = origin(usable)
        xy = [to_xy(z["lat"], z["lon"], o) for z in usable]
        span = max(dist(a, b) for a in xy for b in xy)
    scheme = routing_scheme(span)
    return {**scheme, "span_m": round(span, 1), "points": len(usable)}


# ---------- background jobs ----------
@app.post("/api/jobs/{kind}")
def api_start_job(kind: str, body: JobRequest):
    if kind not in ("heatmap", "placement", "report"):
        raise HTTPException(400, f"Unknown job kind '{kind}'. Use heatmap|placement|report.")

    def work(progress):
        _, zones = load_zones(body.survey_id, body.period, _th_dict(body.thresholds))
        if not zones:
            raise ValueError("No survey data available.")
        if kind == "heatmap":
            progress(5, "Loading zones")
            grid_n = (_th_dict(body.thresholds) or {}).get("grid_n")
            return idw_grid(zones, metric=body.metric, n=grid_n, progress=progress)
        if kind == "placement":
            progress(5, "Planning routers")
            return run_placement(
                zones, routers=body.routers, progress=progress,
            )
        progress(10, "Generating report")
        placement = run_placement(zones, routers=body.routers, progress=progress)
        progress(70, "Writing AI report")
        result = generate_report(zones, placement, mock=body.mock)
        progress(100, "Done")
        return result

    jid = run_in_background(kind, work)
    return {"job_id": jid, "kind": kind}


@app.get("/api/jobs/{job_id}")
def api_get_job(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, f"Job {job_id} not found.")
    return job


# ---------- export ----------
def _simple_pdf(lines: list[str]) -> bytes:
    """Minimal single-page PDF (Helvetica) — no third-party dependency."""
    # Escape PDF string specials
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    content_lines = ["BT", "/F1 11 Tf", "50 780 Td", "14 TL"]
    first = True
    for raw in lines:
        text = esc(raw[:110])
        if first:
            content_lines.append(f"({text}) Tj")
            first = False
        else:
            content_lines.append(f"T* ({text}) Tj")
    content_lines.append("ET")
    stream = "\n".join(content_lines).encode("latin-1", errors="replace")

    objs: list[bytes] = []
    objs.append(b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n")
    objs.append(b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n")
    objs.append(
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources<< /Font<< /F1 5 0 R >> >> >>endobj\n"
    )
    objs.append(
        f"4 0 obj<< /Length {len(stream)} >>stream\n".encode() + stream + b"\nendstream\nendobj\n"
    )
    objs.append(b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n")

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode())
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(
        f"trailer<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return bytes(out)


@app.get("/api/export/csv")
def api_export_csv(
    survey_id: Optional[int] = None,
    period: str = "all",
    what: str = Query("readings", pattern="^(readings|zones)$"),
):
    sid = resolve_survey_id(survey_id)
    if sid is None:
        raise HTTPException(404, "No survey available.")
    if what == "readings":
        rows = db.list_readings(sid, period=None if period == "all" else period)
    else:
        _, rows = load_zones(sid, period)

    if not rows:
        raise HTTPException(404, "Nothing to export.")

    filename = f"routesense_{what}_{sid}.csv"
    return StreamingResponse(
        iter([_rows_csv(rows)]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/points")
def api_export_points(survey_id: Optional[int] = None):
    sid = resolve_survey_id(survey_id)
    if sid is None:
        raise HTTPException(404, "No survey available.")
    rows = db.list_points(sid)
    if not rows:
        raise HTTPException(404, "This survey has no points yet.")
    return StreamingResponse(
        iter([_rows_csv(rows)]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="routesense_points_{sid}.csv"'},
    )


@app.get("/api/export/bundle")
def api_export_bundle(survey_id: Optional[int] = None, period: str = "all", mock: bool = True):
    sid = resolve_survey_id(survey_id)
    if sid is None:
        raise HTTPException(404, "No survey available.")
    readings = db.list_readings(sid, period=None if period == "all" else period)
    points = db.list_points(sid)
    _, zones = load_zones(sid, period)
    if not readings and not points:
        raise HTTPException(404, "Nothing to download yet. Measure at least one stop.")
    pdf, _ = _build_report_pdf(sid, period, mock=mock)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("readings.csv", _rows_csv(readings) or "point\n")
        zf.writestr("points.csv", _rows_csv(points) or "point,lat,lon,traffic\n")
        zf.writestr("zones.csv", _rows_csv(zones) or "point,zone\n")
        zf.writestr("report.pdf", pdf)
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="routesense_survey_{sid}.zip"'},
    )


def _rows_csv(rows: list[dict]) -> str:
    if not rows:
        return ""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()), extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def _build_report_pdf(
    survey_id: Optional[int],
    period: str = "all",
    mock: Optional[bool] = True,
    thresholds: Optional[dict] = None,
    routers: Optional[list] = None,
) -> tuple[bytes, int]:
    sid = resolve_survey_id(survey_id)
    _, zones = load_zones(sid, period, thresholds or {})
    if not zones:
        raise HTTPException(404, "No survey data to export.")
    placement = run_placement(zones, routers=routers)
    result = generate_report(zones, placement, mock=mock)
    from backend.pdf_report import build_pdf
    survey = db.get_survey(sid) if sid else None
    return build_pdf(survey, zones, placement, result), sid or 0


@app.get("/api/export/pdf")
def api_export_pdf_get(
    survey_id: Optional[int] = None,
    period: str = "all",
    mock: bool = True,
):
    pdf, sid = _build_report_pdf(survey_id, period, mock=mock)
    filename = f"routesense_report_{sid}.pdf"
    return StreamingResponse(
        iter([pdf]),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/export/pdf")
def api_export_pdf_post(body: ReportRequest):
    pdf, sid = _build_report_pdf(
        body.survey_id,
        body.period,
        mock=body.mock,
        thresholds=_th_dict(body.thresholds),
        routers=body.routers,
    )
    filename = f"routesense_report_{sid}.pdf"
    return StreamingResponse(
        iter([pdf]),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------- websocket ----------
@app.websocket("/ws/survey/{survey_id}")
async def ws_survey(websocket: WebSocket, survey_id: int):
    await hub.connect(survey_id, websocket)
    try:
        await websocket.send_json({"type": "hello", "survey_id": survey_id})
        while True:
            # Keep alive; clients may send pings
            await websocket.receive_text()
    except WebSocketDisconnect:
        await hub.disconnect(survey_id, websocket)
    except Exception:
        await hub.disconnect(survey_id, websocket)


# ---------- static frontend (must be last) ----------
FRONTEND = ROOT / "frontend"
app.mount("/", StaticFiles(directory=str(FRONTEND), html=True), name="frontend")
