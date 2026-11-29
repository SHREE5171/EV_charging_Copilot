-- Show these in the demo video.
-- 1. Decisions per charger today
SELECT charger_id, COUNT(*) AS vehicles_sent
FROM charge_plans WHERE action = 'CHARGE_NOW' GROUP BY charger_id ORDER BY vehicles_sent DESC;

-- 2. Every re-route caused by a charger fault, with the reason
SELECT ts, vehicle_id, charger_id, reason FROM charge_plans
WHERE reason LIKE '%faulted%' ORDER BY ts;

-- 3. Timeline of one vehicle's risk
SELECT ts, risk, action, soc_pct, km_remaining FROM charge_plans
WHERE vehicle_id = 'EV-C-07' ORDER BY ts;
