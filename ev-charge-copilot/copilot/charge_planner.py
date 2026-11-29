"""Stage 4: fleet-wide charge orchestration (Condense custom transform, joins two streams).

vehicle-risk + charger-status -> charge-plan
For each at-risk vehicle, picks the charger with the lowest total cost in minutes:
travel + expected wait (live queue + our own reservations) + charging time + a tariff
penalty. Reservations stop two vehicles being sent to the same free slot, and a charger
fault re-plans every affected vehicle at once.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .bus import Out
from .geo import parse_iso, road_km

FLEET = "copilot"
AVG_KMPH = 22.0
CHARGE_EFF = 0.92
INR_TO_MIN = 0.3            # 1 rupee of tariff is worth 0.3 min of delay (non-critical only)
TARGET_BUFFER_PCT = 12.0    # charge to what the rest of the route needs + this reserve
ESCALATE_AFTER_S = 15 * 60  # CRITICAL this long (sim time) -> escalated
TYPICAL_SESSION_KWH = 4.0
REPLAN_STALE_S = 180
CONTINUE_REFRESH_S = 15 * 60
AFTER_ROUTE_MAX_KM = 12.0
CHARGE_WINDOW_SOC = 35.0     # plan mid-route charging once SoC falls below this


def effective_power(c: dict) -> float:
    """kW we can expect if we plug in now: hub chargers share a capped grid connection."""
    cap = c.get("site_cap_kw")
    if not cap:
        return c["power_kw"]
    return min(c["power_kw"], cap / (c.get("site_active", 0) + (0 if c.get("occupant") else 1)))


@dataclass
class Assignment:
    charger_id: str
    ts: float
    target: float
    arrived: bool = False


@dataclass
class Planner:
    chargers: dict[str, dict] = field(default_factory=dict)
    reserved: dict[str, set] = field(default_factory=dict)
    assign: dict[str, Assignment] = field(default_factory=dict)
    last_risk: dict[str, dict] = field(default_factory=dict)
    last_emit: dict[str, tuple] = field(default_factory=dict)
    after_route: set = field(default_factory=set)
    critical_since: dict[str, float] = field(default_factory=dict)


class ChargePlanner:
    name = "charge-planner"
    inputs = ["charger-status", "vehicle-risk"]

    def __init__(self) -> None:
        self.p = Planner()

    # ------------------------------------------------------------------ inputs
    def handle(self, topic: str, msg: dict) -> Iterable[Out]:
        if msg.get("fleet") != FLEET:
            return []
        if topic == "charger-status":
            return self._on_charger(msg)
        return self._on_risk(msg)

    def _on_charger(self, c: dict) -> list[Out]:
        cid = c["charger_id"]
        prev = self.p.chargers.get(cid, {}).get("status")
        self.p.chargers[cid] = c
        if c.get("occupant") and c["occupant"] in self.p.reserved.get(cid, set()):
            self.p.reserved[cid].discard(c["occupant"])
        out: list[Out] = []
        if c["status"] == "faulted" and prev != "faulted":
            hit = [vid for vid, a in self.p.assign.items() if a.charger_id == cid]
            for vid in hit:
                self._release(vid)
                r = self.last_risk_or_none(vid)
                if r:
                    out += self._plan_charge(r, prefix=f"{cid} faulted, re-routed: ")
        return out

    def last_risk_or_none(self, vid: str) -> dict | None:
        return self.p.last_risk.get(vid)

    def _on_risk(self, r: dict) -> list[Out]:
        vid, st = r["vehicle_id"], r["state"]
        self.p.last_risk[vid] = r
        now = parse_iso(r["ts"]).timestamp()
        if r["risk"] == "CRITICAL" and st not in ("charging", "queued", "done"):
            self.p.critical_since.setdefault(vid, now)
        else:
            self.p.critical_since.pop(vid, None)
        a = self.p.assign.get(vid)

        if st in ("stranded", "done"):
            self._release(vid)
            return self._emit(r, "CONTINUE", None, reason=r["reason"])
        if st in ("charging", "queued"):
            if a and not a.arrived:
                a.arrived = True
                self.p.reserved.get(a.charger_id, set()).discard(vid)
            return self._emit(r, "CONTINUE" if not a else "CHARGE_NOW", a.charger_id if a else None,
                              reason=f"{st} at {r.get('charger_id') or (a.charger_id if a else '?')}")
        if a:
            if a.arrived:                     # finished charging and back on the road
                self._release(vid)
                a = None
            elif self.p.chargers.get(a.charger_id, {}).get("status") == "faulted":
                self._release(vid)
                return self._plan_charge(r, prefix=f"{a.charger_id} faulted, re-routed: ")
            elif st != "to_charger" and now - a.ts > REPLAN_STALE_S:
                self._release(vid)            # plan never applied (lost message): plan again
                return self._plan_charge(r)
            else:
                return []                     # on its way; nothing new to say
        if st == "waiting":
            return self._plan_charge(r, prefix="charger lost, re-routed: ")
        if r["risk"] == "OK":
            return self._emit(r, "CONTINUE", None, reason=r["reason"], refresh=True)
        if r["margin_km"] >= 0 and r["risk"] == "AT_RISK" and not self._reach_tight(r):
            # It can finish with the 10% reserve intact: a mid-route stop would only cost
            # delivery time. Finish the route, charge at the hub in the 22:00 off-peak window.
            self.p.after_route.add(vid)
            return self._emit(r, "CHARGE_AFTER_ROUTE", None,
                              reason=r["reason"] + "; finishes route, charge at hub after 22:00 off-peak")
        # Short on range: charge once SoC falls into the window (a top-up at high SoC wastes
        # a slot), or now if the nearest charger is about to drop out of reach.
        if r["risk"] != "CRITICAL" and r["soc_pct"] > CHARGE_WINDOW_SOC and not self._reach_tight(r):
            return self._emit(r, "CONTINUE", None, refresh=True,
                              reason=r["reason"] + f"; mid-route charge planned below {CHARGE_WINDOW_SOC:.0f}%")
        if r["soc_pct"] > CHARGE_WINDOW_SOC and not self._reach_tight(r) and r["margin_km"] > -5:
            return self._emit(r, "CONTINUE", None, refresh=True,
                              reason=r["reason"] + f"; mid-route charge planned below {CHARGE_WINDOW_SOC:.0f}%")
        return self._plan_charge(r)

    def _reach_tight(self, r: dict) -> bool:
        """True when the nearest working charger is close to the edge of predicted range."""
        dists = [road_km(r["lat"], r["lon"], c["lat"], c["lon"])
                 for c in self.p.chargers.values() if c["status"] != "faulted"]
        return bool(dists) and min(dists) > 0.6 * r["predicted_range_km"]

    # ------------------------------------------------------------------ core
    def _plan_charge(self, r: dict, prefix: str = "") -> list[Out]:
        options = [o for o in (self._score(r, c) for c in self.p.chargers.values()
                               if c["status"] != "faulted") if o]
        if not options:
            return self._emit(r, "CONTINUE", None, reason=prefix + "no working charger known")
        reachable = [o for o in options if o["reachable"]] or sorted(options, key=lambda o: o["dist"])[:1]
        best = min(reachable, key=lambda o: o["score"])
        alts = sorted((o for o in reachable if o["c"]["site"] != best["c"]["site"]), key=lambda o: o["score"])
        cid = best["c"]["charger_id"]
        self.p.assign[r["vehicle_id"]] = Assignment(cid, parse_iso(r["ts"]).timestamp(), best["target"])
        self.p.reserved.setdefault(cid, set()).add(r["vehicle_id"])
        why = (f"{best['c']['site']} {best['dist']:.1f} km, wait ~{best['wait']:.0f} min, "
               f"{best['power']:.1f} kW, charge to {best['target']:.0f}% (~\u20b9{best['cost']:.0f})")
        if alts:
            a = alts[0]
            why += f"; beats {a['c']['site']} (wait ~{a['wait']:.0f} min)"
        if not best["reachable"]:
            why += "; nearest option, may not reach"
        return self._emit(r, "CHARGE_NOW", cid, reason=prefix + why, extra={
            "eta_min": round(best["travel"]), "expected_wait_min": round(best["wait"]),
            "charge_to_pct": round(best["target"]), "est_cost_inr": round(best["cost"]),
            "charger_lat": best["c"]["lat"], "charger_lon": best["c"]["lon"], "site": best["c"]["site"],
        }, force=True)

    def _score(self, r: dict, c: dict) -> dict | None:
        cap, wh = r["battery_kwh"], r["wh_per_km_ewma"]
        dist = road_km(r["lat"], r["lon"], c["lat"], c["lon"])
        if r.get("next_lat") is not None:
            # detour: extra km versus driving straight to the next stop
            via = dist + road_km(c["lat"], c["lon"], r["next_lat"], r["next_lon"])
            detour = max(0.0, via - road_km(r["lat"], r["lon"], r["next_lat"], r["next_lon"]))
        else:
            detour = dist
        travel = dist / AVG_KMPH * 60
        # predicted range keeps a reserve; allow using most of it to reach a charger, not all
        full_range = r["energy_left_kwh"] * 1000 / wh
        reachable = dist <= 0.8 * full_range
        power = effective_power(c)
        session = TYPICAL_SESSION_KWH / (power * CHARGE_EFF) * 60
        others = len(self.p.reserved.get(c["charger_id"], set()) - {r["vehicle_id"]})
        wait = (session / 2 if c["status"] == "occupied" else 0) + (c["queue_len"] + others) * session
        if c["status"] == "available" and others:
            wait = others * session - travel / 2
        wait = max(0.0, wait - travel)  # the queue moves while we drive there
        soc_arrive = max(0.0, r["soc_pct"] - dist * wh / 1000 / cap * 100)
        need_pct = (r["km_remaining"] + detour) * wh / 1000 * 1.1 / cap * 100
        target = min(95.0, max(30.0, need_pct + TARGET_BUFFER_PCT))
        add_kwh = max(0.0, (target - soc_arrive) / 100 * cap)
        charge = add_kwh / (power * CHARGE_EFF) * 60
        cost = add_kwh / CHARGE_EFF * c["tariff_inr_per_kwh"]
        tariff_pen = 0.0 if r["risk"] == "CRITICAL" else cost * INR_TO_MIN
        score = detour / AVG_KMPH * 60 + wait + charge + tariff_pen
        return {"c": c, "dist": dist, "travel": travel, "wait": wait, "charge": charge, "cost": cost,
                "target": target, "reachable": reachable, "score": score, "power": power}

    def _release(self, vid: str) -> None:
        a = self.p.assign.pop(vid, None)
        if a:
            self.p.reserved.get(a.charger_id, set()).discard(vid)

    def _emit(self, r: dict, action: str, cid: str | None, reason: str, extra: dict | None = None,
              refresh: bool = False, force: bool = False) -> list[Out]:
        now = parse_iso(r["ts"]).timestamp()
        since = self.p.critical_since.get(r["vehicle_id"])
        escalated = since is not None and now - since >= ESCALATE_AFTER_S
        sig = (action, cid, r["risk"], r["state"] if action == "CONTINUE" else None, escalated)
        last = self.p.last_emit.get(r["vehicle_id"])
        if not force and last and last[0] == sig and not (refresh and now - last[1] > CONTINUE_REFRESH_S):
            return []
        self.p.last_emit[r["vehicle_id"]] = (sig, now)
        plan = {
            "vehicle_id": r["vehicle_id"], "fleet": r["fleet"], "ts": r["ts"], "action": action,
            "charger_id": cid, "risk": r["risk"], "reason": reason, "soc_pct": r["soc_pct"],
            "predicted_range_km": r["predicted_range_km"], "km_remaining": r["km_remaining"],
            "margin_km": r["margin_km"], "state": r["state"], "lat": r["lat"], "lon": r["lon"],
            "severity": {"CRITICAL": "critical", "AT_RISK": "warning"}.get(r["risk"], "info"),
            "escalated": escalated,
        } | (extra or {})
        return [("charge-plan", r["vehicle_id"], plan)]


def main() -> None:
    from .bus import run_processor

    run_processor(ChargePlanner())
