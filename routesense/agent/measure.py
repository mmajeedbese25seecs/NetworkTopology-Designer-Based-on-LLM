"""Wi-Fi sample taken on the laptop that is running the RouteSense server."""
from __future__ import annotations

import platform
import re
import subprocess
import time
from datetime import datetime

import requests

SPEED_URL = "https://speed.cloudflare.com/__down?bytes=8000000"
EXTERNAL_HOST = "1.1.1.1"
IS_WIN = platform.system() == "Windows"


def run(cmd):
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=25,
            shell=isinstance(cmd, str),
        ).stdout
    except Exception:
        return ""


def wifi_windows():
    out = run(["netsh", "wlan", "show", "interfaces"])
    def g(name):
        m = re.search(r"^\s*" + name + r"\s*:\s*(.+)$", out, re.M | re.I)
        return m.group(1).strip() if m else ""
    pct = re.sub(r"\D", "", g("Signal"))
    pct = int(pct) if pct else None
    return {
        "ssid": g("SSID"), "bssid": g("BSSID"), "signal_pct": pct,
        "rssi_dbm": round(pct / 2 - 100) if pct is not None else None,
        "channel": g("Channel"), "band": g("Band"),
        "rate_mbps": g(r"Receive rate \(Mbps\)"),
    }


def wifi_linux():
    out = run(["nmcli", "-t", "-f", "ACTIVE,SSID,BSSID,CHAN,FREQ,RATE,SIGNAL", "dev", "wifi"])
    for line in out.splitlines():
        parts = re.split(r"(?<!\\):", line)
        if parts and parts[0] == "yes" and len(parts) >= 7:
            pct = int(parts[6]) if parts[6].isdigit() else None
            freq = re.sub(r"\D", "", parts[4])
            band = "5 GHz" if freq.startswith("5") else "2.4 GHz" if freq.startswith("2") else ""
            return {
                "ssid": parts[1], "bssid": parts[2].replace("\\:", ":"),
                "signal_pct": pct,
                "rssi_dbm": round(pct / 2 - 100) if pct is not None else None,
                "channel": parts[3], "band": band,
                "rate_mbps": re.sub(r"[^\d.]", "", parts[5]),
            }
    return {}


def get_wifi():
    system = platform.system()
    if system == "Windows":
        return wifi_windows() or {}
    if system == "Linux":
        return wifi_linux() or {}
    return {}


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
    avg = re.search(r"Average = (\d+)ms", out) if IS_WIN else re.search(r"= [\d.]+/([\d.]+)/", out)
    return (
        float(avg.group(1)) if avg else None,
        float(loss.group(1)) if loss else 100.0,
    )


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


def wifi_status() -> dict:
    system = platform.system()
    supported = system in ("Windows", "Linux")
    info = get_wifi() if supported else {}
    connected = bool(info.get("ssid"))
    message = None
    if not supported:
        message = f"This computer is running {system}. Measuring works on Windows and Linux."
    elif not connected:
        message = "Wi-Fi is not connected. Join the network you want to survey."
    reachable = False
    if connected:
        _, loss = ping(EXTERNAL_HOST, count=1)
        reachable = loss is not None and loss < 100
    return {
        "os": system,
        "supported": supported,
        "wifi_connected": connected,
        "ssid": info.get("ssid") or None,
        "internet_reachable": reachable,
        "message": message,
    }


def measure_sample(point, progress=None) -> dict:
    def step(pct, msg):
        if progress:
            progress(pct, msg)

    system = platform.system()
    if system not in ("Windows", "Linux"):
        raise RuntimeError(
            f"This computer is running {system}. RouteSense can measure Wi-Fi on Windows and Linux only."
        )
    step(8, "Checking Wi-Fi")
    w = get_wifi()
    if not w.get("ssid"):
        raise RuntimeError("Wi-Fi is not connected. Join a network, then measure this stop again.")
    step(25, "Reading signal strength")
    step(45, "Pinging the router")
    gw_lat, gw_loss = ping(gateway())
    step(65, "Pinging the internet")
    ex_lat, ex_loss = ping(EXTERNAL_HOST)
    step(80, "Measuring download speed")
    dl = download_mbps()
    online = int(dl > 0 or (ex_loss is not None and ex_loss < 100))
    step(100, "Sample complete")
    return {
        "time": datetime.now().isoformat(timespec="seconds"),
        "point": point,
        "ssid": w.get("ssid"), "bssid": w.get("bssid"),
        "rssi_dbm": w.get("rssi_dbm"), "signal_pct": w.get("signal_pct"),
        "channel": w.get("channel"), "band": w.get("band"),
        "rate_mbps": w.get("rate_mbps"),
        "gw_latency_ms": gw_lat, "gw_loss_pct": gw_loss,
        "ext_latency_ms": ex_lat, "ext_loss_pct": ex_loss,
        "dl_mbps": dl, "online": online,
    }
