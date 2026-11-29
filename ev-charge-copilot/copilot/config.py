"""Runtime configuration, read only from environment variables.

Condense injects settings as ENVs. The exact names Condense uses are not documented
publicly, so every setting accepts several common aliases. Confirm the real names in
the Condense IDE template (plan step 0.4) and set whichever one applies.
No secret values ever live in this repo.
"""
from __future__ import annotations

import os


def env(*names: str, default: str | None = None) -> str | None:
    """Return the first non-empty env var among `names`, else `default`."""
    for name in names:
        value = os.getenv(name)
        if value not in (None, ""):
            return value
    return default


APP = env("APP", default="local")
TEAM_PREFIX = env("TEAM_PREFIX", "KAFKA_TOPIC_PREFIX", default="max_")   # include the separator: "max_"
CONSUMER_GROUP = env("KAFKA_CONSUMER_GROUP", "CONSUMER_GROUP", default=None) or f"{TEAM_PREFIX}ev-copilot"

KAFKA = {
    "bootstrap": env("KAFKA_BOOTSTRAP_SERVERS", "KAFKA_BOOTSTRAP_SERVER", "BOOTSTRAP_SERVERS",
                     "KAFKA_BROKERS", default="localhost:9092"),
    "security_protocol": env("KAFKA_SECURITY_PROTOCOL", "SECURITY_PROTOCOL", default=None),
    "sasl_mechanism": env("KAFKA_SASL_MECHANISM", "SASL_MECHANISM", default=None),
    "username": env("KAFKA_USERNAME", "KAFKA_SASL_USERNAME", "SASL_USERNAME", default=None),
    "password": env("KAFKA_PASSWORD", "KAFKA_SASL_PASSWORD", "SASL_PASSWORD", default=None),
    "offset_reset": env("KAFKA_OFFSET_RESET", default="latest"),
}


def topic(suffix: str) -> str:
    """Full topic name for a logical topic, e.g. 'raw-events' -> 'max_raw-events'.

    TEAM_PREFIX includes its separator. Override any single topic with TOPIC_<SUFFIX>,
    e.g. TOPIC_RAW_EVENTS=max_raw.
    """
    override = os.getenv("TOPIC_" + suffix.upper().replace("-", "_"))
    return override or f"{TEAM_PREFIX}{suffix}"


def group(name: str) -> str:
    """Consumer group per stage. Must start with the team prefix (cluster ACL)."""
    return f"{CONSUMER_GROUP}-{name}"


# Simulator settings
SIM_SPEED = float(env("SIM_SPEED", default="60"))          # simulated seconds per real second
SIM_TICK_S = float(env("SIM_TICK_S", default="1"))         # real seconds between ticks
SIM_VEHICLES_PER_FLEET = int(env("SIM_VEHICLES_PER_FLEET", default="15"))
SIM_SEED = int(env("SIM_SEED", default="42"))
SIM_AUTO_RESTART = env("SIM_AUTO_RESTART", default="1") == "1"
# Starting state of charge range. Lower values = busier chargers (use 20-55 for a lively demo).
SIM_SOC_MIN = float(env("SIM_SOC_MIN", default="32"))
SIM_SOC_MAX = float(env("SIM_SOC_MAX", default="80"))

# Gateway settings
PORT = int(env("PORT", "GATEWAY_PORT", default="8000"))
CORS_ORIGINS = [o.strip() for o in env("CORS_ORIGINS", default="*").split(",") if o.strip()]
SCENARIO_TOKEN = env("SCENARIO_TOKEN", default=None)   # if set, POST /scenario needs header X-Scenario-Token
