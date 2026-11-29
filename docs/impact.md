# Impact: copilot vs baseline (simulated)

Both fleets drive identical routes from identical seeds. Baseline rule: below 20% SoC, go to the home hub and charge to 80%. Copilot: follows the pipeline's charge plans. All data is synthetic; see README for model assumptions.

### Normal day (10 simulated days, 15 vs 15 vehicles)

| Metric | Copilot mean (min–max) | Baseline mean (min–max) | Change |
| --- | --- | --- | --- |
| Strandings (vehicles at 0%) | 0.0 (0.0–0.0) | 0.0 (0.0–0.0) | same |
| Deliveries on time (%) | 96.4 (87.6–100.0) | 80.9 (70.7–89.0) | +15.5 pts |
| Avg wait per charge (min) | 0.3 (0.0–2.6) | 166.4 (75.7–251.2) | -100% |
| Total queue time (min) | 1 (0–13) | 1659 (530–3014) | -100% |
| Charging sessions | 6.5 (3.0–10.0) | 9.5 (7.0–12.0) | -32% |
| Energy cost incl. overnight top-up (INR) | 707 (624–850) | 1012 (950–1087) | -30% |
| Km driven | 821 (774–867) | 856 (792–928) | -4% |

### Stress day: heatwave, two charger faults, 4 extra routes (10 simulated days, 15 vs 15 vehicles)

| Metric | Copilot mean (min–max) | Baseline mean (min–max) | Change |
| --- | --- | --- | --- |
| Strandings (vehicles at 0%) | 0.0 (0.0–0.0) | 0.0 (0.0–0.0) | same |
| Deliveries on time (%) | 90.6 (80.4–97.5) | 76.8 (67.4–85.6) | +13.8 pts |
| Avg wait per charge (min) | 0.8 (0.0–5.2) | 193.0 (128.4–277.2) | -100% |
| Total queue time (min) | 13 (0–78) | 2508 (1669–3881) | -99% |
| Charging sessions | 15.8 (11.0–23.0) | 12.9 (11.0–14.0) | +22% |
| Energy cost incl. overnight top-up (INR) | 959 (856–1189) | 1108 (1026–1205) | -13% |
| Km driven | 984 (927–1047) | 945 (859–1028) | +4% |
