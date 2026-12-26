"""Build the v2 topology fine-tuning dataset.

    python training/generate_dataset_v2.py --n 2000 --campus 300 --out training/data_v2

Differences from v1 (generate_dataset.py):
  * Teacher is the OPTIMAL designer (greedy set cover + k-means + path-loss model,
    ai/optimizer.py) instead of the simple rule designer. Every design is still
    verified (all 9 checks) before it is kept.
  * Campus examples: random stretches of the NUST H-12 campus walk
    (data/nust_campus_survey.csv, simulated network values on real OSM geometry),
    with small RSSI / throughput / latency perturbations, so the model also sees
    the layout of a real campus instead of only random synthetic sites.
  * Longer examples allowed (default 11,500 chars, about 3.8k tokens): optimal
    designs place more APs, so they are longer.

Output: train.jsonl / val.jsonl / test.jsonl + stats.json in the same chat format as v1.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis.zones import classify_all, enrich_metrics  # noqa: E402
from ai import topology as T  # noqa: E402
from ai.model_client import TOPOLOGY_SYSTEM, topology_prompt  # noqa: E402
from ai.optimizer import optimal_design  # noqa: E402
from backend.services import run_placement  # noqa: E402
from training.generate_dataset import clean_output  # noqa: E402
from training.synth import make_survey  # noqa: E402

CAMPUS_CSV = os.path.join(ROOT, "data", "nust_campus_survey.csv")
INT_FIELDS = {"rssi_dbm", "signal_pct", "channel", "aps_visible", "cochannel_aps", "est_users", "online"}
FLOAT_FIELDS = {"lat", "lon", "rate_mbps", "gw_latency_ms", "gw_loss_pct", "ext_latency_ms", "ext_loss_pct",
                "dl_mbps", "ul_mbps", "jitter_ms", "dns_ms", "congestion"}


def load_campus() -> list[dict]:
    rows = []
    with open(CAMPUS_CSV, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            out = {}
            for k, v in r.items():
                if v is None or v == "":
                    out[k] = None
                elif k in INT_FIELDS:
                    out[k] = int(float(v))
                elif k in FLOAT_FIELDS:
                    out[k] = float(v)
                else:
                    out[k] = v
            rows.append(out)
    return rows


def campus_survey(rows: list[dict], rng: random.Random):
    """A random stretch of the campus walk with small measurement noise."""
    n = rng.randint(60, min(250, len(rows)))
    start = rng.randint(0, len(rows) - n)
    readings, points = [], []
    rssi_shift = rng.uniform(-4, 4)          # a different laptop / Wi-Fi card
    speed_k = rng.uniform(0.8, 1.2)          # a busier or quieter day
    for i, src in enumerate(rows[start:start + n], 1):
        r = dict(src)
        r["point"] = f"P-{i:03d}"
        if r.get("rssi_dbm") is not None:
            r["rssi_dbm"] = int(round(max(-95, min(-30, r["rssi_dbm"] + rssi_shift + rng.uniform(-2, 2)))))
            r["signal_pct"] = max(0, min(100, 2 * (r["rssi_dbm"] + 100)))
        for k in ("dl_mbps", "ul_mbps"):
            if r.get(k) is not None:
                r[k] = round(r[k] * speed_k * rng.uniform(0.9, 1.1), 2)
        for k in ("ext_latency_ms", "gw_latency_ms", "jitter_ms"):
            if r.get(k) is not None:
                r[k] = round(r[k] / speed_k * rng.uniform(0.9, 1.1), 1)
        r["traffic"] = r.get("traffic") or ""
        readings.append(r)
        points.append({"point": r["point"], "lat": r["lat"], "lon": r["lon"], "traffic": ""})
    return readings, points


def build_example(readings, points):
    zones = enrich_metrics(classify_all(readings, points))
    if len(zones) < 8:
        return None, "too few points"
    placement = run_placement(zones)
    f = T.build_features(zones, placement)
    try:
        topo = optimal_design(f, zones, None)
    except Exception as e:  # noqa: BLE001
        return None, f"optimal error: {type(e).__name__}"
    mi = T.model_input(f)
    if not T.verify_topology(topo, f)["passed"]:
        return None, "failed"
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
    ap.add_argument("--n", type=int, default=2000, help="synthetic examples to keep")
    ap.add_argument("--campus", type=int, default=300, help="NUST campus examples to keep")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "data_v2"))
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--max-chars", type=int, default=11500)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    stats = {"schemes": Counter(), "aps": Counter(), "zones": Counter(), "rejected": Counter()}
    chars = []
    t0 = time.time()

    def keep(ex, meta, bucket):
        if ex is None:
            stats["rejected"][meta.split(":")[0]] += 1
            return False
        if meta["chars"] > a.max_chars:
            stats["rejected"]["too long"] += 1
            return False
        bucket.append(ex)
        stats["schemes"][meta["scheme"]] += 1
        stats["aps"].update(meta["aps"])
        stats["zones"].update(meta["zones"])
        chars.append(meta["chars"])
        return True

    synth, campus = [], []
    seed = a.seed * 100_000          # different seed range from v1 (7 * 100_000)
    while len(synth) < a.n:
        seed += 1
        r, p, _ = make_survey(seed)
        if keep(*build_example(r, p), synth) and len(synth) % 200 == 0:
            print(f"synthetic {len(synth)}/{a.n}  ({time.time() - t0:.0f}s, rejected {sum(stats['rejected'].values())})",
                  flush=True)

    rows = load_campus()
    rng = random.Random(a.seed)
    tries = 0
    while len(campus) < a.campus and tries < a.campus * 5:
        tries += 1
        if keep(*build_example(*campus_survey(rows, rng)), campus) and len(campus) % 50 == 0:
            print(f"campus {len(campus)}/{a.campus}  ({time.time() - t0:.0f}s)", flush=True)

    rs = random.Random(a.seed)
    rs.shuffle(synth)
    rs.shuffle(campus)
    n_val, n_test = max(50, a.n // 25), max(30, a.n // 40)
    c_val, c_test = max(10, len(campus) // 20), max(10, len(campus) // 20)
    splits = {
        "val": synth[:n_val] + campus[:c_val],
        "test": synth[n_val:n_val + n_test] + campus[c_val:c_val + c_test],
        "train": synth[n_val + n_test:] + campus[c_val + c_test:],
    }
    rs.shuffle(splits["train"])
    for name, rows_ in splits.items():
        with open(os.path.join(a.out, f"{name}.jsonl"), "w", encoding="utf-8") as fh:
            for r in rows_:
                fh.write(json.dumps(r, separators=(",", ":")) + "\n")
    chars.sort()
    out = {
        "teacher": "optimal designer (ai/optimizer.py)",
        "examples": {k: len(v) for k, v in splits.items()},
        "sources": {"synthetic": len(synth), "nust_campus": len(campus)},
        "campus_in_test": c_test,
        "routing_schemes": dict(stats["schemes"]),
        "ap_status": dict(stats["aps"]),
        "zone_points": dict(stats["zones"]),
        "rejected": dict(stats["rejected"]),
        "chars_median": chars[len(chars) // 2], "chars_p95": chars[int(len(chars) * 0.95)],
        "approx_tokens_median": chars[len(chars) // 2] // 3,
        "seconds": round(time.time() - t0),
    }
    with open(os.path.join(a.out, "stats.json"), "w") as fh:
        json.dump(out, fh, indent=2)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
