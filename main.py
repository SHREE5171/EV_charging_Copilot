"""Single entrypoint for every Condense app. Set the APP env var to choose the stage.

APP = simulator | validator | battery-state | range-check | charge-planner | alert-router | gateway
"""
import importlib
import logging
import sys

from copilot import config

APPS = {
    "simulator": "copilot.simulator",
    "validator": "copilot.validator",
    "battery-state": "copilot.battery_state",
    "range-check": "copilot.range_check",
    "charge-planner": "copilot.charge_planner",
    "alert-router": "copilot.alert_router",
    "gateway": "copilot.gateway",
}

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    app = (sys.argv[1] if len(sys.argv) > 1 else config.APP) or ""
    if app not in APPS:
        sys.exit(f"Set APP to one of: {', '.join(APPS)} (got {app!r})")
    importlib.import_module(APPS[app]).main()
