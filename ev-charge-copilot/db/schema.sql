-- Decision history written by the Condense PostgreSQL output connector (input: max_charge-plan).
-- Run once in your Postgres (e.g. Neon / Supabase SQL editor). Synthetic data only.
CREATE TABLE IF NOT EXISTS charge_plans (
    id              BIGSERIAL PRIMARY KEY,
    vehicle_id      TEXT        NOT NULL,
    ts              TEXT        NOT NULL,   -- ISO-8601 IST string from the event
    action          TEXT        NOT NULL,   -- CONTINUE | CHARGE_NOW | CHARGE_AFTER_ROUTE
    charger_id      TEXT,
    risk            TEXT        NOT NULL,   -- OK | AT_RISK | CRITICAL
    soc_pct         DOUBLE PRECISION,
    km_remaining    DOUBLE PRECISION,
    reason          TEXT,
    inserted_at     TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS charge_plans_vehicle_ts ON charge_plans (vehicle_id, ts);

-- Query for the Condense PostgreSQL connector (fields are taken from each JSON event):
-- INSERT INTO charge_plans (vehicle_id, ts, action, charger_id, risk, soc_pct, km_remaining, reason)
-- VALUES (?, ?, ?, ?, ?, ?, ?, ?)
