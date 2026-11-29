"""Stage 5: route plans to alerts vs updates.

On Condense this runs as the custom transform ev-alert-router (APP=alert-router) with one
rule: risk == "CRITICAL" -> max_alerts. Everything else is dropped here (the gateway reads
max_charge-plan directly). The same class runs in the local pipeline and tests.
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
