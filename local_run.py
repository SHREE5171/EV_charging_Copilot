"""Run the whole pipeline on your laptop with no Kafka and no Condense.

  python local_run.py --fast            # simulate a full day as fast as possible, print KPIs
  python local_run.py --serve           # real-time run + gateway on http://localhost:8000
  python local_run.py --fast --scenario # same day with a charger fault + heatwave injected

The same processor classes run here as on Condense; only the bus is swapped.
"""
from __future__ import annotations

import argparse
import json
import logging
import threading
import time

from copilot import config
from copilot.alert_router import AlertRouter
from copilot.battery_state import BatteryState
from copilot.bus import InMemoryBus
from copilot.charge_planner import ChargePlanner
from copilot.range_check import RangeCheck
from copilot.simulator import FleetSim
from copilot.validator import Validator


def build(n: int, seed: int, day: int = 0) -> tuple[InMemoryBus, FleetSim]:
    bus = InMemoryBus()
    sim = FleetSim(n, seed, day)
    for p in (Validator(), BatteryState(), RangeCheck(), ChargePlanner(), AlertRouter(), sim):
        bus.add(p)
    # the simulator consumes charge-plan directly (closed loop), as on Condense
    return bus, sim


SCENARIO = {  # sim minute after 08:00 -> command
    150: {"cmd": "charger_fault", "target": "CH-HUB1-01"},
    155: {"cmd": "charger_fault", "target": "CH-HUB1-02"},
    300: {"cmd": "heatwave", "on": True},
}


def run_fast(n: int, seed: int, scenario: bool, dt: float = 60.0) -> dict:
    bus, sim = build(n, seed)
    minute = 0
    while not sim.finished:
        if scenario and minute in SCENARIO:
            bus.publish("scenario-cmds", None, SCENARIO[minute])
            bus.drain()
        bus.publish_many(sim.step(dt))
        bus.drain()
        minute += int(dt // 60)
    return {"copilot": sim.kpis("copilot"), "baseline": sim.kpis("baseline"), "topics": dict(bus.counts)}


def run_serve(n: int, seed: int) -> None:
    import uvicorn

    from copilot.gateway import GatewayState, create_app

    state = GatewayState()
    bus, sim = build(n, seed)
    from copilot.gateway import TOPICS
    for t in TOPICS:
        bus.tap(t, lambda m, t=t: state.ingest(t, m))
    lock = threading.Lock()

    def publish(cmd: dict) -> None:
        with lock:
            bus.publish("scenario-cmds", None, cmd)
            bus.drain()

    def loop() -> None:
        nonlocal sim
        while True:
            with lock:
                bus.publish_many(sim.step(config.SIM_TICK_S * config.SIM_SPEED))
                bus.drain()
                if sim.finished:
                    sim.day += 1
                    sim.reset()
            time.sleep(config.SIM_TICK_S)

    threading.Thread(target=loop, daemon=True).start()
    uvicorn.run(create_app(state, publish), host="0.0.0.0", port=config.PORT, log_level="warning")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--scenario", action="store_true")
    ap.add_argument("--vehicles", type=int, default=config.SIM_VEHICLES_PER_FLEET)
    ap.add_argument("--seed", type=int, default=config.SIM_SEED)
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    if a.serve:
        run_serve(a.vehicles, a.seed)
    else:
        print(json.dumps(run_fast(a.vehicles, a.seed, a.scenario), indent=2))
