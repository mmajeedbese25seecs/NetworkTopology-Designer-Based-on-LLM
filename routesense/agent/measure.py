"""Wi-Fi measurement on the laptop that runs the RouteSense server.

Everything here is client side: the OS Wi-Fi scan, ICMP pings, an HTTP
download/upload test and a DNS lookup. No admin access to the network is
needed and no traffic from other users is captured.
"""
from __future__ import annotations

import math
import platform
import re
import socket
import statistics
import subprocess
import time
import uuid
from datetime import datetime

import requests

DOWN_URL = "https://speed.cloudflare.com/__down?bytes={n}"
UP_URL = "https://speed.cloudflare.com/__up"
EXTERNAL_HOST = "1.1.1.1"
IS_WIN = platform.system() == "Windows"
_NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW


def run(cmd, timeout=25):
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            shell=isinstance(cmd, str), creationflags=_NO_WINDOW,
            encoding="utf-8", errors="replace",
        ).stdout
    except Exception:
        return ""


def _pct_to_dbm(pct):
    return round(pct / 2 - 100) if pct is not None else None


def _band_from_channel(ch):
    try:
        c = int(ch)
    except (TypeError, ValueError):
        return ""
    if c <= 14:
        return "2.4 GHz"
    if c <= 177:
        return "5 GHz"
    return "6 GHz"


# ---------------------------------------------------------------- Wi-Fi link
def wifi_windows():
    out = run(["netsh", "wlan", "show", "interfaces"])

    def g(name):
        m = re.search(r"^\s*" + name + r"\s*:\s*(.+)$", out, re.M | re.I)
        return m.group(1).strip() if m else ""

    if not g("SSID") or re.search(r"State\s*:\s*disconnected", out, re.I):
        return {}
    pct = re.sub(r"\D", "", g("Signal"))
    pct = int(pct) if pct else None
    rssi = g("Rssi")
    try:
        rssi = int(rssi)
    except ValueError:
        rssi = _pct_to_dbm(pct)
    return {
        "ssid": g("SSID"), "bssid": g("AP BSSID") or g("BSSID"),
        "signal_pct": pct, "rssi_dbm": rssi,
        "channel": g("Channel"), "band": g("Band") or _band_from_channel(g("Channel")),
        "radio_type": g("Radio type"),
        "rate_mbps": g(r"Receive rate \(Mbps\)"),
        "tx_rate_mbps": g(r"Transmit rate \(Mbps\)"),
    }


def wifi_linux():
    out = run(["nmcli", "-t", "-f", "ACTIVE,SSID,BSSID,CHAN,FREQ,RATE,SIGNAL", "dev", "wifi"])
    for line in out.splitlines():
        parts = re.split(r"(?<!\\):", line)
        if parts and parts[0] == "yes" and len(parts) >= 7:
            pct = int(parts[6]) if parts[6].isdigit() else None
            return {
                "ssid": parts[1], "bssid": parts[2].replace("\\:", ":"),
                "signal_pct": pct, "rssi_dbm": _pct_to_dbm(pct),
                "channel": parts[3], "band": _band_from_channel(parts[3]),
                "radio_type": "",
                "rate_mbps": re.sub(r"[^\d.]", "", parts[5]),
                "tx_rate_mbps": "",
            }
    return {}


def get_wifi():
    system = platform.system()
    if system == "Windows":
        return wifi_windows() or {}
    if system == "Linux":
        return wifi_linux() or {}
    return {}


def scan_networks():
    """Nearby access points seen in the OS Wi-Fi scan (beacons only)."""
    aps = []
    if IS_WIN:
        out = run(["netsh", "wlan", "show", "networks", "mode=bssid"])
        ssid = ""
        cur = None
        for line in out.splitlines():
            m = re.match(r"^SSID \d+\s*:\s*(.*)$", line.strip())
            if m:
                ssid = m.group(1).strip()
                continue
            m = re.match(r"^BSSID \d+\s*:\s*(.+)$", line.strip())
            if m:
                cur = {"ssid": ssid, "bssid": m.group(1).strip()}
                aps.append(cur)
                continue
            if cur is None:
                continue
            k, _, v = line.strip().partition(":")
            k, v = k.strip().lower(), v.strip()
            if k == "signal":
                d = re.sub(r"\D", "", v)
                cur["signal_pct"] = int(d) if d else None
            elif k == "channel":
                cur["channel"] = v
            elif k == "band":
                cur["band"] = v
            elif k == "radio type":
                cur["radio_type"] = v
    elif platform.system() == "Linux":
        out = run(["nmcli", "-t", "-f", "SSID,BSSID,CHAN,SIGNAL", "dev", "wifi", "list"])
        for line in out.splitlines():
            p = re.split(r"(?<!\\):", line)
            if len(p) >= 4:
                aps.append({
                    "ssid": p[0], "bssid": p[1].replace("\\:", ":"),
                    "channel": p[2], "band": _band_from_channel(p[2]),
                    "signal_pct": int(p[3]) if p[3].isdigit() else None,
                })
    for a in aps:
        a["rssi_dbm"] = _pct_to_dbm(a.get("signal_pct"))
        a.setdefault("band", _band_from_channel(a.get("channel")))
    return aps


# ---------------------------------------------------------------- probes
def gateway():
    if IS_WIN:
        m = re.search(r"Default Gateway[ .]*:\s*(\d+\.\d+\.\d+\.\d+)", run("ipconfig"))
    else:
        m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", run(["ip", "route", "show", "default"]))
    return m.group(1) if m else None


def ping(host, count=5):
    """Returns (avg_ms, loss_pct, jitter_ms). Jitter = mean |RTT[i] - RTT[i-1]|."""
    if not host:
        return None, None, None
    if IS_WIN:
        cmd = ["ping", "-n", str(count), "-w", "1000", host]
    else:
        cmd = ["ping", "-c", str(count), "-W", "1", host]
    out = run(cmd, timeout=count * 2 + 5)
    times = [float(t) for t in re.findall(r"time[=<]\s*([\d.]+)\s*ms", out)]
    loss = re.search(r"(\d+(?:\.\d+)?)%\s*(?:packet\s*)?loss", out)
    loss_pct = float(loss.group(1)) if loss else (100.0 if not times else 0.0)
    if not times:
        return None, loss_pct, None
    jitter = (
        statistics.mean(abs(a - b) for a, b in zip(times[1:], times[:-1]))
        if len(times) > 1 else 0.0
    )
    return round(statistics.mean(times), 1), loss_pct, round(jitter, 1)


def quick_online(timeout=2.0) -> bool:
    """Fast reachability check: a TCP handshake to a public resolver."""
    for host, port in ((EXTERNAL_HOST, 443), ("8.8.8.8", 53)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def dns_ms(timeout=3.0):
    """Time a lookup the resolver cannot have cached (random label)."""
    name = f"rs-{uuid.uuid4().hex[:10]}.example.com"
    old = socket.getdefaulttimeout()
    socket.setdefaulttimeout(timeout)
    t0 = time.perf_counter()
    try:
        socket.getaddrinfo(name, 80)
    except socket.gaierror:
        pass  # NXDOMAIN still measures a full resolution
    except Exception:
        return None
    finally:
        socket.setdefaulttimeout(old)
    ms = (time.perf_counter() - t0) * 1000
    return round(ms, 1) if ms < timeout * 1000 else None


def download_mbps(n_bytes=5_000_000, max_secs=12):
    try:
        t0, size = time.time(), 0
        with requests.get(DOWN_URL.format(n=n_bytes), stream=True, timeout=10) as r:
            for chunk in r.iter_content(65536):
                size += len(chunk)
                if time.time() - t0 > max_secs:
                    break
        secs = time.time() - t0
        return round(size * 8 / secs / 1e6, 2) if secs > 0 and size else 0.0
    except Exception:
        return 0.0


def upload_mbps(n_bytes=1_000_000):
    try:
        payload = b"0" * n_bytes
        t0 = time.time()
        requests.post(UP_URL, data=payload, timeout=15)
        secs = time.time() - t0
        return round(n_bytes * 8 / secs / 1e6, 2) if secs > 0 else 0.0
    except Exception:
        return 0.0


# ---------------------------------------------------------------- estimates
def estimate_load(dl, rx_rate, rssi, cochannel, online):
    """Estimated users sharing the AP and a 0..1 congestion score.

    Browsers and the OS do not expose the AP's station count, so we estimate it
    from airtime: the PHY rate tells us what the link could carry (about 60% of
    it after MAC overhead); the download we actually got is our share of it.
    Co-channel APs contend for the same airtime and add to the estimate.
    """
    if not online:
        return 0, 1.0
    try:
        rate = float(rx_rate) if rx_rate not in (None, "") else None
    except ValueError:
        rate = None
    if not rate or dl is None or dl <= 0:
        return None, None
    capacity = rate * 0.6
    share = max(0.01, min(1.0, dl / capacity))
    users = max(1, min(80, round(1 / share) + max(0, int(cochannel or 0) - 1)))
    congestion = 1 - share
    if rssi is not None and rssi < -72:
        # Weak signal lowers the PHY rate itself; do not blame users for it.
        congestion *= 0.6
    return users, round(max(0.0, min(1.0, congestion)), 3)


def traffic_level(users, aps_visible):
    """Hidden foot-traffic proxy used for dead-zone priority."""
    u = users or 0
    a = aps_visible or 0
    if u >= 12 or a >= 10:
        return "high"
    if u >= 4 or a >= 5:
        return "medium"
    return "low"


def offline_reason(wifi, gw_loss, ext_loss, dns):
    if not wifi.get("ssid"):
        return "Wi-Fi association lost: out of every access point's range"
    if gw_loss is None or gw_loss >= 100:
        return "Associated to the AP but the gateway does not answer (DHCP or AP uplink fault)"
    if ext_loss is None or ext_loss >= 100:
        return "Gateway answers but the internet does not (campus uplink or ISP outage)"
    if dns is None:
        return "Internet reachable by IP but DNS fails"
    return "Throughput close to zero (severe interference or captive portal)"


# ---------------------------------------------------------------- public API
def wifi_status() -> dict:
    system = platform.system()
    supported = system in ("Windows", "Linux")
    info = get_wifi() if supported else {}
    connected = bool(info.get("ssid"))
    message = None
    if not supported:
        message = f"This computer is running {system}. Real measuring works on Windows and Linux."
    elif not connected:
        message = "Wi-Fi is not connected. Join the network you want to survey."
    return {
        "os": system,
        "supported": supported,
        "wifi_connected": connected,
        "ssid": info.get("ssid") or None,
        "band": info.get("band") or None,
        "radio_type": info.get("radio_type") or None,
        "internet_reachable": quick_online() if connected else False,
        "message": message,
    }


def measure_sample(point, progress=None, download_bytes=5_000_000,
                   upload_bytes=1_000_000) -> dict:
    """One full sample of every factor in the proposal's measurement table."""
    def step(pct, msg):
        if progress:
            progress(pct, msg)

    system = platform.system()
    if system not in ("Windows", "Linux"):
        raise RuntimeError(
            f"This computer is running {system}. RouteSense can measure Wi-Fi on Windows and Linux only."
        )
    step(5, "Reading the Wi-Fi link")
    w = get_wifi()
    step(12, "Scanning nearby access points")
    aps = scan_networks()
    my_ch = str(w.get("channel") or "")
    cochannel = sum(1 for a in aps if str(a.get("channel")) == my_ch) if my_ch else 0
    step(25, "Pinging the gateway")
    gw_lat, gw_loss, gw_jit = ping(gateway(), count=4)
    step(40, "Pinging the internet")
    ex_lat, ex_loss, ex_jit = ping(EXTERNAL_HOST, count=6)
    step(52, "Timing DNS")
    dns = dns_ms()
    reachable = ex_loss is not None and ex_loss < 100
    dl = up = 0.0
    if reachable:
        step(60, "Measuring download speed")
        dl = download_mbps(download_bytes)
        step(85, "Measuring upload speed")
        up = upload_mbps(upload_bytes)
    online = int(bool(w.get("ssid")) and (dl > 0 or reachable))
    users, congestion = estimate_load(dl, w.get("rate_mbps"), w.get("rssi_dbm"), cochannel, online)
    step(100, "Sample complete")
    return {
        "time": datetime.now().isoformat(timespec="seconds"),
        "point": point,
        "ssid": w.get("ssid"), "bssid": w.get("bssid"),
        "rssi_dbm": w.get("rssi_dbm"), "signal_pct": w.get("signal_pct"),
        "channel": w.get("channel"), "band": w.get("band"),
        "radio_type": w.get("radio_type"),
        "rate_mbps": w.get("rate_mbps"),
        "gw_latency_ms": gw_lat, "gw_loss_pct": gw_loss,
        "ext_latency_ms": ex_lat, "ext_loss_pct": ex_loss,
        "jitter_ms": ex_jit if ex_jit is not None else gw_jit,
        "dns_ms": dns,
        "dl_mbps": dl, "ul_mbps": up, "online": online,
        "aps_visible": len(aps), "cochannel_aps": cochannel,
        "est_users": users, "congestion": congestion,
        "traffic": traffic_level(users, len(aps)),
        "offline_reason": None if online else offline_reason(w, gw_loss, ex_loss, dns),
    }


def offline_sample(point) -> dict:
    """Cheap sample taken while the connection is down (no speed test)."""
    w = get_wifi()
    gw_lat, gw_loss, _ = ping(gateway(), count=1)
    return {
        "time": datetime.now().isoformat(timespec="seconds"),
        "point": point,
        "ssid": w.get("ssid"), "bssid": w.get("bssid"),
        "rssi_dbm": w.get("rssi_dbm"), "signal_pct": w.get("signal_pct"),
        "channel": w.get("channel"), "band": w.get("band"),
        "radio_type": w.get("radio_type"), "rate_mbps": w.get("rate_mbps"),
        "gw_latency_ms": gw_lat, "gw_loss_pct": gw_loss,
        "ext_latency_ms": None, "ext_loss_pct": 100.0,
        "dl_mbps": 0.0, "ul_mbps": 0.0, "online": 0,
        "est_users": 0, "congestion": 1.0, "traffic": "low",
        "offline_reason": offline_reason(w, gw_loss, 100.0, None),
    }


def haversine_m(a, b):
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))
