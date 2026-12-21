"""Optional: asks a real LLM for the report. Needs ANTHROPIC_API_KEY in the environment.
Without a key, run_report.py falls back to the rule-based template."""
import json, os, re
import requests
from ai.prompt import SYSTEM, build_prompt

MODEL = os.environ.get("ROUTESENSE_MODEL", "claude-sonnet-5-5")


def ask_llm(summary, feedback=None):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=90,
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                               "content-type": "application/json"},
                      json={"model": MODEL, "max_tokens": 2000, "system": SYSTEM,
                            "messages": [{"role": "user", "content": build_prompt(summary, feedback)}]})
    r.raise_for_status()
    text = "".join(b.get("text", "") for b in r.json()["content"])
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else None
