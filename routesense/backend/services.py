"""Shared helpers used by API routes."""
from __future__ import annotations

import copy
import hashlib
import json
import threading
from typing import Any, Optional

from analysis.zones import classify_all, enrich_metrics
from analysis.heatmap import idw_grid, available_layers, resolve_metric
from analysis.placement import plan, recompute, default_existing_from_zones, fit_path_loss
from analysis.geo import origin, to_xy, dist
from ai.summary import build_summary
from ai.template_report import make_report, routing_scheme
from ai.verify import verify_report
from ai.prompt import SYSTEM as REPORT_SYSTEM, build_prompt
from ai.model_client import ask_report_llm, ask_topology_model, report_provider
from ai import topology as topo_mod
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
    located = default_existing_from_zones(zones)
    existing = located if include_existing else []
    fit = fit_path_loss(zones, located)
    params = None
    if fit:
        from backend.config import placement_params
        params = placement_params({"p0_dbm": fit["p0_dbm"], "path_loss_n": fit["path_loss_n"]})
    if routers is not None:
        # If only suggested moved, keep existing from payload or defaults
        has_existing = any(r.get("kind") == "existing" for r in routers)
        if not has_existing and include_existing:
            routers = existing + routers
        out = recompute(zones, routers, params=params)
        # keep located AP details (bssid, channel, band) on the existing routers
        info = {e["id"]: e for e in located}
        out["existing"] = [{**info.get(r["id"], {}), **r} for r in out.get("existing", [])]
    else:
        out = plan(zones, existing_routers=existing, params=params, progress=progress)
        info = {e["id"]: e for e in located}
        out["existing"] = [{**info.get(r["id"], {}), **r} for r in out.get("existing", [])]
    out.setdefault("model", {})
    out["model"]["fitted"] = bool(fit)
    if fit:
        out["model"]["fit_samples"] = fit["samples"]
    return out


# A trained model on a laptop CPU needs minutes per design. Identical requests (double clicks,
# tab switches, the report asking for the design the Topology tab just made) wait for the one
# running call and share its result instead of queueing more model calls.
_design_cache: dict[str, dict] = {}
_design_locks: dict[str, threading.Lock] = {}
_design_guard = threading.Lock()


def design_topology(zones: list[dict], placement: dict, user_routers: list[dict] | None = None) -> dict:
    """Run the topology designer (trained model if configured, else rules), once per input."""
    tcfg = get_config().get("topology") or {}
    key = hashlib.sha1(json.dumps([zones, placement, user_routers, tcfg.get("designer"), tcfg.get("model")],
                                  sort_keys=True, default=str).encode()).hexdigest()
    with _design_guard:
        lock = _design_locks.setdefault(key, threading.Lock())
    with lock:
        if key not in _design_cache:
            _design_cache[key] = _design_topology(zones, placement, user_routers)
            while len(_design_cache) > 20:
                _design_cache.pop(next(iter(_design_cache)))
        out = _design_cache[key]
    with _design_guard:
        _design_locks.pop(key, None)
    return copy.deepcopy(out)


def _design_topology(zones: list[dict], placement: dict, user_routers: list[dict] | None = None) -> dict:
    cfg = get_config()
    tcfg = cfg.get("topology") or {}
    features = topo_mod.build_features(zones, placement)
    model_in = topo_mod.model_input(features)
    designer = tcfg.get("designer", "rules")
    topology, source, retries, verification, errors = None, "rule-based designer", 0, None, []
    tidy_notes: list[str] = []
    gap_notes: list[str] = []
    if designer == "optimal":
        from ai.optimizer import optimal_design
        cand = optimal_design(features, zones, user_routers)
        ver = topo_mod.verify_topology(cand, features)
        if ver["passed"]:
            topology, verification = cand, ver
            source = "optimal designer (greedy set cover + k-means + path-loss model)"
        else:
            errors.append("optimal design failed: " + ", ".join(c["name"] for c in ver["checks"] if not c["ok"]))
    elif designer != "rules":
        # The model was trained on survey -> design only, so a retry does not send it an error
        # list (it was never taught to read one); it simply samples a fresh design.
        for attempt in range(int(tcfg.get("max_retries", 1)) + 1):
            try:
                cand = ask_topology_model(model_in, temperature=0.0 if attempt == 0 else 0.4)
            except Exception as e:
                errors.append(f"model call failed: {e}")
                break
            if not cand:
                errors.append(f"attempt {attempt + 1}: model returned no JSON")
                continue
            structure_fixes = topo_mod.repair_structure(cand)
            filled = topo_mod.complete_design(cand, features)
            channel_fixes = topo_mod.repair_channels(cand, features)
            ver = topo_mod.verify_topology(cand, features)
            n_areas = len(features.get("problem_areas", []))
            gaps = [x for x in filled if x.startswith("area ")]
            if ver["passed"] and len(gaps) > max(1, n_areas // 3):
                # the model left most of the work undone: that is a rule design, not the model's
                errors.append(f"attempt {attempt + 1}: model handled too few problem areas "
                              f"({n_areas - len(gaps)} of {n_areas})")
                continue
            if ver["passed"]:
                topology, verification, retries = cand, ver, attempt
                source = f"trained model ({tcfg.get('model', designer)})"
                if channel_fixes:
                    tidy_notes.append(f"{channel_fixes} channel(s)")
                if structure_fixes:
                    tidy_notes.append(f"{len(structure_fixes)} wiring fix(es)")
                if filled:
                    tidy_notes.append(f"{len(filled)} gap(s) filled from the rule designer")
                gap_notes = filled
                break
            errors.append(f"attempt {attempt + 1} failed: " + ", ".join(c["name"] for c in ver["checks"] if not c["ok"]))
    if topology is None and designer not in ("rules", "optimal"):
        # The model was tried first and failed: fall back to the optimal designer, which places
        # routers for every problem spot, before the simpler rule designer.
        from ai.optimizer import optimal_design
        try:
            cand = optimal_design(features, zones, user_routers)
            ver = topo_mod.verify_topology(cand, features)
            if ver["passed"]:
                topology, verification = cand, ver
                source = "optimal designer (fallback: the trained model's designs did not pass the checks)"
        except Exception as e:  # noqa: BLE001
            errors.append(f"optimal fallback failed: {e}")
    if topology is None:
        topology = topo_mod.rule_design(features)
        verification = topo_mod.verify_topology(topology, features)
        if designer not in ("rules", "optimal"):
            source = "rule-based designer (the trained model's designs did not pass the checks)"
    topo_mod.attach_latlon(topology, features)
    return {
        "topology": topology,
        "features": model_in,
        "verification": verification,
        "source": source,
        "retries": retries,
        "designer": designer,
        "errors": errors,
        "tidy": tidy_notes,
        "gaps": gap_notes,
        "deferred": features.get("deferred_areas") or {"count": 0, "points": 0, "ids": []},
    }


def generate_report(zones: list[dict], placement: dict, mock: bool | None = None) -> dict:
    cfg = get_config()
    max_retries = int((cfg.get("llm") or {}).get("max_retries", 2))
    if mock is None:
        mock = (cfg.get("llm") or {}).get("mode", "mock") == "mock"

    design = design_topology(zones, placement)
    topology = design["topology"]
    summary = build_summary(zones, placement)
    report = None
    source = "rule-based template"
    retries = 0
    verification = None
    feedback = None
    llm_error = None

    if not mock and report_provider() != "template":
        lean_topo = {k: topology.get(k) for k in ("routing", "nodes", "links", "vlans", "actions", "notes")}
        for attempt in range(max_retries + 1):
            try:
                cand, label = ask_report_llm(REPORT_SYSTEM, build_prompt(summary, feedback, lean_topo))
            except Exception as e:
                llm_error = str(e)
                break
            if cand is None:
                break
            cand["diagram_mermaid"] = topo_mod.to_mermaid(topology)
            ver = verify_report(cand, summary, placement, zones)
            report, source, verification = cand, label, ver
            if ver["passed"]:
                retries = attempt
                break
            retries = attempt + 1
            feedback = "\n".join(f"- {c['name']}: {c['detail']}" for c in ver["checks"] if not c["ok"])
        if verification is not None and not verification["passed"]:
            report = None  # never show a report the checker rejected

    if report is None:
        report = make_report(summary, zones, topology)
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
    # Merge topology checks into the verification shown to the user
    all_checks = list(verification["checks"]) + [
        {**c, "name": "topology: " + c["name"]} for c in design["verification"]["checks"]
    ]
    return {
        "summary": summary,
        "report": report,
        "topology": design,
        "verification": {"passed": all(c["ok"] for c in all_checks), "checks": all_checks},
        "source": source,
        "retries": retries,
        "routing_scheme": scheme,
        "mock": mock or source == "rule-based template",
        "llm_error": llm_error,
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
