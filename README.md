# EV Charge Copilot

**Real-time range and charging orchestration for electric last-mile fleets, streaming on Condense.**
**Live dashboard:** https://ev-charging-copilot.vercel.app

Built for Configure 2026 (Zeliot × Bosch MPS) · Track: EV battery & charging intelligence + own idea (India-aware charging)

![ci](https://github.com/SHREE5171/EV_charging_Copilot/actions/workflows/ci.yml/badge.svg)

> All vehicle, charger, tariff and route data in this project is **synthetic**. Nothing controls a real vehicle or charger.

## The problem

An operations manager runs ~30 electric three-wheelers (e-3W) delivering parcels across Pune from two hubs.
Every day three things go wrong:

1. Drivers discover mid-route that they cannot finish on the charge they have.
2. Low-battery vehicles all return to the same hub charger at once and queue for hours, while public chargers sit idle. The hub's grid connection cannot even run all its chargers at full power.
3. When a charger breaks or a heatwave hits (hot packs drain faster), nobody re-plans until drivers start calling.

## What the copilot does, live

Every few seconds, for every vehicle, the pipeline answers: **will this vehicle finish today's route, and if not, where should it charge so the fleet does not pile up?**

| Stage | What it does |
| --- | --- |
| **Battery state** | Learns each vehicle's real consumption (Wh/km, moving average) from the stream; flags heat stress (pack ≥ 45 °C or rising > 1 °C/min) |
| **Range check** | Predicted range (10% energy reserve + 8% pack floor, +8% consumption when hot) vs km left on the route → OK / AT_RISK / CRITICAL with a plain-English reason |
| **Charge planner** | Fleet-wide: scores every reachable charger by detour + expected wait (live queue **plus its own reservations**) + charging time at the power actually available (hub grid caps) + tariff. Reserves the slot so two vehicles are never sent to the same one. Re-plans everyone affected within one message when a charger faults |
| **India-aware twist** | Vehicles that can finish with their reserve intact are told to **finish the route and charge after 22:00 at the off-peak tariff** instead of stopping mid-route; hub grid caps are respected (smart charging) |
| **Escalation** | A vehicle CRITICAL for 15+ simulated minutes is marked `escalated` in `max_alerts` |

The dashboard shows the live map, every decision with its reason, a driver view, a chaos panel to inject events, and the impact versus a baseline fleet.

## Architecture

```mermaid
flowchart LR
  subgraph C["Condense workspace (team prefix max_)"]
    SIM["Fleet simulator<br/>custom input"] -->|max_raw-events| VAL["Validator<br/>custom transform"]
    VAL -->|max_telemetry| BAT["Battery state<br/>custom transform"]
    VAL -->|max_dispatch| RNG["Range check<br/>custom transform"]
    BAT -->|max_vehicle-state| RNG
    VAL -->|max_charger-status| PLN["Charge planner<br/>custom transform"]
    RNG -->|max_vehicle-risk| PLN
    PLN -->|"max_charge-plan (CRITICAL)"| ALR["Alert router<br/>custom transform"]
    ALR -->|max_alerts| GW["Live gateway<br/>custom output, HTTPS"]
    PLN -->|max_charge-plan| GW
    PLN -. "max_charge-plan (closed loop)" .-> SIM
    VAL -->|max_dead-letter| GW
    GW -. max_scenario-cmds .-> SIM
  end
  GW <-->|"WebSocket / SSE + POST /scenario"| UI["React dashboard<br/>Vercel"]
```

Source: [docs/architecture.mmd](docs/architecture.mmd)

Every backend stage runs on **Condense**; only the React dashboard is hosted outside (Vercel).

| Condense component | Type | Code | Reads | Writes |
| --- | --- | --- | --- | --- |
| ev-simulator | Custom **input** connector | `copilot/simulator.py` | charge-plan, scenario-cmds | raw-events |
| ev-validator | Custom transform | `copilot/validator.py` | raw-events | telemetry, dispatch, charger-status, dead-letter |
| ev-battery-state | Custom transform | `copilot/battery_state.py` | telemetry | vehicle-state |
| ev-range-check | Custom transform | `copilot/range_check.py` | vehicle-state, dispatch | vehicle-risk |
| ev-charge-planner | Custom transform | `copilot/charge_planner.py` | vehicle-risk, charger-status | charge-plan |
| ev-alert-router | Custom transform | `copilot/alert_router.py` (rule `risk == CRITICAL`) | charge-plan | alerts |
| ev-gateway | Custom **output** connector (Expose HTTPS) | `copilot/gateway.py` | vehicle-state, charger-status, charge-plan, alerts, dead-letter, raw-events (KPI events) | scenario-cmds |

All topics use the `max_` prefix (10 topics, the organiser's cap). Every message is JSON with `schema_v`, an IST timestamp, and is keyed by `vehicle_id` or `charger_id` so each vehicle's events stay ordered. Stages keep their state in memory and rebuild it from the live stream (consumers start at the latest offset), so any stage can be restarted during the demo.

**Closed loop:** the simulator runs two identical fleets on identical routes and seeds. The `copilot` fleet obeys `max_charge-plan`; the `baseline` fleet uses the common rule "below 20%, go to the home hub and charge to 80%". Chaos commands hit both fleets equally.

## Impact (simulated)

`python evaluate.py --days 10` (full table in [docs/impact.md](docs/impact.md)):

| Stress day (heatwave, 2 charger faults, extra orders), mean of 10 days | Copilot | Baseline |
| --- | --- | --- |
| Deliveries on time | **90.6%** | 76.8% |
| Average wait per charge | **0.8 min** | 193 min |
| Total queue time per day | **13 min** | 2,508 min |
| Energy cost per day (15 vehicles, incl. overnight top-up) | **₹959** | ₹1,108 |
| Strandings | 0 | 0 |

On normal days: on time 96.4% vs 80.9%, energy cost −30%. Trade-off we accept: in a busier variant (`SIM_SOC_MIN=20 SIM_SOC_MAX=55`) the copilot uses more, shorter charging sessions and can cost slightly more on stress days, while still cutting queues by ~97%.

## Run it locally (no Kafka needed)

```bash
pip install -r requirements-dev.txt
python -m pytest -q                 # 13 tests: units + an end-to-end simulated day + gateway API
python local_run.py --fast          # one simulated day as fast as possible, prints KPIs
python evaluate.py --days 10        # impact table -> docs/impact.md
python local_run.py --serve         # live pipeline + gateway on http://localhost:8000

cd frontend && npm install
VITE_GATEWAY_URL=http://localhost:8000 npm run dev   # dashboard on http://localhost:5173
```

`local_run.py` wires the **same processor classes** that run on Condense to an in-memory bus; only the transport differs.

## Deploy on Condense

One repo, one codebase: every Condense app points at this repo and branch, and the `APP` environment variable selects the stage. Condense builds from `requirements.txt`; the entrypoint is `main.py` (`app.py` is an alias).

For each app: **Applications → Create Application → this repo → add ENVs → Build → test with the Subscribe tester → Publish (type below) → add to pipeline → Deploy.**

| App | APP | Publish as | Extra |
| --- | --- | --- | --- |
| ev-simulator | `simulator` | Input connector | `SIM_SPEED=60` (1 simulated minute per second) |
| ev-validator | `validator` | Custom transform | |
| ev-battery-state | `battery-state` | Custom transform | |
| ev-range-check | `range-check` | Custom transform | |
| ev-charge-planner | `charge-planner` | Custom transform | |
| ev-alert-router | `alert-router` | Custom transform | input `max_charge-plan`, rule `risk == CRITICAL` → `max_alerts` |
| ev-gateway | `gateway` | Output connector | Expose HTTPS on; listens on `$PORT`; `CORS_ORIGINS`, `SCENARIO_TOKEN` |

Environment variables (names only, see `.env.example`; never commit values):

`APP, TEAM_PREFIX=max_, KAFKA_BOOTSTRAP_SERVERS, KAFKA_SECURITY_PROTOCOL, KAFKA_SASL_MECHANISM, KAFKA_USERNAME, KAFKA_PASSWORD, KAFKA_CONSUMER_GROUP, PORT, CORS_ORIGINS, SCENARIO_TOKEN, SIM_SPEED, SIM_VEHICLES_PER_FLEET, SIM_SEED, SIM_SOC_MIN, SIM_SOC_MAX`

Each stage joins its own consumer group, `<KAFKA_CONSUMER_GROUP>-<stage>`, so stages never steal each other's messages.

### Frontend on Vercel

Import the repo → Root directory `frontend` → Framework Vite → env `VITE_GATEWAY_URL=<gateway HTTPS URL>` (and `VITE_SCENARIO_TOKEN` if set) → Deploy.
The dashboard connects by WebSocket (`/ws`), falls back to Server-Sent Events (`/stream`), then polling (`/snapshot`).

## Gateway API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | liveness + current simulated time |
| GET | `/snapshot` | full current picture (vehicles, chargers, plans, KPIs, alerts) |
| WS | `/ws` | snapshot pushed every second while data changes |
| GET | `/stream` | the same over Server-Sent Events |
| POST | `/scenario` | `{"cmd": "charger_fault", "target": "auto"}`; also `charger_restore`, `heatwave` (`on`), `extra_route` (`count`), `corrupt` (`count`), `reset` |

## Simulation model and assumptions

Synthetic city around Pune: 2 hubs (3 + 2 chargers at 3.3 kW, grid caps 6.6 kW and 5.0 kW) and 4 public chargers at 7.2 kW. e-3W cargo pack 8 kWh, base consumption 58 Wh/km rising with speed and pack temperature, routes of 10–16 stops (≈55 km). Tariffs (synthetic): hub ₹7.5/kWh day, ₹9.5 evening peak (18–22 h), ₹5.5 night; public ₹18/kWh. These are order-of-magnitude assumptions for illustration, not calibrated to any OEM; for context on Indian e-3W cargo economics and charging see [WRI India](https://wri-india.org/node/41815) and [AEEE, Charging India's Two- and Three-Wheeler Transport](https://shaktifoundation.in/wp-content/uploads/2022/01/Full-Report_Charging-Indias-Two-Three-Wheeler-Transport-1.pdf).

## Known limitations (honest list)

- Data and impact numbers come from our own simulator, not a real fleet. Both fleets share identical routes and seeds so the comparison is fair, but absolute numbers depend on assumptions above.
- State is in memory per stage; after a restart a stage needs about a minute of stream to rebuild (by design, given 30-minute topic retention).
- Routing uses straight-line distance × 1.3 instead of a road network.
- The planner is a greedy scorer with reservations, not a global optimiser.
- `SCENARIO_TOKEN` in the browser bundle is a demo guard, not real authentication.

## Declarations

- **AI tools:** Claude (Anthropic) was used for planning, code generation, tests and documentation, under the team's direction and review. Condense's Vapr assistant was used to answer platform questions.
- **Libraries:** confluent-kafka (Apache-2.0), pydantic (MIT), FastAPI (MIT), Uvicorn (BSD-3), React (MIT), Leaflet (BSD-2), react-leaflet (Hippocratic-2.1), Vite (MIT). Map tiles © OpenStreetMap contributors.
- **Pre-built code:** none for the backend; the frontend uses no template.
- **Outside help:** Configure 2026 mentors on Discord for platform questions.

## Licence

MIT, see [LICENSE](LICENSE).
