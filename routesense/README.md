# RouteSense

Wi-Fi heatmapping and AI-assisted network planning (EE-353 Computer Networks).

The server runs on the laptop that walks the building. The browser only tells it where you are and when to measure. No CSV and no command-line survey are required.

## Setup
```
cd routesense
python -m venv .venv
.venv\Scripts\activate            # Windows  (Linux/Mac: source .venv/bin/activate)
pip install -r requirements.txt
```

## Run
The server must run on the laptop that will walk the survey. Windows and Linux can read Wi-Fi; the browser can be on that same machine.

```
uvicorn backend.main:app --reload
```

Open http://localhost:8000

## A survey, in five steps
1. Name the walk and press **Start a new survey**. The page checks that Wi-Fi is connected.
2. Click the map (or **Use my GPS**) to drop an “I am here” pin. Stops are named P-01, P-02, and you can rename them. Set Busy / Normal / Quiet.
3. Press **Measure here**. The laptop records signal, ping and download speed. The stop appears as a coloured dot.
4. Walk to the next spot and repeat. Delete or re-measure a stop if you need to.
5. Press **Finish survey**. The map, router planner and AI report open for this walk. Download readings.csv, points.csv, zones.csv, the PDF, or everything in one zip.

The app starts empty. Nothing is loaded until you start a survey. A simulated campus walk is available only from **Data & export → Load sample survey (SIMULATED)**.

## Optional CLI
```
python agent/agent.py --server http://localhost:8000 --survey 1 --point P-01
python tools/seed_demo.py          # writes samples/demo_*.csv
python ai/run_report.py --demo     # report from the sample CSVs
python -m pytest -v
```

## Optional: real LLM report
Set `ANTHROPIC_API_KEY` (and optionally `ROUTESENSE_MODEL`). Leave `llm.mode: mock` in `config.yaml` to always use the rule-based template, which needs no API key. If a real answer fails verification it is retried up to twice.
