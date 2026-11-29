"""The synthetic city: hubs, chargers and tariffs. All values are invented for the demo."""
from __future__ import annotations

from dataclasses import dataclass

# Rough bounding box around Pune (synthetic routes stay inside it)
CITY = {"name": "Pune", "lat_min": 18.45, "lat_max": 18.62, "lon_min": 73.76, "lon_max": 73.96}

HUBS = {
    "Hub 1": (18.5308, 73.8475),
    "Hub 2": (18.5590, 73.9070),
}


@dataclass(frozen=True)
class ChargerSpec:
    charger_id: str
    site: str
    lat: float
    lon: float
    power_kw: float
    public: bool


CHARGERS: list[ChargerSpec] = [
    ChargerSpec("CH-HUB1-01", "Hub 1", 18.5308, 73.8475, 3.3, False),
    ChargerSpec("CH-HUB1-02", "Hub 1", 18.5309, 73.8476, 3.3, False),
    ChargerSpec("CH-HUB1-03", "Hub 1", 18.5310, 73.8477, 3.3, False),
    ChargerSpec("CH-HUB2-01", "Hub 2", 18.5590, 73.9070, 3.3, False),
    ChargerSpec("CH-HUB2-02", "Hub 2", 18.5591, 73.9071, 3.3, False),
    ChargerSpec("CH-PUB-01", "Kothrud public", 18.5074, 73.8077, 7.2, True),
    ChargerSpec("CH-PUB-02", "Hadapsar public", 18.5089, 73.9260, 7.2, True),
    ChargerSpec("CH-PUB-03", "Aundh public", 18.5590, 73.8075, 7.2, True),
    ChargerSpec("CH-PUB-04", "Swargate public", 18.5018, 73.8636, 7.2, True),
]

# Hub grid connections are smaller than the sum of their chargers (synthetic). When more
# chargers are busy than the connection allows, every charger at that site slows down.
SITE_CAP_KW = {"Hub 1": 6.6, "Hub 2": 5.0}

BATTERY_KWH = 8.0          # e-3W cargo pack (synthetic)
BASE_WH_PER_KM = 58.0      # at 25 km/h, 30 degC pack, typical load


def tariff_inr_per_kwh(hour: float, public: bool) -> float:
    """Synthetic time-of-day tariff. Public fast chargers charge a flat premium."""
    if public:
        return 18.0
    if 18 <= hour < 22:
        return 9.5   # evening peak
    if hour >= 22 or hour < 6:
        return 5.5   # night off-peak
    if 6 <= hour < 9:
        return 8.5   # morning shoulder
    return 7.5       # day


def ambient_temp_c(hour: float, heatwave: bool) -> float:
    """Simple daily curve peaking around 15:00."""
    import math

    base = 26 + 8 * math.sin(math.pi * (hour - 9) / 12) if 9 <= hour <= 21 else 26
    return base + (8 if heatwave else 0)
