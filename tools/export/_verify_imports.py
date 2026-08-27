"""Import-smoke for the public projection. Run with the koan venv python.

Adds the public source/src/mind to sys.path and tries to import the heavy
aggregator modules. Reports the first error per module. Exit 0 if all import.
"""

import importlib
import sys
import traceback
from pathlib import Path

# Resolved from this file, not a hard-coded drive path.
PUBLIC_MIND = Path(__file__).resolve().parents[2] / "source" / "src" / "mind"
sys.path.insert(0, str(PUBLIC_MIND))

MODULES = [
    "credentials",
    "resource_connector",
    "identity_bus",
    "route_memory",
    "graph_identity",
    "beta_feedback",
    "world_fact_policy",
    "gateway_policy",
    "product_scenario_packets",
    "product_scenarios",
    "email_connection_flow",
    "pii_utils",
    "tools",
    "tools.dispatcher",
    "reflections.modes",
    "reflections.engine",
    "gui_handlers",
    "gui_server",
    "api.consciousness",
    "mvp_runtime",
    "weak_llm_eval",
    "cli",
    "base_plugins.relay_connect",
    "base_plugins.web_fetch",
    "base_plugins.web_search",
    "base_plugins.web_browser",
]

failures = []
for name in MODULES:
    try:
        importlib.import_module(name)
        print(f"OK    {name}")
    except Exception as exc:  # noqa: BLE001
        first = traceback.format_exc().strip().splitlines()[-1]
        print(f"FAIL  {name}: {first}")
        failures.append((name, first))

print("\n--- summary ---")
print(f"{len(MODULES) - len(failures)}/{len(MODULES)} imported")
for name, err in failures:
    print(f"  {name}: {err}")

sys.exit(1 if failures else 0)
