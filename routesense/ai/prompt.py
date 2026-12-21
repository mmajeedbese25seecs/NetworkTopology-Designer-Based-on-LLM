"""Prompt for the LLM. It must answer in strict JSON using only the given data."""
import json

SYSTEM = (
    "You are a wireless network planning assistant. You receive a JSON summary of "
    "a Wi-Fi survey. Use ONLY the points, numbers and router ids in that summary. "
    "Never invent coordinates, point names or measurements. Reply with JSON only."
)

FORMAT = {
    "summary": "2-3 sentences",
    "problems": [{"point": "name from the summary", "issue": "...", "cause": "..."}],
    "solutions": [{"points": ["names"], "router": "R1 or null", "action": "..."}],
    "routing_design": "one sentence: flat+static / VLANs / OSPF, based on area size",
    "diagram_mermaid": "a Mermaid 'graph TD' showing Internet, gateway, core switch, "
                       "existing APs and every proposed router id",
}


def build_prompt(summary, feedback=None):
    p = "Survey summary:\n" + json.dumps(summary, indent=1) + \
        "\n\nReturn JSON in exactly this shape:\n" + json.dumps(FORMAT, indent=1)
    if feedback:
        p += "\n\nYour previous answer failed these checks, fix them:\n" + feedback
    return p
