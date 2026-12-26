"""Score topology models exactly as the web app uses them.

    python training/eval_app.py --models routesense-topology routesense-topology-v2 --n 8

Each site is a fresh simulated survey neither model saw in training (seed range 9_000_000+).
Every site goes through backend.services._design_topology, the same function the
"Design network" button calls: model call, wiring / gap / channel repairs, the 9 checks,
one retry, and the rule-designer fallback. We also record whether the model's raw answer
passed the checks before any repair.
"""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis.zones import classify_all, enrich_metrics  # noqa: E402
from ai import topology as T  # noqa: E402
from backend import services  # noqa: E402
from backend.config import get_config  # noqa: E402
from training.synth import make_survey  # noqa: E402


def sites(n, seed0=9_000_000):
    out, seed = [], seed0
    while len(out) < n:
        seed += 1
        r, p, _ = make_survey(seed)
        z = enrich_metrics(classify_all(r, p))
        if len(z) < 8:
            continue
        out.append((seed, z, services.run_placement(z)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["routesense-topology", "routesense-topology-v2"])
    ap.add_argument("--n", type=int, default=8)
    a = ap.parse_args()

    cfg = get_config().setdefault("topology", {})
    cfg["designer"] = "ollama"
    real_ask = services.ask_topology_model
    raw_log = []

    def ask(model_in, **kw):  # record the raw answer's verdict, then hand it to the app unchanged
        cand = real_ask(model_in, **kw)
        if cand:
            import copy
            raw_log.append(T.verify_topology(copy.deepcopy(cand), model_in)["passed"])
        return cand

    services.ask_topology_model = ask
    data = sites(a.n)
    summary = {}
    for model in a.models:
        cfg["model"] = model
        acc = raw_first = 0
        secs = 0.0
        print(f"\n=== {model} ===", flush=True)
        for i, (seed, zones, placement) in enumerate(data, 1):
            raw_log.clear()
            t0 = time.time()
            res = services._design_topology(zones, placement)
            dt = time.time() - t0
            secs += dt
            ok = res["source"].startswith("trained model")
            acc += ok
            raw_first += bool(raw_log and raw_log[0])
            print(f"{i:2} (seed {seed}): {'MODEL DESIGN SHOWN' if ok else 'fell back to rules'}"
                  f" | retries {res['retries']} | repairs: {', '.join(res['tidy']) or 'none'}"
                  f"{' | ' + '; '.join(res['errors']) if res['errors'] else ''}  ({dt:.0f}s)", flush=True)
        n = len(data)
        summary[model] = (acc, raw_first, secs / n)
        print(f"--> {model}: app shows the model's design on {acc}/{n} sites | "
              f"raw first answer passes all checks {raw_first}/{n} | avg {secs / n:.0f}s per site", flush=True)
    print("\nSUMMARY")
    for m, (acc, raw, s) in summary.items():
        print(f"{m:28s} model design shown {acc}/{len(data)} | raw passes {raw}/{len(data)} | {s:.0f}s/site")


if __name__ == "__main__":
    main()
