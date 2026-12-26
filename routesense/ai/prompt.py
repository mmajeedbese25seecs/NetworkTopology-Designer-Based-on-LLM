"""Prompt for the report writer (Gemini or Claude). Strict JSON, only given data."""
import json

SYSTEM = (
    "You are a wireless network planning assistant writing a site survey report. "
    "You receive a JSON summary of a Wi-Fi survey and the network topology that our "
    "topology model designed and code verified. Explain why each problem area is "
    "slow or dead, and what the topology does about it. Use ONLY the point names, "
    "area ids, AP ids and numbers in the input. Never invent coordinates, names or "
    "measurements. Reply with one JSON object only."
)

FORMAT = {
    "summary": "3 to 4 plain sentences for an IT manager",
    "zone_insights": {
        "red": "why the dead zones happen and how urgent they are",
        "yellow": "weak signal areas and the fix",
        "green_congested": "full bars but slow: why, and the capacity fix",
        "green_good": "what works and how to keep or improve it",
    },
    "problems": [{"points": ["point names"], "zone": "zone", "issue": "...", "cause": "..."}],
    "solutions": [{"points": ["point names"], "router": "AP id from the topology or null",
                   "action": "..."}],
    "routing_design": "one or two sentences on the routing scheme the topology uses",
}


def build_prompt(summary, feedback=None, topology=None):
    data = {"survey": summary}
    if topology is not None:
        data["topology"] = topology
    p = "Input:\n" + json.dumps(data, indent=1) + \
        "\n\nReturn JSON in exactly this shape:\n" + json.dumps(FORMAT, indent=1)
    if feedback:
        p += "\n\nYour previous answer failed these checks, fix them:\n" + feedback
    return p
