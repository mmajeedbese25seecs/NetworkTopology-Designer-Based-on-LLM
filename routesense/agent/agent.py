"""Optional CLI. The normal way to survey is the browser at http://localhost:8000."""
import argparse
import csv
import os
import sys

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agent.measure import measure_sample

CSV_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "readings.csv")
FIELDS = ["time", "point", "ssid", "bssid", "rssi_dbm", "signal_pct", "channel",
          "band", "rate_mbps", "gw_latency_ms", "gw_loss_pct",
          "ext_latency_ms", "ext_loss_pct", "dl_mbps", "online"]


def save(row, server, survey_id):
    os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
    new = not os.path.exists(CSV_PATH)
    with open(CSV_PATH, "a", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        if new:
            wr.writeheader()
        wr.writerow(row)
    if not server:
        return
    if not survey_id:
        print("  (no --survey id; saved to CSV only, not attached to a survey)")
        return
    try:
        requests.post(server.rstrip("/") + "/readings",
                      json={**row, "survey_id": survey_id}, timeout=8)
    except Exception as e:
        print("  (server not reachable, saved to CSV only)", e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", help="e.g. http://localhost:8000")
    ap.add_argument("--survey", type=int, help="survey id from the browser")
    ap.add_argument("--point", help="take one sample and exit")
    a = ap.parse_args()
    if a.point:
        r = measure_sample(a.point)
        save(r, a.server, a.survey)
        print(r)
        return
    print("Type a survey point name and press Enter (q to quit).")
    while True:
        p = input("Point> ").strip()
        if p.lower() in ("q", "quit", ""):
            break
        print("  measuring...")
        r = measure_sample(p)
        save(r, a.server, a.survey)
        print(f"  RSSI {r['rssi_dbm']} dBm | {r['dl_mbps']} Mbps | online={r['online']}")


if __name__ == "__main__":
    main()
