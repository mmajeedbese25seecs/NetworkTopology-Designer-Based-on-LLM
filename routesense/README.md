# RouteSense

Wi-Fi survey and LLM network topology designer (EE-353 Computer Networks).

Walk an area with a laptop. RouteSense measures the network by itself at a fixed
interval and whenever you move, paints the path red wherever the internet drops,
classifies every spot, and designs a network topology (new, added and moved access
points, channels, backhaul, VLANs and the routing scheme) that code then verifies.

## Setup
```
cd routesense
python -m venv venv
venv\Scripts\activate            # Windows  (Linux/Mac: source venv/bin/activate)
pip install -r requirements.txt
```

## Run
```
uvicorn backend.main:app --port 8000
```
Open http://localhost:8000 on the laptop that walks the survey.

## A survey
1. On **Live survey**, pick **This laptop's Wi-Fi** (or **Simulated walk** for a demo) and press **Start survey**.
2. Allow location access and walk. Nothing else to do:
   * every `survey.interval_s` seconds, or after `survey.min_move_m` metres, a full sample is taken:
     RSSI, band, channel, radio standard, link rate, download, upload, gateway and internet latency,
     jitter, packet loss, DNS time, nearby APs, estimated users on the AP and congestion;
   * every couple of seconds a reachability check extends the path; when it fails the path turns red,
     cheap offline samples mark the dead zone and record why (out of range, gateway down, uplink down, DNS);
   * when the connection returns a full sample is taken immediately.
3. Press **Stop**. Open **Results map**, **Topology** and **AI report**.

Indoors without GPS, tap the map to show where you are; measuring continues meanwhile.

## What runs where
| Folder | Contents |
|---|---|
| `agent/measure.py` | OS Wi-Fi scan, ping, jitter, DNS, download and upload tests, load estimate |
| `agent/simulator.py` | simulated campus walk used for demos and tests |
| `backend/autosurvey.py` | automatic survey engine (schedule, offline tracing, point naming, foot traffic) |
| `backend/main.py` | REST API, WebSocket stream, exports |
| `analysis/` | zone classifier, IDW heatmaps, path-loss fit, router placement |
| `ai/topology.py` | topology contract, rule-based expert designer, topology verifier |
| `ai/model_client.py` | trained topology model (Ollama or OpenAI-compatible) and Gemini/Claude report writer |
| `frontend/` | dashboard |

## Models
* **Topology designer** (`config.yaml` → `topology.designer`): `rules` until our fine-tuned model is
  trained, then `ollama` or `openai` to serve it. A design that fails verification is sent back with the
  failed checks, and the rule-based designer is the fallback.
* **Report writer** (`report.provider: auto`): Gemini when `GEMINI_API_KEY` is set, Claude when
  `ANTHROPIC_API_KEY` is set, otherwise the offline template.

## CLI
```
python ai/run_report.py --demo     # report from the sample CSVs
python -m pytest -q
```
