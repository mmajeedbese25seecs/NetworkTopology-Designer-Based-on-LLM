"""Pack what Colab needs into one zip.

    python training/make_bundle.py                                   # v1: data/ -> routesense_training_bundle.zip
    python training/make_bundle.py --data data_v2 --out routesense_training_bundle_v2.zip

routesense_training_bundle*.zip
  data/train.jsonl, val.jsonl, test.jsonl, stats.json
  rs/ai/topology.py, rs/analysis/geo.py   (the verifier used to score the model)
"""
import argparse
import os
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

ap = argparse.ArgumentParser()
ap.add_argument("--data", default="data", help="folder under training/ holding the jsonl files")
ap.add_argument("--out", default="routesense_training_bundle.zip", help="zip name under training/")
a = ap.parse_args()
OUT = os.path.join(HERE, a.out)

with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for name in ("train.jsonl", "val.jsonl", "test.jsonl", "stats.json"):
        z.write(os.path.join(HERE, a.data, name), f"data/{name}")
    z.write(os.path.join(ROOT, "ai", "topology.py"), "rs/ai/topology.py")
    z.write(os.path.join(ROOT, "analysis", "geo.py"), "rs/analysis/geo.py")
    z.writestr("rs/ai/__init__.py", "")
    z.writestr("rs/analysis/__init__.py", "")
print(f"Wrote {OUT} ({os.path.getsize(OUT) / 1e6:.1f} MB)")
