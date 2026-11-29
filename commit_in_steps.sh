#!/usr/bin/env bash
# Commit the project in logical steps with YOUR git identity (run once, from the repo root).
set -e
git add LICENSE .gitignore .env.example requirements.txt requirements-dev.txt && git commit -m "Project skeleton: licence, requirements, env template"
git add copilot/__init__.py copilot/config.py copilot/geo.py copilot/bus.py copilot/world.py main.py app.py && git commit -m "Shared config, Kafka/in-memory bus, synthetic city model, entrypoint"
git add copilot/simulator.py && git commit -m "Fleet + charger simulator with copilot and baseline fleets (custom input connector)"
git add copilot/validator.py && git commit -m "Validator transform: schema checks, routing, dead-letter"
git add copilot/battery_state.py copilot/range_check.py && git commit -m "Battery state and range-check transforms"
git add copilot/charge_planner.py copilot/alert_router.py && git commit -m "Charge planner: fleet-wide scoring, reservations, fault re-plan, escalation"
git add copilot/gateway.py local_run.py && git commit -m "Live gateway (WebSocket/SSE/REST) and local in-memory runner"
git add tests evaluate.py docs db .github && git commit -m "Tests, 10-day impact evaluation, CI, architecture diagram"
git add frontend/package.json frontend/package-lock.json frontend/index.html frontend/vite.config.js frontend/src frontend/.env.example && git commit -m "React dashboard: live map, impact, chaos panel, driver view, decision feed"
git add README.md commit_in_steps.sh && git commit -m "README: architecture, deploy guide, impact, limitations, declarations"
git status --short
