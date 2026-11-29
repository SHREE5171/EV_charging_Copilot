"""Stage 5: route plans to alerts vs updates.

On Condense this is the PREBUILT Split transform with one rule: risk == "CRITICAL" -> max_alerts.
Everything else is dropped here (the gateway reads max_charge-plan directly). This module
mirrors that rule so the local run and tests behave the same, and can be deployed as a
custom transform if Split is unavailable.
"""
from __future__ import annotations

from typing import Iterable

from .bus import Out


class AlertRouter:
    name = "alert-router"
    inputs = ["charge-plan"]

    def handle(self, topic: str, plan: dict) -> Iterable[Out]:
        if plan.get("risk") != "CRITICAL":
            return []
        return [("alerts", plan["vehicle_id"], plan)]


def main() -> None:
    from .bus import run_processor

    run_processor(AlertRouter())
