"""Model backends.

Topology designer  (config `topology.designer`)
  rules    built-in expert designer, no model needed (default until training)
  ollama   our fine-tuned model served by Ollama   (topology.ollama_url, topology.model)
  openai   any OpenAI-compatible server, e.g. vLLM or llama.cpp (topology.endpoint_url)

Report writer  (config `report.provider`)
  auto     Gemini if GEMINI_API_KEY is set, else Claude if ANTHROPIC_API_KEY, else template
  gemini | anthropic | template
"""
from __future__ import annotations

import json
import os
import re

import requests

from backend.config import get_config

TOPOLOGY_SYSTEM = (
    "You are RouteSense-Topology, a wireless network designer. You receive a JSON "
    "site survey summary in local metres. Design the network topology. Reply with "
    "one JSON object only, using the keys routing, nodes, links, vlans, actions, notes."
)


def _json_from(text: str):
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def topology_prompt(features: dict, feedback: str | None = None) -> str:
    p = json.dumps(features, separators=(",", ":"))
    if feedback:
        p += "\n\nYour previous design failed these checks, fix them:\n" + feedback
    return p


def ask_topology_model(features: dict, feedback: str | None = None, temperature: float = 0.0) -> dict | None:
    cfg = get_config().get("topology") or {}
    designer = cfg.get("designer", "rules")
    timeout = float(cfg.get("timeout_s", 120))
    prompt = topology_prompt(features, feedback)
    if designer == "ollama":
        url = cfg.get("ollama_url", "http://localhost:11434").rstrip("/") + "/api/chat"
        r = requests.post(url, timeout=timeout, json={
            "model": cfg.get("model", "routesense-topology"),
            "stream": False, "format": "json",
            "options": {"temperature": temperature, "num_ctx": 6144, "num_predict": 4000},
            "messages": [{"role": "system", "content": TOPOLOGY_SYSTEM},
                         {"role": "user", "content": prompt}],
        })
        r.raise_for_status()
        return _json_from(r.json().get("message", {}).get("content", ""))
    if designer == "openai":
        url = cfg.get("endpoint_url", "").rstrip("/") + "/v1/chat/completions"
        headers = {}
        if os.environ.get("ROUTESENSE_TOPOLOGY_KEY"):
            headers["Authorization"] = "Bearer " + os.environ["ROUTESENSE_TOPOLOGY_KEY"]
        r = requests.post(url, timeout=timeout, headers=headers, json={
            "model": cfg.get("model", "routesense-topology"), "temperature": temperature,
            "messages": [{"role": "system", "content": TOPOLOGY_SYSTEM},
                         {"role": "user", "content": prompt}],
        })
        r.raise_for_status()
        return _json_from(r.json()["choices"][0]["message"]["content"])
    return None


# ------------------------------------------------------------------ report
def report_provider() -> str:
    p = (get_config().get("report") or {}).get("provider", "auto")
    if p == "auto":
        if os.environ.get("GEMINI_API_KEY"):
            return "gemini"
        if os.environ.get("ANTHROPIC_API_KEY"):
            return "anthropic"
        return "template"
    return p


def ask_report_llm(system: str, prompt: str) -> tuple[dict | None, str]:
    provider = report_provider()
    cfg = get_config().get("report") or {}
    if provider == "gemini":
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            return None, "template"
        model = cfg.get("gemini_model", "gemini-2.5-flash")
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": key, "content-type": "application/json"}, timeout=90,
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
            },
        )
        r.raise_for_status()
        parts = r.json()["candidates"][0]["content"]["parts"]
        return _json_from("".join(p.get("text", "") for p in parts)), f"Gemini ({model})"
    if provider == "anthropic":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            return None, "template"
        model = os.environ.get("ROUTESENSE_MODEL", cfg.get("anthropic_model", "claude-sonnet-5-5"))
        r = requests.post(
            "https://api.anthropic.com/v1/messages", timeout=90,
            headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": model, "max_tokens": 3000, "system": system,
                  "messages": [{"role": "user", "content": prompt}]},
        )
        r.raise_for_status()
        text = "".join(b.get("text", "") for b in r.json()["content"])
        return _json_from(text), f"Claude ({model})"
    return None, "template"
