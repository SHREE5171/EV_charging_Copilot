"""Stage 6: live gateway for the dashboard (Condense custom output connector, Expose HTTPS).

Consumes the pipeline's outputs, keeps the latest picture in memory and serves it to the
React dashboard over Server-Sent Events. Also accepts scenario commands from the
dashboard's chaos panel and writes them to the scenario-cmds topic.

Endpoints: GET /health, GET /snapshot, GET /stream (SSE), WS /ws, POST /scenario
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import deque
from typing import Callable

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import config

log = logging.getLogger("copilot.gateway")

TOPICS = ["vehicle-state", "charger-status", "charge-plan", "alerts", "dead-letter", "raw-events"]
ALLOWED_CMDS = {"charger_fault", "charger_restore", "heatwave", "extra_route", "corrupt", "reset"}


class GatewayState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.vehicles: dict[str, dict] = {}
        self.plans: dict[str, dict] = {}
        self.chargers: dict[str, dict] = {}
        self.kpi: dict[str, dict] = {}
        self.final_kpi: dict[str, dict] = {}
        self.alerts: deque = deque(maxlen=60)
        self.dead_letters = 0
        self.decisions = 0
        self.prebuilt_events = 0
        self.last_alert: dict[str, tuple] = {}
        self.sim_ts: str | None = None
        self.version = 0

    def _feed_generic(self, m: dict) -> None:
        vid = m.get("vehicle_id") or m.get("vehicleId") or m.get("deviceId") or m.get("id") or "fleet"
        text = " ".join(str(m[k]) for k in ("event", "eventType", "geofence", "geofenceName", "zone", "type",
                                            "alertName", "rule", "message") if m.get(k) not in (None, ""))
        kind = "geofence" if any("geo" in k.lower() or "zone" in k.lower() for k in m) else "rule"
        self.alerts.appendleft({"ts": m.get("ts") or self.sim_ts, "kind": kind, "vehicle_id": vid,
                                "risk": m.get("risk", ""), "severity": m.get("severity"), "escalated": False,
                                "action": "", "charger_id": None,
                                "reason": text or json.dumps(m, separators=(",", ":"))[:160]})
        self.prebuilt_events += 1

    def _feed(self, m: dict, kind: str) -> None:
        self.alerts.appendleft({"ts": m["ts"], "kind": kind, "vehicle_id": m["vehicle_id"], "risk": m["risk"],
                                "severity": m.get("severity"), "escalated": m.get("escalated", False),
                                "action": m["action"], "charger_id": m.get("charger_id"), "reason": m["reason"]})

    def ingest(self, topic: str, m: dict) -> None:
        with self.lock:
            self.version += 1
            if topic == "vehicle-state":
                self.vehicles[m["vehicle_id"]] = m
                self.sim_ts = m["ts"]
            elif topic == "charger-status":
                self.chargers[f"{m['fleet']}:{m['charger_id']}"] = m
            elif topic == "charge-plan":
                if m.get("fleet") != "copilot":
                    return
                prev = self.plans.get(m["vehicle_id"])
                self.plans[m["vehicle_id"]] = m
                self.decisions += int(m["action"] != "CONTINUE" and (
                    not prev or prev.get("action") != m["action"] or prev.get("charger_id") != m.get("charger_id")))
                new_decision = m["action"] in ("CHARGE_NOW", "CHARGE_AFTER_ROUTE") and (
                    not prev or prev.get("action") != m["action"] or prev.get("charger_id") != m.get("charger_id"))
                rerouted = "faulted" in m.get("reason", "") or "charger lost" in m.get("reason", "")
                if rerouted and new_decision:
                    self._feed(m, "rerouted")
                elif new_decision and m.get("risk") != "CRITICAL" and m.get("state") not in ("charging", "queued"):
                    self._feed(m, "decision")   # CRITICAL ones arrive via max_alerts
            elif topic == "alerts" and "action" not in m:
                # events from Condense prebuilt transforms (Geofence / Alerts) share max_alerts;
                # their exact payload is set in the Condense UI, so show them generically
                self._feed_generic(m)
            elif topic == "alerts":
                key = (m["vehicle_id"], m.get("escalated"), m.get("action"), m.get("charger_id"))
                if key != self.last_alert.get(m["vehicle_id"]):
                    self.last_alert[m["vehicle_id"]] = key
                    self._feed(m, "escalated" if m.get("escalated") else "critical")
            elif topic == "raw-events":
                if m.get("type") == "kpi":
                    self.kpi[m["fleet"]] = m
                    if m.get("final"):
                        self.final_kpi[m["fleet"]] = m
            elif topic == "dead-letter":
                self.dead_letters += 1

    def snapshot(self) -> dict:
        with self.lock:
            vehicles = []
            for vid, v in sorted(self.vehicles.items()):
                p = self.plans.get(vid, {})
                vehicles.append({
                    "id": vid, "fleet": v["fleet"], "lat": v["lat"], "lon": v["lon"], "soc": v["soc_pct"],
                    "wh_per_km": v["wh_per_km_ewma"], "temp": v["pack_temp_c"], "heat": v["heat_flag"],
                    "speed": v["speed_kmph"], "state": v["state"],
                    "risk": p.get("risk", "OK"), "action": p.get("action", "CONTINUE"),
                    "charger_id": p.get("charger_id"), "reason": p.get("reason", ""),
                    "range_km": p.get("predicted_range_km"), "km_left": p.get("km_remaining"),
                    "charger_lat": p.get("charger_lat"), "charger_lon": p.get("charger_lon"),
                })
            return {
                "sim_ts": self.sim_ts, "version": self.version, "vehicles": vehicles,
                "chargers": sorted(self.chargers.values(), key=lambda c: (c["fleet"], c["charger_id"])),
                "kpi": self.kpi, "alerts": list(self.alerts)[:25], "dead_letters": self.dead_letters,
                "decisions": self.decisions, "final_kpi": self.final_kpi,
                "prebuilt_events": self.prebuilt_events,
            }

    def reset(self) -> None:
        with self.lock:
            self.vehicles.clear(); self.plans.clear(); self.alerts.clear(); self.kpi.clear()
            self.last_alert.clear(); self.decisions = 0


class ScenarioCmd(BaseModel):
    cmd: str
    target: str | None = None
    on: bool | None = None
    count: int | None = None


def create_app(state: GatewayState, publish: Callable[[dict], None]) -> FastAPI:
    app = FastAPI(title="EV Charge Copilot gateway")
    app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["GET", "POST"],
                       allow_headers=["*"])

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "version": state.version, "sim_ts": state.sim_ts}

    @app.get("/snapshot")
    def snapshot() -> dict:
        return state.snapshot()

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        async def gen():
            last = -1
            while True:
                if state.version != last:
                    last = state.version
                    yield f"data: {json.dumps(state.snapshot(), separators=(',', ':'))}\n\n"
                else:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(1.0)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.websocket("/ws")
    async def ws(sock: WebSocket) -> None:
        await sock.accept()
        last = -1
        try:
            while True:
                if state.version != last:
                    last = state.version
                    await sock.send_text(json.dumps(state.snapshot(), separators=(",", ":")))
                await asyncio.sleep(1.0)
        except (WebSocketDisconnect, RuntimeError):
            return

    @app.post("/scenario")
    def scenario(cmd: ScenarioCmd, x_scenario_token: str | None = Header(default=None)) -> dict:
        if config.SCENARIO_TOKEN and x_scenario_token != config.SCENARIO_TOKEN:
            raise HTTPException(401, "bad scenario token")
        if cmd.cmd not in ALLOWED_CMDS:
            raise HTTPException(400, f"cmd must be one of {sorted(ALLOWED_CMDS)}")
        body = cmd.model_dump(exclude_none=True)
        publish(body)
        if cmd.cmd == "reset":
            state.reset()
        return {"sent": body}

    return app


def _kafka_consumer_thread(state: GatewayState) -> None:
    from .bus import make_consumer

    full_to_suffix = {config.topic(t): t for t in TOPICS}
    cons = make_consumer(config.group("gateway"), TOPICS)
    while True:
        msg = cons.poll(0.5)
        if msg is None or msg.error():
            continue
        try:
            state.ingest(full_to_suffix.get(msg.topic(), ""), json.loads(msg.value()))
        except Exception:
            log.exception("bad message on %s", msg.topic())


def main() -> None:
    import uvicorn

    from .bus import KafkaPublisher

    state = GatewayState()
    pub = KafkaPublisher()

    def publish(cmd: dict) -> None:
        pub.publish("scenario-cmds", None, cmd)
        pub.flush()

    threading.Thread(target=_kafka_consumer_thread, args=(state,), daemon=True).start()
    uvicorn.run(create_app(state, publish), host="0.0.0.0", port=config.PORT, log_level="info")
