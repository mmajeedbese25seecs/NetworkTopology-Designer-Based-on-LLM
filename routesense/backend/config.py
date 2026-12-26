"""Load and merge RouteSense thresholds from config.yaml."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"

_DEFAULTS: dict[str, Any] = {
    "survey": {
        "interval_s": 30,
        "min_move_m": 10,
        "tick_s": 2.0,
        "offline_record_m": 8,
        "download_bytes": 5000000,
        "upload_bytes": 1000000,
        "max_minutes": 180,
        "sim_interval_s": 4,
        "sim_tick_s": 0.6,
        "sim_step_m": 6.0,
        "sim_max_minutes": 6,
    },
    "topology": {
        "designer": "rules",
        "model": "routesense-topology",
        "ollama_url": "http://localhost:11434",
        "endpoint_url": "",
        "max_retries": 2,
        "timeout_s": 120,
    },
    "report": {
        "provider": "auto",
        "gemini_model": "gemini-2.5-flash",
    },
    "zones": {
        "weak_rssi_dbm": -70,
        "no_net_dl_mbps": 0.5,
        "poor_dl_mbps": 10,
        "high_latency_ms": 100,
        "gw_bad_latency_ms": 50,
    },
    "heatmap": {
        "grid_n": 42,
        "max_dist_m": 50.0,
        "power": 2.0,
        "pad_m": 30.0,
    },
    "placement": {
        "p0_dbm": -40.0,
        "path_loss_n": 3.0,
        "good_rssi_dbm": -70.0,
        "max_k": 5,
        "target_coverage": 0.9,
    },
    "congestion": {
        "crowded_users": 8,
        "normal_users": 2,
    },
    "llm": {
        "mode": "mock",
        "max_retries": 2,
    },
    "app": {
        "auto_seed_demo": False,
        "default_lat": 33.6428,
        "default_lon": 72.9935,
        "default_zoom": 17,
    },
}

_runtime: dict[str, Any] | None = None


def _deep_merge(base: dict, overlay: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (overlay or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _parse_yaml(text: str) -> dict:
    """Minimal YAML subset parser (dicts, scalars, comments). Avoids PyYAML dep."""
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(text) or {}
        return data if isinstance(data, dict) else {}
    except ImportError:
        pass

    root: dict[str, Any] = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if not val:
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _coerce(val)
    return root


def _coerce(val: str):
    low = val.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "none", "~"):
        return None
    try:
        if "." in val or "e" in low:
            return float(val)
        return int(val)
    except ValueError:
        if (val.startswith('"') and val.endswith('"')) or (
            val.startswith("'") and val.endswith("'")
        ):
            return val[1:-1]
        return val


def load_file() -> dict[str, Any]:
    if CONFIG_PATH.is_file():
        parsed = _parse_yaml(CONFIG_PATH.read_text(encoding="utf-8"))
        return _deep_merge(_DEFAULTS, parsed)
    return copy.deepcopy(_DEFAULTS)


def get_config() -> dict[str, Any]:
    global _runtime
    if _runtime is None:
        _runtime = load_file()
        env_mode = os.environ.get("ROUTESENSE_LLM_MODE")
        if env_mode:
            _runtime.setdefault("llm", {})["mode"] = env_mode
        env_designer = os.environ.get("ROUTESENSE_TOPOLOGY_DESIGNER")
        if env_designer:
            _runtime.setdefault("topology", {})["designer"] = env_designer
    return _runtime


def update_config(overlay: dict[str, Any]) -> dict[str, Any]:
    global _runtime
    current = get_config()
    _runtime = _deep_merge(current, overlay)
    return _runtime


def reset_config() -> dict[str, Any]:
    global _runtime
    _runtime = load_file()
    return _runtime


def zone_thresholds(overrides: dict | None = None) -> dict:
    cfg = get_config()["zones"]
    if overrides:
        return {**cfg, **{k: v for k, v in overrides.items() if v is not None}}
    return dict(cfg)


def heatmap_params(overrides: dict | None = None) -> dict:
    cfg = get_config()["heatmap"]
    if overrides:
        return {**cfg, **{k: v for k, v in overrides.items() if v is not None}}
    return dict(cfg)


def placement_params(overrides: dict | None = None) -> dict:
    cfg = get_config()["placement"]
    if overrides:
        return {**cfg, **{k: v for k, v in overrides.items() if v is not None}}
    return dict(cfg)
