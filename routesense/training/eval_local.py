"""Score the local model (Ollama) on unseen test sites.

    python training/eval_local.py --n 10

For every site it reports whether the raw model output passes all 9 checks, and whether it
passes after the same code tidy step the app runs (wiring fixes + channel colouring).
"""
import argparse
import json
import os
import re
import sys
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ai.model_client import TOPOLOGY_SYSTEM  # noqa: E402
from ai.topology import complete_design, repair_channels, repair_structure, verify_topology  # noqa: E402


def failed(v):
    return [c["name"] for c in v["checks"] if not c["ok"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--model", default="routesense-topology")
    ap.add_argument("--url", default="http://localhost:11434")
    ap.add_argument("--data", default=os.path.join(ROOT, "training", "data", "test.jsonl"))
    ap.add_argument("--save", default="", help="write the raw model answers to this jsonl file")
    a = ap.parse_args()

    tests = [json.loads(l) for l in open(a.data, encoding="utf-8")][: a.n]
    tot = {"json": 0, "raw": 0, "tidy": 0, "app": 0, "scheme": 0, "secs": 0.0}
    saved = open(a.save, "w", encoding="utf-8") if a.save else None
    for i, ex in enumerate(tests, 1):
        user = ex["messages"][1]["content"]
        f, ref = json.loads(user), json.loads(ex["messages"][2]["content"])
        t0 = time.time()
        r = requests.post(a.url.rstrip("/") + "/api/chat", timeout=900, json={
            "model": a.model, "stream": False,
            "options": {"temperature": 0, "num_ctx": 6144, "num_predict": 4000},
            "messages": [{"role": "system", "content": TOPOLOGY_SYSTEM}, {"role": "user", "content": user}]})
        secs = time.time() - t0
        tot["secs"] += secs
        if saved:
            saved.write(json.dumps({"site": i, "secs": round(secs), "answer": r.json()["message"]["content"]}) + "\n")
            saved.flush()
        try:
            topo = json.loads(re.search(r"\{.*\}", r.json()["message"]["content"], re.S).group(0))
        except Exception:
            print(f"{i:2}: not valid JSON ({secs:.0f}s)", flush=True)
            continue
        tot["json"] += 1
        raw = verify_topology(topo, f)
        tot["scheme"] += (topo.get("routing") or {}).get("scheme") == ref["routing"]["scheme"]
        # the same tidy steps the app runs (backend/services.py), in the same order
        fixes = repair_structure(topo)
        filled = complete_design(topo, f)
        nch = repair_channels(topo, f)
        tidy = verify_topology(topo, f)
        n_areas = len(f.get("problem_areas", []))
        gaps = [x for x in filled if x.startswith("area ")]
        app_ok = tidy["passed"] and len(gaps) <= max(1, n_areas // 3)
        tot["raw"] += raw["passed"]
        tot["tidy"] += tidy["passed"]
        tot["app"] += app_ok
        print(f"{i:2}: raw {'PASS' if raw['passed'] else 'FAIL ' + str(failed(raw))} | "
              f"after tidy ({len(fixes)} wiring, {nch} channel, "
              f"{len(gaps)}/{n_areas} areas filled) {'PASS' if tidy['passed'] else 'FAIL ' + str(failed(tidy))}"
              f" | app {'ACCEPTS' if app_ok else 'falls back'}  ({secs:.0f}s)", flush=True)
    n = len(tests)
    print(f"\nValid JSON {tot['json']}/{n} | raw model passes all checks {tot['raw']}/{n} | "
          f"after code tidy {tot['tidy']}/{n} | app accepts the model's design {tot['app']}/{n} | routing scheme correct {tot['scheme']}/{n} | "
          f"avg {tot['secs'] / max(n, 1):.0f}s per design")


if __name__ == "__main__":
    main()
