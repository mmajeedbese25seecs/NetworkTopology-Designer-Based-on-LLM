import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Tests never depend on a local model being installed
os.environ.setdefault("ROUTESENSE_TOPOLOGY_DESIGNER", "rules")
