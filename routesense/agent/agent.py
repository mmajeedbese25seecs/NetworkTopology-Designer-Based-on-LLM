"""RouteSense measurement agent.

Run at each survey stop:  python agent/agent.py
Type the stop name (e.g. Library-1F-A), press Enter, wait ~15 s. One row is
saved to data/readings.csv and (optionally) sent to the backend.
"""
import argparse, csv, os, platform, re, subprocess, sys, time
from datetime import datetime

import requests

CSV_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "readings.csv")
SPEED_URL = "https://speed.cloudflare.com/__down?bytes=8000000"
EXTERNAL_HOST = "1.1.1.1"
FIELDS = ["time", "point", "ssid", "bssid", "rssi_dbm", "signal_pct", "channel",
          "band", "rate_mbps", "gw_latency_ms", "gw_loss_pct",
          "ext_latency_ms", "ext_loss_pct", "dl_mbps", "online"]
IS_WIN = platform.system() == "Windows"


def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                              shell=isinstance(cmd, str)).stdout
    except Exception:
        return ""


# ---------- Wi-Fi link info ----------
def wifi_windows():
    out = run(["netsh", "wlan", "show", "interfaces"])
    def g(name):
        m = re.search(r"^\s*" + name + r"\s*:\s*(.+)$", out, re.M | re.I)
        return m.group(1).strip() if m else ""
    pct = re.sub(r"\D", "", g("Signal"))
    pct = int(pct) if pct else None
    return {"ssid": g("SSID"), "bssid": g("BSSID"), "signal_pct": pct,
            "rssi_dbm": round(pct / 2 - 100) if pct is not None else None,
            "channel": g("Channel"), "band": g("Band"),
            "rate_mbps": g(r"Receive rate \(Mbps\)")}


def wifi_linux():
    out = run(["nmcli", "-t", "-f", "ACTIVE,SSID,BSSID,CHAN,FREQ,RATE,SIGNAL",
               "dev", "wifi"])
    for line in out.splitlines():
        parts = re.split(r"(?<!\\):", line)
        if parts and parts[0] == "yes" and len(parts) >= 7:
            pct = int(parts[6]) if parts[6].isdigit() else None
            freq = re.sub(r"\D", "", parts[4])
            band = "5 GHz" if freq.startswith("5") else "2.4 GHz" if freq.startswith("2") else ""
            return {"ssid": parts[1], "bssid": parts[2].replace("\\:", ":"),
                    "signal_pct": pct,
                    "rssi_dbm": round(pct / 2 - 100) if pct is not None else None,
                    "channel": parts[3], "band": band,
                    "rate_mbps": re.sub(r"[^\d.]", "", parts[5])}
    return {}


def get_wifi():
    info = wifi_windows() if IS_WIN else wifi_linux()
    return info or {}


# ---------- ping / gateway ----------
def gateway():
    if IS_WIN:
        m = re.search(r"Default Gateway[ .]*:\s*(\d+\.\d+\.\d+\.\d+)", run("ipconfig"))
    else:
        m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", run(["ip", "route", "show", "default"]))
    return m.group(1) if m else None


def ping(host, count=5):
    if not host:
        return None, None
    cmd = ["ping", "-n" if IS_WIN else "-c", str(count), host]
    out = run(cmd)
    loss = re.search(r"(\d+(?:\.\d+)?)%\s*(?:packet\s*)?loss", out)
    avg = re.search(r"Average = (\d+)ms", out) if IS_WIN else \
        re.search(r"= [\d.]+/([\d.]+)/", out)
    return (float(avg.group(1)) if avg else None,
            float(loss.group(1)) if loss else 100.0)


# ---------- download speed ----------
def download_mbps():
    try:
        t0, size = time.time(), 0
        with requests.get(SPEED_URL, stream=True, timeout=20) as r:
            for chunk in r.iter_content(65536):
                size += len(chunk)
        secs = time.time() - t0
        return round(size * 8 / secs / 1e6, 2) if secs > 0 and size else 0.0
    except Exception:
        return 0.0


# ---------- one sample ----------
def sample(point):
    w = get_wifi()
    gw_lat, gw_loss = ping(gateway())
    ex_lat, ex_loss = ping(EXTERNAL_HOST)
    dl = download_mbps()
    online = int(dl > 0 or (ex_loss is not None and ex_loss < 100))
    row = {"time": datetime.now().isoformat(timespec="seconds"), "point": point,
           "ssid": w.get("ssid"), "bssid": w.get("bssid"),
           "rssi_dbm": w.get("rssi_dbm"), "signal_pct": w.get("signal_pct"),
           "channel": w.get("channel"), "band": w.get("band"),
           "rate_mbps": w.get("rate_mbps"),
           "gw_latency_ms": gw_lat, "gw_loss_pct": gw_loss,
           "ext_latency_ms": ex_lat, "ext_loss_pct": ex_loss,
           "dl_mbps": dl, "online": online}
    return row


def save(row, server):
    os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
    new = not os.path.exists(CSV_PATH)
    with open(CSV_PATH, "a", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            wr.writeheader()
        wr.writerow(row)
    if server:
        try:
            requests.post(server.rstrip("/") + "/readings", json=row, timeout=5)
        except Exception as e:
            print("  (server not reachable, saved to CSV only)", e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", help="e.g. http://localhost:8000")
    ap.add_argument("--point", help="take one sample and exit")
    a = ap.parse_args()
    if a.point:
        r = sample(a.point); save(r, a.server); print(r); return
    print("Type a survey point name and press Enter (q to quit).")
    while True:
        p = input("Point> ").strip()
        if p.lower() in ("q", "quit", ""):
            break
        print("  measuring...")
        r = sample(p); save(r, a.server)
        print(f"  RSSI {r['rssi_dbm']} dBm | ch {r['channel']} | "
              f"gw {r['gw_latency_ms']} ms | ext {r['ext_latency_ms']} ms | "
              f"{r['dl_mbps']} Mbps | online={r['online']}")


if __name__ == "__main__":
    main()
