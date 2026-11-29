"""Synthetic fleet + charger simulator (deployed as a Condense custom input connector).

Two identical fleets drive the same routes with the same random seeds:
  * fleet "copilot"  follows the charge plans the pipeline sends back (closed loop)
  * fleet "baseline" uses a naive rule: below 20% SoC, go to the home hub and charge to 80%
Each fleet has its own copy of every charger, so the fleets never compete and the
comparison is fair. Scenario commands (fault, heatwave, ...) hit both fleets equally.

All data is synthetic. Nothing here controls a real vehicle or charger.
"""
from __future__ import annotations

import logging
import math
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterable

from . import config, world
from .bus import Out
from .geo import IST, iso, road_km

log = logging.getLogger("copilot.simulator")

FLEETS = ("copilot", "baseline")
DAY_START_H, DAY_END_H = 8, 20
STOP_DWELL_S = 5 * 60
BASELINE_TRIGGER_SOC = 20.0
BASELINE_TARGET_SOC = 80.0
CHARGE_EFFICIENCY = 0.92


@dataclass
class Charger:
    spec: world.ChargerSpec
    fleet: str
    faulted: bool = False
    occupant: str | None = None
    queue: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.faulted:
            return "faulted"
        return "occupied" if self.occupant else "available"


@dataclass
class Vehicle:
    vid: str
    fleet: str
    home: str
    lat: float
    lon: float
    soc: float
    stops: list[tuple[float, float, datetime]]      # lat, lon, due time
    route_id: str
    odometer: float = 0.0
    pack_temp: float = 30.0
    speed: float = 0.0
    state: str = "driving"                           # driving|at_stop|to_charger|queued|charging|returning|done|stranded|waiting
    stop_idx: int = 0
    dwell_left: float = 0.0
    charger_id: str | None = None
    charge_target: float = BASELINE_TARGET_SOC
    plan_seen: bool = False
    after_route_charge: bool = False
    queued_since: datetime | None = None
    # KPI counters
    stops_done: int = 0
    stops_on_time: int = 0
    queue_s: float = 0.0
    sessions: int = 0
    cost_inr: float = 0.0
    km: float = 0.0

    def target(self) -> tuple[float, float] | None:
        if self.state in ("driving",) and self.stop_idx < len(self.stops):
            s = self.stops[self.stop_idx]
            return s[0], s[1]
        if self.state == "returning":
            return world.HUBS[self.home]
        return None


class FleetSim:
    name = "simulator"
    inputs = ["charge-plan", "scenario-cmds"]

    def __init__(self, n_per_fleet: int = 15, seed: int = 42, day: int = 0) -> None:
        self.n, self.seed, self.day = n_per_fleet, seed, day
        self.reset()

    # ------------------------------------------------------------------ setup
    def reset(self) -> None:
        self.now = datetime(2026, 11, 28, DAY_START_H, 0, tzinfo=IST)
        self.heatwave = False
        self.ticks = 0
        self.finished = False
        self.chargers: dict[str, dict[str, Charger]] = {
            f: {c.charger_id: Charger(c, f) for c in world.CHARGERS} for f in FLEETS
        }
        self.vehicles: dict[str, Vehicle] = {}
        self._pending: list[Out] = []
        rng_master = random.Random(self.seed + 1000 * self.day)
        self.rng = random.Random(self.seed * 7 + self.day)   # driving noise, deterministic per day
        for i in range(self.n):
            rseed = rng_master.randrange(1 << 30)
            for f in FLEETS:
                v = self._make_vehicle(i, f, random.Random(rseed))
                self.vehicles[v.vid] = v
                self._pending.append(self._dispatch(v))
        for f in FLEETS:
            for c in self.chargers[f].values():
                self._pending.append(self._charger_event(c))

    def _make_vehicle(self, i: int, fleet: str, rng: random.Random) -> Vehicle:
        home = "Hub 1" if i % 2 == 0 else "Hub 2"
        hlat, hlon = world.HUBS[home]
        n_stops = rng.randint(10, 16)
        stops, t, plat, plon = [], self.now, hlat, hlon
        for _ in range(n_stops):
            # next stop near the previous one, pulled back towards the hub so routes stay local
            lat = 0.8 * plat + 0.2 * hlat + rng.uniform(-0.03, 0.03)
            lon = 0.8 * plon + 0.2 * hlon + rng.uniform(-0.035, 0.035)
            lat = min(max(lat, world.CITY["lat_min"]), world.CITY["lat_max"])
            lon = min(max(lon, world.CITY["lon_min"]), world.CITY["lon_max"])
            t = t + timedelta(hours=road_km(plat, plon, lat, lon) / 20.0, seconds=STOP_DWELL_S)
            stops.append((lat, lon, t + timedelta(minutes=60)))
            plat, plon = lat, lon
        tag = "C" if fleet == "copilot" else "B"
        return Vehicle(
            vid=f"EV-{tag}-{i + 1:02d}", fleet=fleet, home=home, lat=hlat, lon=hlon,
            soc=round(rng.uniform(config.SIM_SOC_MIN, config.SIM_SOC_MAX), 1), stops=stops, route_id=f"R-{100 + i}",
            odometer=round(rng.uniform(4000, 15000), 1), pack_temp=28.0,
        )

    # ------------------------------------------------------------------ inputs
    def handle(self, topic: str, value: dict) -> Iterable[Out]:
        if topic == "charge-plan":
            self._apply_plan(value)
        elif topic == "scenario-cmds":
            self._apply_scenario(value)
        return []

    def _apply_plan(self, plan: dict) -> None:
        v = self.vehicles.get(plan.get("vehicle_id", ""))
        if not v or v.fleet != "copilot" or v.state in ("stranded", "done"):
            return
        v.plan_seen = True
        action = plan.get("action")
        if action == "CHARGE_NOW":
            cid = plan.get("charger_id")
            if cid not in self.chargers["copilot"]:
                return
            if v.state in ("charging", "queued") and v.charger_id == cid:
                return
            if v.state in ("charging", "queued"):
                self._leave_charger(v)
            if v.state == "at_stop":          # the stop is already delivered; skip the rest of the dwell
                v.stop_idx += 1
            v.charger_id = cid
            v.charge_target = float(plan.get("charge_to_pct") or 80)
            v.state = "to_charger"
        elif action == "CHARGE_AFTER_ROUTE":
            v.after_route_charge = True

    def _apply_scenario(self, cmd: dict) -> None:
        c = cmd.get("cmd")
        log.info("scenario: %s", cmd)
        if c == "reset":
            self.reset()
        elif c == "heatwave":
            self.heatwave = bool(cmd.get("on", True))
        elif c in ("charger_fault", "charger_restore"):
            target = cmd.get("target", "")
            if target in ("", "auto", None) and c == "charger_fault":
                target = self._busiest_charger()
            for f in FLEETS:
                ch = self.chargers[f].get(target)
                if ch:
                    self._set_fault(ch, c == "charger_fault")
        elif c == "corrupt":
            # deliberately malformed packets, to show the validator catching them
            n = int(cmd.get("count", 20))
            for i in range(n):
                bad = self._base("telemetry") | {"vehicle_id": f"EV-C-{i % self.n + 1:02d}", "fleet": "copilot",
                                                 "soc_pct": 140 + i, "lat": 0.0, "lon": 0.0}
                if i % 3 == 0:
                    bad = {"type": "telemetry", "garbage": True}
                self._pending.append(("raw-events", None, bad))
        elif c == "extra_route":
            rng = random.Random(self.ticks)
            idxs = rng.sample(range(self.n), k=min(int(cmd.get("count", 3)), self.n))
            for i in idxs:
                extra = [(min(max(rng.uniform(18.47, 18.60), 18.45), 18.62),
                          rng.uniform(73.78, 73.94)) for _ in range(3)]
                for tag in ("C", "B"):
                    v = self.vehicles[f"EV-{tag}-{i + 1:02d}"]
                    if v.state in ("stranded",):
                        continue
                    due = self.now + timedelta(hours=2)
                    v.stops.extend((lat, lon, due) for lat, lon in extra)
                    if v.state in ("returning", "done"):
                        v.state = "driving"
                    self._pending.append(self._dispatch(v))

    def _busiest_charger(self) -> str:
        """For the demo: the working copilot charger with the most vehicles on it or heading to it."""
        load: dict[str, int] = {cid: 0 for cid, c in self.chargers["copilot"].items() if not c.faulted}
        for v in self.vehicles.values():
            if v.fleet == "copilot" and v.charger_id in load:
                load[v.charger_id] += 1
        return max(load, key=lambda k: (load[k], k.startswith("CH-HUB"))) if load else "CH-HUB1-01"

    def _set_fault(self, ch: Charger, faulted: bool) -> None:
        ch.faulted = faulted
        if faulted:
            for vid in [ch.occupant, *ch.queue]:
                if vid:
                    v = self.vehicles[vid]
                    v.state, v.charger_id = "waiting", None
                    if v.fleet == "baseline":
                        self._baseline_go_charge(v)
            ch.occupant, ch.queue = None, []
        self._pending.append(self._charger_event(ch))

    # ------------------------------------------------------------------ step
    def step(self, dt_s: float) -> list[Out]:
        out, self._pending = self._pending, []
        if self.finished:
            return out
        self.now += timedelta(seconds=dt_s)
        self.ticks += 1
        hour = self.now.hour + self.now.minute / 60
        ambient = world.ambient_temp_c(hour, self.heatwave)

        for v in self.vehicles.values():
            self._step_vehicle(v, dt_s, hour, ambient)
            out.append(self._telemetry(v, ambient))
        self._step_chargers(dt_s, hour)
        out.extend(self._pending)
        self._pending = []

        if self.ticks % 10 == 0:
            out.extend(self._charger_event(c) for f in FLEETS for c in self.chargers[f].values())
            out.extend(self._kpi_events())

        all_idle = all(v.state in ("done", "stranded") for v in self.vehicles.values())
        if hour >= DAY_END_H or all_idle:
            self._end_of_day()
            out.extend(self._kpi_events(final=True))
            self.finished = True
        return out

    def _step_vehicle(self, v: Vehicle, dt: float, hour: float, ambient: float) -> None:
        heat_target = {"charging": 10.0, "queued": 1.0, "waiting": 1.0, "done": 0.0, "stranded": 0.0}
        tgt = ambient + heat_target.get(v.state, 6.0)
        v.pack_temp += (tgt - v.pack_temp) * (1 - math.exp(-dt / 900))

        if v.state in ("done", "stranded", "charging"):
            v.speed = 0.0
            return
        if v.state == "queued":
            v.speed = 0.0
            v.queue_s += dt
            return
        if v.state == "waiting":
            v.speed = 0.0
            if v.fleet == "copilot" and not v.plan_seen:
                self._baseline_go_charge(v)
            return
        if v.state == "at_stop":
            v.speed = 0.0
            v.dwell_left -= dt
            if v.dwell_left <= 0:
                self._after_stop(v)
            return

        # naive charging rule for the baseline fleet (and copilot fallback if no plan ever arrived)
        if v.state in ("driving", "returning") and v.soc < BASELINE_TRIGGER_SOC:
            if v.fleet == "baseline" or not v.plan_seen:
                self._baseline_go_charge(v)

        if v.state == "to_charger":
            spec = self.chargers[v.fleet][v.charger_id].spec
            dest = (spec.lat, spec.lon)
        else:
            dest = v.target()
            if dest is None:
                return
        rush = 8 <= hour < 10.5 or 17 <= hour < 20
        v.speed = (18.0 if rush else 27.0) * self.rng.uniform(0.85, 1.15)
        step_km = v.speed * dt / 3600
        left_km = road_km(v.lat, v.lon, *dest)
        frac = 1.0 if left_km <= step_km else step_km / left_km
        moved = min(step_km, left_km)
        v.lat += (dest[0] - v.lat) * frac
        v.lon += (dest[1] - v.lon) * frac
        wh = world.BASE_WH_PER_KM * (1 + 0.006 * (v.speed - 25)) * (1 + 0.012 * max(0.0, v.pack_temp - 30))
        wh *= self.rng.uniform(0.97, 1.03)
        v.soc -= moved * wh / 1000 / world.BATTERY_KWH * 100
        v.odometer += moved
        v.km += moved
        if v.soc <= 0:
            v.soc, v.state, v.speed = 0.0, "stranded", 0.0
            log.info("%s stranded at %s", v.vid, iso(self.now))
            return
        if frac >= 1.0:
            self._arrive(v)

    def _arrive(self, v: Vehicle) -> None:
        if v.state == "to_charger":
            ch = self.chargers[v.fleet][v.charger_id]
            if ch.faulted:
                v.state, v.charger_id = "waiting", None
                if v.fleet == "baseline":
                    self._baseline_go_charge(v)
            elif ch.occupant is None:
                ch.occupant, v.state = v.vid, "charging"
                v.sessions += 1
                self._pending.append(self._charger_event(ch))
            else:
                ch.queue.append(v.vid)
                v.state, v.queued_since = "queued", self.now
                self._pending.append(self._charger_event(ch))
        elif v.state == "returning":
            v.state = "done"
        else:
            due = v.stops[v.stop_idx][2]
            v.stops_done += 1
            v.stops_on_time += int(self.now <= due)
            v.state, v.dwell_left = "at_stop", STOP_DWELL_S

    def _after_stop(self, v: Vehicle) -> None:
        v.stop_idx += 1
        v.state = "driving" if v.stop_idx < len(v.stops) else "returning"
        self._pending.append(self._dispatch(v))

    def _baseline_go_charge(self, v: Vehicle) -> None:
        """Naive rule: the home hub's first working charger, else the other hub's."""
        for site in (v.home, *[h for h in world.HUBS if h != v.home]):
            for ch in self.chargers[v.fleet].values():
                if ch.spec.site == site and not ch.faulted:
                    v.charger_id, v.charge_target, v.state = ch.spec.charger_id, BASELINE_TARGET_SOC, "to_charger"
                    return
        v.state = "waiting"

    def _leave_charger(self, v: Vehicle) -> None:
        ch = self.chargers[v.fleet].get(v.charger_id or "")
        if not ch:
            return
        if ch.occupant == v.vid:
            ch.occupant = None
            self._promote_queue(ch)
        elif v.vid in ch.queue:
            ch.queue.remove(v.vid)
        self._pending.append(self._charger_event(ch))

    def _promote_queue(self, ch: Charger) -> None:
        if ch.occupant is None and ch.queue and not ch.faulted:
            nxt = self.vehicles[ch.queue.pop(0)]
            ch.occupant, nxt.state = nxt.vid, "charging"
            nxt.sessions += 1

    def site_active(self, fleet: str, site: str) -> int:
        return sum(1 for c in self.chargers[fleet].values() if c.spec.site == site and c.occupant)

    def effective_kw(self, ch: Charger, extra: int = 0) -> float:
        cap = world.SITE_CAP_KW.get(ch.spec.site)
        if cap is None:
            return ch.spec.power_kw
        n = max(1, self.site_active(ch.fleet, ch.spec.site) + extra)
        return min(ch.spec.power_kw, cap / n)

    def _step_chargers(self, dt: float, hour: float) -> None:
        for f in FLEETS:
            for ch in self.chargers[f].values():
                if not ch.occupant:
                    continue
                v = self.vehicles[ch.occupant]
                kwh_grid = self.effective_kw(ch) * dt / 3600
                v.soc = min(100.0, v.soc + kwh_grid * CHARGE_EFFICIENCY / world.BATTERY_KWH * 100)
                v.cost_inr += kwh_grid * world.tariff_inr_per_kwh(hour, ch.spec.public)
                if v.soc >= v.charge_target:
                    ch.occupant = None
                    v.charger_id = None
                    v.state = "driving" if v.stop_idx < len(v.stops) else "returning"
                    self._promote_queue(ch)
                    self._pending.append(self._charger_event(ch))
                    self._pending.append(self._dispatch(v))

    def _end_of_day(self) -> None:
        """Overnight top-up to 100%. Copilot follows the tariff-aware plan (off-peak);
        baseline drivers plug in on return, which falls in the evening peak."""
        for v in self.vehicles.values():
            if v.state == "stranded":
                continue
            kwh = (100 - v.soc) / 100 * world.BATTERY_KWH / CHARGE_EFFICIENCY
            rate = world.tariff_inr_per_kwh(23 if v.fleet == "copilot" else 19, public=False)
            v.cost_inr += kwh * rate

    # ------------------------------------------------------------------ events
    def _base(self, typ: str) -> dict:
        return {"type": typ, "schema_v": 1, "ts": iso(self.now)}

    def _telemetry(self, v: Vehicle, ambient: float) -> Out:
        current = -round(v.speed * 2.2, 1) if v.speed else (
            round(self.chargers[v.fleet][v.charger_id].spec.power_kw * 1000 / 52, 1)
            if v.state == "charging" and v.charger_id else 0.0)
        e = self._base("telemetry") | {
            "vehicle_id": v.vid, "fleet": v.fleet, "lat": round(v.lat, 6), "lon": round(v.lon, 6),
            "speed_kmph": round(v.speed, 1), "odometer_km": round(v.odometer, 3), "soc_pct": round(v.soc, 2),
            "battery_kwh": world.BATTERY_KWH, "pack_voltage_v": round(46 + 0.08 * v.soc, 2),
            "pack_current_a": current, "pack_temp_c": round(v.pack_temp, 2),
            "ambient_temp_c": round(ambient, 1), "state": v.state, "charger_id": v.charger_id,
        }
        return ("raw-events", v.vid, e)

    def _dispatch(self, v: Vehicle) -> Out:
        km, plat, plon = 0.0, v.lat, v.lon
        for lat, lon, _ in v.stops[v.stop_idx:]:
            km += road_km(plat, plon, lat, lon)
            plat, plon = lat, lon
        km += road_km(plat, plon, *world.HUBS[v.home])
        e = self._base("dispatch") | {
            "vehicle_id": v.vid, "fleet": v.fleet, "route_id": v.route_id,
            "stops_remaining": len(v.stops) - v.stop_idx, "km_remaining": round(km, 2),
            "odometer_km": round(v.odometer, 3), "home_hub": v.home,
            "deadline": iso(v.stops[-1][2]) if v.stops else iso(self.now),
            "next_lat": round(v.stops[v.stop_idx][0] if v.stop_idx < len(v.stops) else world.HUBS[v.home][0], 6),
            "next_lon": round(v.stops[v.stop_idx][1] if v.stop_idx < len(v.stops) else world.HUBS[v.home][1], 6),
        }
        return ("raw-events", v.vid, e)

    def _charger_event(self, ch: Charger) -> Out:
        hour = self.now.hour + self.now.minute / 60
        e = self._base("charger_status") | {
            "charger_id": ch.spec.charger_id, "fleet": ch.fleet, "site": ch.spec.site,
            "lat": ch.spec.lat, "lon": ch.spec.lon, "power_kw": ch.spec.power_kw, "public": ch.spec.public,
            "status": ch.status, "occupant": ch.occupant, "queue_len": len(ch.queue),
            "tariff_inr_per_kwh": world.tariff_inr_per_kwh(hour, ch.spec.public),
            "site_cap_kw": world.SITE_CAP_KW.get(ch.spec.site),
            "site_active": self.site_active(ch.fleet, ch.spec.site),
            "effective_kw": round(self.effective_kw(ch), 2),
        }
        return ("raw-events", ch.spec.charger_id, e)

    def kpis(self, fleet: str) -> dict:
        vs = [v for v in self.vehicles.values() if v.fleet == fleet]
        stops = sum(v.stops_done for v in vs)
        sessions = sum(v.sessions for v in vs)
        return {
            "fleet": fleet,
            "vehicles": len(vs),
            "strandings": sum(v.state == "stranded" for v in vs),
            "stops_done": stops,
            "stops_total": sum(len(v.stops) for v in vs),
            "on_time_pct": round(100 * sum(v.stops_on_time for v in vs) / stops, 1) if stops else 100.0,
            "queue_min_total": round(sum(v.queue_s for v in vs) / 60, 1),
            "charge_sessions": sessions,
            "avg_queue_min": round(sum(v.queue_s for v in vs) / 60 / sessions, 1) if sessions else 0.0,
            "energy_cost_inr": round(sum(v.cost_inr for v in vs), 0),
            "km_driven": round(sum(v.km for v in vs), 1),
        }

    def _kpi_events(self, final: bool = False) -> list[Out]:
        return [("raw-events", f, self._base("kpi") | self.kpis(f) | {"final": final,
                 "heatwave": self.heatwave}) for f in FLEETS]


# ---------------------------------------------------------------------- Condense entrypoint
def main() -> None:
    """Run in real time against Kafka: tick, publish, and react to plans + scenario commands."""
    import json
    import time

    from . import config
    from .bus import KafkaPublisher, make_consumer

    sim = FleetSim(config.SIM_VEHICLES_PER_FLEET, config.SIM_SEED)
    pub = KafkaPublisher()
    cons = make_consumer(config.group("simulator"), sim.inputs)
    full_to_suffix = {config.topic(t): t for t in sim.inputs}
    log.info("simulator up: %d vehicles per fleet, speed x%.0f", sim.n, config.SIM_SPEED)
    while True:
        t0 = time.time()
        while time.time() - t0 < config.SIM_TICK_S * 0.8:
            msg = cons.poll(0.05)
            if msg is None or msg.error():
                continue
            try:
                sim.handle(full_to_suffix.get(msg.topic(), ""), json.loads(msg.value()))
            except Exception:
                log.exception("bad input message")
        pub.publish_many(sim.step(config.SIM_TICK_S * config.SIM_SPEED))
        if sim.finished:
            pub.flush()
            if not config.SIM_AUTO_RESTART:
                break
            time.sleep(20)
            sim.day += 1
            sim.reset()
        time.sleep(max(0.0, config.SIM_TICK_S - (time.time() - t0)))
