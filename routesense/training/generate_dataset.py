"""Build the topology fine-tuning dataset.

    python training/generate_dataset.py --n 2400 --out training/data

For every random site: simulate a walk -> classify zones -> place routers ->
build the model input -> design with the expert rules -> verify. Only designs
that pass every verification check and do not lower coverage are kept, so the
model only ever sees correct answers.

Output: train.jsonl / val.jsonl / test.jsonl in chat format
  {"messages": [{"role": "system"}, {"role": "user"}, {"role": "assistant"}]}
plus stats.json describing the mix.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from analysis.zones import classify_all, enrich_metrics  # noqa: E402
from ai import topology as T  # noqa: E402
from ai.model_client import TOPOLOGY_SYSTEM, topology_prompt  # noqa: E402
from backend.services import run_placement  # noqa: E402
from training.synth import make_survey  # noqa: E402

OUTPUT_KEYS = ("routing", "nodes", "links", "vlans", "actions", "notes")


def clean_output(topo: dict) -> dict:
    """Strip map-only fields so the model learns the design, not the decoration."""
    out = {k: topo.get(k) for k in OUTPUT_KEYS}
    nodes = []
    for n in out["nodes"]:
        m = {k: v for k, v in n.items() if k not in ("lat", "lon") and v is not None}
        if isinstance(m.get("moved_from"), dict):
            m["moved_from"] = {k: m["moved_from"][k] for k in ("x", "y")}
        if m.get("type") == "ap" and not m.get("serves"):
            m.pop("serves", None)
        nodes.append(m)
    out["nodes"] = nodes
    return out


def build_example(seed: int):
    readings, points, _ = make_survey(seed)
    zones = enrich_metrics(classify_all(readings, points))
    if len(zones) < 8:
        return None, "too few points"
    placement = run_placement(zones)
    f = T.build_features(zones, placement)
    topo = T.rule_design(f)
    mi = T.model_input(f)
    ver = T.verify_topology(topo, mi)
    if not ver["passed"]:
        return None, "failed: " + ",".join(c["name"] for c in ver["checks"] if not c["ok"])
    if (placement.get("coverage_after") or 0) < (placement.get("coverage_before") or 0):
        return None, "coverage drop"
    target = clean_output(topo)
    if not T.verify_topology(target, mi)["passed"]:
        return None, "cleaned target failed"
    ex = {"messages": [
        {"role": "system", "content": TOPOLOGY_SYSTEM},
        {"role": "user", "content": topology_prompt(mi)},
        {"role": "assistant", "content": json.dumps(target, separators=(",", ":"))},
    ]}
    meta = {
        "scheme": topo["routing"]["scheme"],
        "aps": Counter(n.get("status") for n in topo["nodes"] if n.get("type") == "ap"),
        "zones": Counter(z["zone"] for z in zones),
        "chars": sum(len(m["content"]) for m in ex["messages"]),
    }
    return ex, meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=2400, help="examples to keep")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "data"))
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--max-chars", type=int, default=9000, help="skip examples longer than this (~2.6k tokens)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    kept, rejects = [], Counter()
    schemes, ap_status, zone_mix, chars = Counter(), Counter(), Counter(), []
    seed = a.seed * 100_000
    t0 = time.time()
    while len(kept) < a.n:
        seed += 1
        ex, meta = build_example(seed)
        if ex is None:
            rejects[meta.split(":")[0]] += 1
            continue
        if meta["chars"] > a.max_chars:
            rejects["too long"] += 1
            continue
        kept.append(ex)
        schemes[meta["scheme"]] += 1
        ap_status.update(meta["aps"])
        zone_mix.update(meta["zones"])
        chars.append(meta["chars"])
        if len(kept) % 200 == 0:
            print(f"{len(kept)}/{a.n} kept  ({time.time() - t0:.0f}s, rejected {sum(rejects.values())})")

    random.Random(a.seed).shuffle(kept)
    n_val = max(50, a.n // 25)
    n_test = max(30, a.n // 40)
    splits = {"val": kept[:n_val], "test": kept[n_val:n_val + n_test], "train": kept[n_val + n_test:]}
    for name, rows in splits.items():
        with open(os.path.join(a.out, f"{name}.jsonl"), "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")
    chars.sort()
    stats = {
        "examples": {k: len(v) for k, v in splits.items()},
        "routing_schemes": dict(schemes),
        "ap_status": dict(ap_status),
        "zone_points": dict(zone_mix),
        "rejected": dict(rejects),
        "chars_median": chars[len(chars) // 2], "chars_p95": chars[int(len(chars) * 0.95)],
        "approx_tokens_median": chars[len(chars) // 2] // 3,
        "approx_tokens_total": sum(chars) // 3,
        "seconds": round(time.time() - t0),
    }
    with open(os.path.join(a.out, "stats.json"), "w") as f:
        json.dump(stats, f, indent=2)
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
