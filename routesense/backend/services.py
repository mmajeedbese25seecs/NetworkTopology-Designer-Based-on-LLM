"""Shared helpers used by API routes."""
from __future__ import annotations

from typing import Any, Optional

from analysis.zones import classify_all, enrich_metrics
from analysis.heatmap import idw_grid, available_layers, resolve_metric
from analysis.placement import plan, recompute, default_existing_from_zones
from analysis.geo import origin, to_xy, dist
from ai.summary import build_summary
from ai.template_report import make_report, routing_scheme
from ai.verify import verify_report
from ai.llm_client import ask_llm
from backend import db
from backend.config import get_config, zone_thresholds


def resolve_survey_id(survey_id: Optional[int]) -> Optional[int]:
    if survey_id is not None:
        return survey_id
    return db.latest_survey_id()


def load_zones(
    survey_id: Optional[int] = None,
    period: str = "all",
    thresholds: dict | None = None,
) -> tuple[Optional[int], list[dict]]:
    sid = resolve_survey_id(survey_id)
    if sid is None:
        return None, []
    readings = db.list_readings(sid, period=period if period != "all" else None)
    points = db.list_points(sid)
    # If no points table rows, synthesise from readings
    if not points:
        seen = {}
        for r in readings:
            if r["point"] not in seen:
                seen[r["point"]] = {
                    "point": r["point"],
                    "lat": r.get("lat"),
                    "lon": r.get("lon"),
                    "traffic": "",
                }
        points = list(seen.values())
    th = zone_thresholds(thresholds)
    zones = enrich_metrics(classify_all(readings, points, th))
    return sid, zones


def build_summary_cards(zones: list[dict], reading_count: int) -> dict:
    if not zones:
        return {
            "readings": reading_count,
            "points": 0,
            "pct_good": None,
            "dead_zones": 0,
            "avg_per_user_speed": None,
            "zone_counts": {},
        }
    good = sum(1 for z in zones if z["zone"] == "green-good")
    dead = sum(1 for z in zones if z["zone"] == "red")
    pus = [z["per_user_speed"] for z in zones if z.get("per_user_speed") is not None]
    from collections import Counter
    return {
        "readings": reading_count,
        "points": len(zones),
        "pct_good": round(100 * good / len(zones), 1),
        "dead_zones": dead,
        "avg_per_user_speed": round(sum(pus) / len(pus), 2) if pus else None,
        "zone_counts": dict(Counter(z["zone"] for z in zones)),
    }


def cause_breakdown(zones: list[dict]) -> dict:
    layers = {"wireless": 0, "campus": 0, "external": 0, "none": 0}
    details: list[dict] = []
    for z in zones:
        layer = z.get("cause_layer") or "none"
        layers[layer] = layers.get(layer, 0) + 1
        if z["zone"] != "green-good":
            details.append({
                "point": z["point"],
                "zone": z["zone"],
                "cause": z["cause"],
                "cause_layer": layer,
                "priority": z["priority"],
                "action": z.get("action"),
                "traffic": z.get("traffic"),
            })
    details.sort(key=lambda d: d["priority"])
    return {"layers": layers, "problems": details}


def run_placement(
    zones: list[dict],
    routers: list[dict] | None = None,
    include_existing: bool = True,
    progress=None,
) -> dict:
    existing = default_existing_from_zones(zones) if include_existing else []
    if routers is not None:
        # If only suggested moved, keep existing from payload or defaults
        has_existing = any(r.get("kind") == "existing" for r in routers)
        if not has_existing and include_existing:
            routers = existing + routers
        return recompute(zones, routers)
    return plan(zones, existing_routers=existing, progress=progress)


def generate_report(zones: list[dict], placement: dict, mock: bool | None = None) -> dict:
    cfg = get_config()
    mode = (cfg.get("llm") or {}).get("mode", "mock")
    max_retries = int((cfg.get("llm") or {}).get("max_retries", 2))
    if mock is None:
        mock = mode == "mock"

    summary = build_summary(zones, placement)
    report = None
    source = "rule-based template"
    retries = 0
    verification = None
    feedback = None

    if not mock:
        for attempt in range(max_retries + 1):
            try:
                report = ask_llm(summary, feedback)
            except Exception as e:
                report = None
                feedback = str(e)
            if report is None:
                break
            source = "LLM"
            verification = verify_report(report, summary, placement, zones)
            if verification["passed"]:
                retries = attempt
                break
            retries = attempt + 1
            feedback = "\n".join(
                f"- {c['name']}: {c['detail']}"
                for c in verification["checks"] if not c["ok"]
            )
        else:
            pass

    if report is None:
        report = make_report(summary, zones)
        source = "rule-based template"
        verification = verify_report(report, summary, placement, zones)
        retries = 0

    span = 0.0
    usable = [z for z in zones if z.get("lat") is not None]
    if len(usable) >= 2:
        o = origin(usable)
        xy = [to_xy(z["lat"], z["lon"], o) for z in usable]
        span = max(dist(a, b) for a in xy for b in xy)
    scheme = report.get("routing_scheme") or routing_scheme(span)

    return {
        "summary": summary,
        "report": report,
        "verification": verification,
        "source": source,
        "retries": retries,
        "routing_scheme": scheme,
        "mock": mock or source != "LLM",
    }


REQUIRED_READING_COLS = {"point"}
OPTIONAL_READING_COLS = set(db.READING_FIELDS)
REQUIRED_POINT_COLS = {"point", "lat", "lon"}


def validate_readings_rows(rows: list[dict]) -> list[str]:
    errors = []
    if not rows:
        return ["CSV has no data rows."]
    cols = set(rows[0].keys())
    missing = REQUIRED_READING_COLS - cols
    if missing:
        errors.append(f"Missing required column(s): {', '.join(sorted(missing))}")
    for i, r in enumerate(rows[:50], start=2):
        if not (r.get("point") or "").strip():
            errors.append(f"Row {i}: point is empty.")
            break
        for num in ("rssi_dbm", "dl_mbps", "gw_latency_ms", "ext_latency_ms", "lat", "lon"):
            if r.get(num) in (None, ""):
                continue
            try:
                float(r[num])
            except ValueError:
                errors.append(f"Row {i}: {num} must be numeric (got {r[num]!r}).")
                break
    return errors


def validate_points_rows(rows: list[dict]) -> list[str]:
    errors = []
    if not rows:
        return ["Points CSV has no data rows."]
    cols = set(rows[0].keys())
    missing = REQUIRED_POINT_COLS - cols
    if missing:
        errors.append(f"Missing required column(s): {', '.join(sorted(missing))}")
    return errors
