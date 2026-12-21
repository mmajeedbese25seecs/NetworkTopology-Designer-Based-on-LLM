"""Builds the full report:  python ai/run_report.py --demo     (simulated data)
                           python ai/run_report.py            (your real data)
Uses the LLM if ANTHROPIC_API_KEY is set, otherwise the rule-based template.
Writes docs/sample_report.json and docs/sample_report.md"""
import argparse, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from analysis.zones import load_csv, classify_all
from analysis.placement import plan
from ai.summary import build_summary
from ai.template_report import make_report
from ai.llm_client import ask_llm
from ai.verify import verify_report

DOCS = os.path.join(os.path.dirname(__file__), "..", "docs")


def run(demo=False):
    if demo:
        import csv
        root = os.path.join(os.path.dirname(__file__), "..", "samples")
        def _load(name):
            with open(os.path.join(root, name), newline="", encoding="utf-8") as f:
                return list(csv.DictReader(f))
        zones = classify_all(_load("demo_readings.csv"), _load("demo_points.csv"))
    else:
        zones = classify_all(load_csv("readings.csv"), load_csv("points.csv"))
    placement = plan(zones)
    summary = build_summary(zones, placement)
    report, source, feedback = None, "rule-based template", None
    for attempt in range(3):
        try:
            report = ask_llm(summary, feedback)
        except Exception as e:
            print("LLM call failed:", e); report = None
        if report is None:
            break
        source = "LLM"
        result = verify_report(report, summary, placement, zones)
        if result["passed"]:
            break
        feedback = "\n".join(f"- {c['name']}: {c['detail']}" for c in result["checks"] if not c["ok"])
        print(f"LLM attempt {attempt + 1} failed verification, retrying...")
    if report is None:
        report, source = make_report(summary, zones), "rule-based template"
    result = verify_report(report, summary, placement, zones)
    return zones, placement, summary, report, result, source


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()
    zones, placement, summary, report, result, source = run(a.demo)
    os.makedirs(DOCS, exist_ok=True)
    with open(os.path.join(DOCS, "sample_report.json"), "w") as f:
        json.dump({"source": source, "demo_data": a.demo, "report": report, "verification": result}, f, indent=2)
    md = [f"# Network plan ({'SIMULATED demo data' if a.demo else 'real survey'}; source: {source})", "",
          report["summary"], "", "## Problems"] + \
         [f"- **{p['point']}**: {p['issue']} ({p['cause']})" for p in report["problems"]] + \
         ["", "## Solutions"] + [f"- {', '.join(s['points'])}: {s['action']}" for s in report["solutions"]] + \
         ["", "## Routing design", report["routing_design"], "", "## Network diagram (Mermaid)",
          "```mermaid", report["diagram_mermaid"], "```", "", "## Verification"] + \
         [f"- {'PASS' if c['ok'] else 'FAIL'}: {c['name']} {c['detail']}" for c in result["checks"]]
    with open(os.path.join(DOCS, "sample_report.md"), "w") as f:
        f.write("\n".join(md))
    print("\n".join(md))
    print("\nSaved docs/sample_report.md and docs/sample_report.json")
