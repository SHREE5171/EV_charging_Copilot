"""Stage 1: validate, normalise and route raw events (Condense custom transform).

raw-events -> telemetry | dispatch | charger-status | kpi, bad events -> dead-letter
"""
from __future__ import annotations

from typing import Iterable, Literal, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator

from . import world
from .bus import Out
from .geo import parse_iso

LAT = (world.CITY["lat_min"] - 0.05, world.CITY["lat_max"] + 0.05)
LON = (world.CITY["lon_min"] - 0.05, world.CITY["lon_max"] + 0.05)


class _Base(BaseModel):
    schema_v: int = 1
    ts: str

    @field_validator("ts")
    @classmethod
    def _ts(cls, v: str) -> str:
        parse_iso(v)  # raises on bad format
        return v


class Telemetry(_Base):
    type: Literal["telemetry"]
    vehicle_id: str
    fleet: Literal["copilot", "baseline"]
    lat: float = Field(ge=LAT[0], le=LAT[1])
    lon: float = Field(ge=LON[0], le=LON[1])
    speed_kmph: float = Field(ge=0, le=120)
    odometer_km: float = Field(ge=0)
    soc_pct: float = Field(ge=0, le=100)
    battery_kwh: float = Field(gt=0, le=200)
    pack_voltage_v: float | None = None
    pack_current_a: float | None = None
    pack_temp_c: float = Field(ge=-10, le=80)
    ambient_temp_c: float | None = None
    state: str
    charger_id: Optional[str] = None


class Dispatch(_Base):
    type: Literal["dispatch"]
    vehicle_id: str
    fleet: Literal["copilot", "baseline"]
    route_id: str
    stops_remaining: int = Field(ge=0)
    km_remaining: float = Field(ge=0)
    odometer_km: float = Field(ge=0)
    home_hub: str
    deadline: str
    next_lat: Optional[float] = None
    next_lon: Optional[float] = None


class ChargerStatus(_Base):
    type: Literal["charger_status"]
    charger_id: str
    fleet: Literal["copilot", "baseline"]
    site: str
    lat: float
    lon: float
    power_kw: float = Field(gt=0)
    public: bool
    status: Literal["available", "occupied", "faulted"]
    occupant: Optional[str] = None
    queue_len: int = Field(ge=0)
    tariff_inr_per_kwh: float = Field(ge=0)
    site_cap_kw: Optional[float] = None
    site_active: int = 0
    effective_kw: Optional[float] = None


class Kpi(_Base):
    type: Literal["kpi"]
    fleet: Literal["copilot", "baseline"]

    model_config = {"extra": "allow"}


# kpi events are the simulator's ground truth for the impact panel. They stay on raw-events
# (the gateway reads them there), so the validator checks them but does not forward them.
ROUTES: dict[str, tuple[type[_Base], str | None, str]] = {
    "telemetry": (Telemetry, "telemetry", "vehicle_id"),
    "dispatch": (Dispatch, "dispatch", "vehicle_id"),
    "charger_status": (ChargerStatus, "charger-status", "charger_id"),
    "kpi": (Kpi, None, "fleet"),
}


class Validator:
    name = "validator"
    inputs = ["raw-events"]

    def __init__(self, dedupe_window: int = 5000) -> None:
        self.seen: dict[tuple, None] = {}
        self.window = dedupe_window
        self.stats = {"ok": 0, "bad": 0, "dup": 0}

    def handle(self, topic: str, value: dict) -> Iterable[Out]:
        route = ROUTES.get(value.get("type", ""))
        if route is None:
            self.stats["bad"] += 1
            return [("dead-letter", None, {"reason": "unknown type", "event": value})]
        model, out_topic, key_field = route
        try:
            ev = model.model_validate(value)
        except ValidationError as e:
            self.stats["bad"] += 1
            return [("dead-letter", None, {"reason": e.errors(include_url=False)[0]["msg"],
                                           "field": ".".join(map(str, e.errors()[0]["loc"])),
                                           "event": value})]
        data = ev.model_dump()
        ident = (data["type"], data.get(key_field), data["ts"], data.get("fleet"))
        if data["type"] == "telemetry" and ident in self.seen:
            self.stats["dup"] += 1
            return []
        self.seen[ident] = None
        if len(self.seen) > self.window:
            self.seen.pop(next(iter(self.seen)))
        self.stats["ok"] += 1
        if out_topic is None:
            return []
        return [(out_topic, str(data.get(key_field)), data)]


def main() -> None:
    from .bus import run_processor

    run_processor(Validator())
