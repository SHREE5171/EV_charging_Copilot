"""Stage 3: route-completion feasibility (Condense custom transform, stateful join).

vehicle-state + dispatch -> vehicle-risk
Answers, for every vehicle on every update: can it finish its route on the charge it has?
"""
from __future__ import annotations

from typing import Iterable

from .bus import Out

RESERVE = 0.9                 # plan with 10% of the energy held back ...
PACK_RESERVE_PCT = 8.0        # ... and never plan to arrive below 8% of the pack
HEAT_PENALTY = 1.08           # heat-stressed packs: expect 8% more Wh/km ahead
OK_MARGIN_KM = 5.0
LOW_SOC, CRIT_SOC = 20.0, 8.0


def assess(state: dict, km_left: float) -> dict:
    wh = state["wh_per_km_ewma"] * (HEAT_PENALTY if state.get("heat_flag") else 1.0)
    usable = max(0.0, state["energy_left_kwh"] - PACK_RESERVE_PCT / 100 * state.get("battery_kwh", 8.0))
    rng = usable * 1000 / wh * RESERVE
    margin = rng - km_left
    soc = state["soc_pct"]
    if margin < 0 or soc < CRIT_SOC:
        risk = "CRITICAL"
    elif margin < OK_MARGIN_KM or soc < LOW_SOC:
        risk = "AT_RISK"
    else:
        risk = "OK"
    why = f"range {rng:.0f} km vs {km_left:.0f} km left"
    if state.get("heat_flag"):
        why += f", pack {state['pack_temp_c']:.0f}°C (heat)"
    if soc < LOW_SOC:
        why += f", SoC {soc:.0f}%"
    return {"predicted_range_km": round(rng, 1), "km_remaining": round(km_left, 1),
            "margin_km": round(margin, 1), "risk": risk, "reason": why}


class RangeCheck:
    name = "range-check"
    inputs = ["dispatch", "vehicle-state"]

    def __init__(self) -> None:
        self.dispatch: dict[str, dict] = {}

    def handle(self, topic: str, msg: dict) -> Iterable[Out]:
        vid = msg["vehicle_id"]
        if topic == "dispatch":
            self.dispatch[vid] = msg
            return []
        d = self.dispatch.get(vid)
        if d is None:
            return []  # wait until we know the route
        km_left = max(0.0, d["km_remaining"] - max(0.0, msg["odometer_km"] - d["odometer_km"]))
        out = {
            "vehicle_id": vid, "fleet": msg["fleet"], "ts": msg["ts"], "state": msg["state"],
            "lat": msg["lat"], "lon": msg["lon"], "soc_pct": msg["soc_pct"],
            "battery_kwh": msg["battery_kwh"], "energy_left_kwh": msg["energy_left_kwh"],
            "wh_per_km_ewma": msg["wh_per_km_ewma"], "heat_flag": msg["heat_flag"],
            "pack_temp_c": msg["pack_temp_c"], "home_hub": d["home_hub"],
            "stops_remaining": d["stops_remaining"], "charger_id": msg.get("charger_id"),
            "next_lat": d.get("next_lat"), "next_lon": d.get("next_lon"),
        } | assess(msg, km_left)
        return [("vehicle-risk", vid, out)]


def main() -> None:
    from .bus import run_processor

    run_processor(RangeCheck())
