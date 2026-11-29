"""Unit and end-to-end tests. No Kafka needed: `python -m pytest -q`."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from copilot.battery_state import BatteryState  # noqa: E402
from copilot.charge_planner import ChargePlanner  # noqa: E402
from copilot.range_check import RangeCheck, assess  # noqa: E402
from copilot.validator import Validator  # noqa: E402

TS = "2026-11-28T10:00:00+05:30"


def telemetry(**kw):
    e = {"type": "telemetry", "schema_v": 1, "ts": TS, "vehicle_id": "EV-C-01", "fleet": "copilot",
         "lat": 18.52, "lon": 73.85, "speed_kmph": 25.0, "odometer_km": 100.0, "soc_pct": 50.0,
         "battery_kwh": 8.0, "pack_temp_c": 32.0, "state": "driving"}
    return e | kw


def charger(cid="CH-HUB1-01", status="available", **kw):
    c = {"type": "charger_status", "schema_v": 1, "ts": TS, "charger_id": cid, "fleet": "copilot",
         "site": "Hub 1", "lat": 18.5308, "lon": 73.8475, "power_kw": 3.3, "public": False,
         "status": status, "occupant": None, "queue_len": 0, "tariff_inr_per_kwh": 7.5}
    return c | kw


def risk_msg(**kw):
    r = {"vehicle_id": "EV-C-01", "fleet": "copilot", "ts": TS, "state": "driving", "lat": 18.52, "lon": 73.85,
         "soc_pct": 20.0, "battery_kwh": 8.0, "energy_left_kwh": 1.6, "wh_per_km_ewma": 60.0, "heat_flag": False,
         "pack_temp_c": 32.0, "home_hub": "Hub 1", "stops_remaining": 4, "charger_id": None,
         "predicted_range_km": 24.0, "km_remaining": 30.0, "margin_km": -6.0, "risk": "CRITICAL", "reason": "test"}
    return r | kw


# ------------------------------------------------------------------ validator
def test_validator_routes_good_events():
    v = Validator()
    out = v.handle("raw-events", telemetry())
    assert out[0][0] == "telemetry" and out[0][1] == "EV-C-01"
    assert v.handle("raw-events", charger())[0][0] == "charger-status"


def test_validator_dead_letters_bad_events():
    v = Validator()
    assert v.handle("raw-events", telemetry(soc_pct=140))[0][0] == "dead-letter"
    assert v.handle("raw-events", {"type": "telemetry", "garbage": True})[0][0] == "dead-letter"
    assert v.handle("raw-events", {"type": "nonsense"})[0][0] == "dead-letter"
    assert v.stats["bad"] == 3


def test_validator_drops_duplicates_and_keeps_kpi_on_raw():
    v = Validator()
    assert v.handle("raw-events", telemetry())
    assert v.handle("raw-events", telemetry()) == []
    kpi = {"type": "kpi", "schema_v": 1, "ts": TS, "fleet": "copilot", "strandings": 0}
    assert v.handle("raw-events", kpi) == []


# ------------------------------------------------------------------ battery state
def test_battery_state_learns_consumption():
    b = BatteryState()
    soc, odo = 80.0, 0.0
    for i in range(30):  # 1 km per step at 70 Wh/km on an 8 kWh pack
        out = b.handle("telemetry", telemetry(ts=f"2026-11-28T10:{i:02d}:00+05:30", soc_pct=soc, odometer_km=odo))
        soc -= 0.070 / 8.0 * 100
        odo += 1.0
    assert 65 < out[0][2]["wh_per_km_ewma"] < 75


def test_battery_state_heat_flag():
    b = BatteryState()
    out = b.handle("telemetry", telemetry(pack_temp_c=47.0))
    assert out[0][2]["heat_flag"] is True


# ------------------------------------------------------------------ range check
def test_risk_levels():
    s = {"wh_per_km_ewma": 60.0, "energy_left_kwh": 4.0, "soc_pct": 50.0, "heat_flag": False, "pack_temp_c": 30}
    assert assess(s, 20.0)["risk"] == "OK"          # range ~50 km after the 8% pack reserve
    assert assess(s, 47.0)["risk"] == "AT_RISK"
    assert assess(s, 80.0)["risk"] == "CRITICAL"
    assert assess(s | {"heat_flag": True}, 20.0)["predicted_range_km"] < 50


def test_range_check_waits_for_dispatch():
    rc = RangeCheck()
    state = {"vehicle_id": "EV-C-01", "fleet": "copilot", "ts": TS, "state": "driving", "lat": 18.5, "lon": 73.8,
             "soc_pct": 50.0, "battery_kwh": 8.0, "energy_left_kwh": 4.0, "wh_per_km_ewma": 60.0,
             "heat_flag": False, "pack_temp_c": 30.0, "odometer_km": 105.0}
    assert rc.handle("vehicle-state", state) == []
    rc.handle("dispatch", {"vehicle_id": "EV-C-01", "km_remaining": 30.0, "odometer_km": 100.0,
                           "home_hub": "Hub 1", "stops_remaining": 3})
    out = rc.handle("vehicle-state", state)[0][2]
    assert out["km_remaining"] == 25.0 and out["risk"] == "OK"


# ------------------------------------------------------------------ planner
def test_planner_assigns_and_reserves():
    p = ChargePlanner()
    p.handle("charger-status", charger("CH-HUB1-01"))
    first = p.handle("vehicle-risk", risk_msg())[0][2]
    assert first["action"] == "CHARGE_NOW" and first["charger_id"] == "CH-HUB1-01"
    # a second critical vehicle sees the reservation as a queue, not a free slot
    p.handle("charger-status", charger("CH-PUB-04", site="Swargate public", lat=18.5018, lon=73.8636,
                                       power_kw=7.2, public=True, tariff_inr_per_kwh=18.0))
    second = p.handle("vehicle-risk", risk_msg(vehicle_id="EV-C-02"))[0][2]
    assert second["charger_id"] == "CH-PUB-04"


def test_planner_replans_on_fault():
    p = ChargePlanner()
    p.handle("charger-status", charger("CH-HUB1-01"))
    p.handle("charger-status", charger("CH-PUB-04", site="Swargate public", lat=18.5018, lon=73.8636,
                                       power_kw=7.2, public=True))
    first = p.handle("vehicle-risk", risk_msg())[0][2]
    faulted = p.handle("charger-status", charger(first["charger_id"], status="faulted",
                                                 site=first["site"], lat=first["charger_lat"],
                                                 lon=first["charger_lon"]))
    assert faulted and faulted[0][2]["charger_id"] != first["charger_id"]
    assert "faulted" in faulted[0][2]["reason"]


def test_planner_prefers_finishing_route_when_margin_positive():
    p = ChargePlanner()
    p.handle("charger-status", charger())
    out = p.handle("vehicle-risk", risk_msg(risk="AT_RISK", margin_km=2.0, soc_pct=30.0))[0][2]
    assert out["action"] == "CHARGE_AFTER_ROUTE"


def test_planner_escalates_long_critical():
    p = ChargePlanner()
    p.handle("vehicle-risk", risk_msg(state="waiting", ts="2026-11-28T10:00:00+05:30"))
    out = p.handle("vehicle-risk", risk_msg(state="waiting", ts="2026-11-28T10:20:00+05:30"))
    assert out and out[0][2]["escalated"] is True and out[0][2]["severity"] == "critical"


# ------------------------------------------------------------------ end to end
def test_copilot_beats_baseline_on_a_simulated_day():
    from evaluate import run_day

    r = run_day(1001, stress=True)
    c, b = r["copilot"], r["baseline"]
    assert c["strandings"] <= b["strandings"]
    assert c["on_time_pct"] >= b["on_time_pct"]
    assert c["queue_min_total"] < b["queue_min_total"]


def test_gateway_endpoints():
    from fastapi.testclient import TestClient

    from copilot.gateway import GatewayState, create_app

    sent = []
    client = TestClient(create_app(GatewayState(), sent.append))
    assert client.get("/health").json()["ok"] is True
    assert client.post("/scenario", json={"cmd": "heatwave", "on": True}).status_code == 200
    assert client.post("/scenario", json={"cmd": "rm -rf"}).status_code == 400
    assert sent == [{"cmd": "heatwave", "on": True}]
