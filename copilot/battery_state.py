"""Stage 2: per-vehicle battery state (Condense custom transform, stateful).

telemetry -> vehicle-state
Learns each vehicle's real consumption (Wh/km) from the stream instead of trusting a
datasheet number, and flags heat stress early.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from . import world
from .bus import Out
from .geo import parse_iso

EWMA_ALPHA = 0.25
MIN_KM_FOR_SAMPLE = 0.2
HEAT_ABS_C = 45.0
HEAT_RISE_C_PER_MIN = 1.0


@dataclass
class _VState:
    ts: float
    odo: float
    soc: float
    temp: float
    wh_per_km: float = world.BASE_WH_PER_KM
    acc_km: float = 0.0
    acc_soc_drop: float = 0.0
    soc_rate: float = 0.0     # % per minute, positive = draining
    temp_rate: float = 0.0    # degC per minute


class BatteryState:
    name = "battery-state"
    inputs = ["telemetry"]

    def __init__(self) -> None:
        self.v: dict[str, _VState] = {}

    def handle(self, topic: str, t: dict) -> Iterable[Out]:
        vid = t["vehicle_id"]
        now = parse_iso(t["ts"]).timestamp()
        s = self.v.get(vid)
        if s is None:
            s = self.v[vid] = _VState(now, t["odometer_km"], t["soc_pct"], t["pack_temp_c"])
        else:
            dt_min = max((now - s.ts) / 60, 1e-6)
            d_km = max(0.0, t["odometer_km"] - s.odo)
            d_soc = s.soc - t["soc_pct"]
            if t["state"] not in ("charging",) and d_soc >= 0:
                s.acc_km += d_km
                s.acc_soc_drop += d_soc
                if s.acc_km >= MIN_KM_FOR_SAMPLE:
                    sample = s.acc_soc_drop / 100 * t["battery_kwh"] * 1000 / s.acc_km
                    if 20 < sample < 250:  # discard physically implausible samples
                        s.wh_per_km = (1 - EWMA_ALPHA) * s.wh_per_km + EWMA_ALPHA * sample
                    s.acc_km = s.acc_soc_drop = 0.0
            s.soc_rate = 0.7 * s.soc_rate + 0.3 * (d_soc / dt_min)
            s.temp_rate = 0.7 * s.temp_rate + 0.3 * ((t["pack_temp_c"] - s.temp) / dt_min)
            s.ts, s.odo, s.soc, s.temp = now, t["odometer_km"], t["soc_pct"], t["pack_temp_c"]

        heat = t["pack_temp_c"] >= HEAT_ABS_C or s.temp_rate >= HEAT_RISE_C_PER_MIN
        out = {
            "vehicle_id": vid, "fleet": t["fleet"], "ts": t["ts"],
            "soc_pct": t["soc_pct"], "battery_kwh": t["battery_kwh"],
            "energy_left_kwh": round(t["soc_pct"] / 100 * t["battery_kwh"], 3),
            "wh_per_km_ewma": round(s.wh_per_km, 1),
            "soc_drop_pct_per_min": round(s.soc_rate, 3),
            "pack_temp_c": t["pack_temp_c"], "pack_temp_rise_c_per_min": round(s.temp_rate, 3),
            "ambient_temp_c": t.get("ambient_temp_c"), "heat_flag": heat,
            "lat": t["lat"], "lon": t["lon"], "speed_kmph": t["speed_kmph"],
            "odometer_km": t["odometer_km"], "state": t["state"], "charger_id": t.get("charger_id"),
        }
        return [("vehicle-state", vid, out)]


def main() -> None:
    from .bus import run_processor

    run_processor(BatteryState())
