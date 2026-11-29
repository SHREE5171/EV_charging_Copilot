"""Impact evaluation: run N simulated days with and without stress, compare fleets.

  python evaluate.py --days 10        # writes docs/impact.md and docs/impact.json

Both fleets drive identical routes from identical random seeds; only the charging
decisions differ. All data is synthetic.
"""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

from local_run import build

STRESS = {  # simulated minute after 08:00 -> command (same for both fleets)
    0: {"cmd": "heatwave", "on": True},
    180: {"cmd": "charger_fault", "target": "auto"},
    240: {"cmd": "extra_route", "count": 4},
    300: {"cmd": "charger_fault", "target": "auto"},
}
METRICS = [
    ("strandings", "Strandings (vehicles at 0%)", "{:.1f}", "lower"),
    ("on_time_pct", "Deliveries on time (%)", "{:.1f}", "higher"),
    ("avg_queue_min", "Avg wait per charge (min)", "{:.1f}", "lower"),
    ("queue_min_total", "Total queue time (min)", "{:.0f}", "lower"),
    ("charge_sessions", "Charging sessions", "{:.1f}", "lower"),
    ("energy_cost_inr", "Energy cost incl. overnight top-up (INR)", "{:.0f}", "lower"),
    ("km_driven", "Km driven", "{:.0f}", "lower"),
]


def run_day(seed: int, stress: bool) -> dict:
    bus, sim = build(15, seed)
    minute = 0
    while not sim.finished:
        if stress and minute in STRESS:
            bus.publish("scenario-cmds", None, STRESS[minute])
            bus.drain()
        bus.publish_many(sim.step(60))
        bus.drain()
        minute += 1
    return {"copilot": sim.kpis("copilot"), "baseline": sim.kpis("baseline")}


def summarise(days: list[dict]) -> dict:
    out = {}
    for key, *_ in METRICS:
        out[key] = {}
        for fleet in ("copilot", "baseline"):
            vals = [d[fleet][key] for d in days]
            out[key][fleet] = {"mean": statistics.mean(vals), "min": min(vals), "max": max(vals)}
    return out


def table(title: str, s: dict, n: int) -> str:
    lines = [f"### {title} ({n} simulated days, 15 vs 15 vehicles)", "",
             "| Metric | Copilot mean (min–max) | Baseline mean (min–max) | Change |", "| --- | --- | --- | --- |"]
    for key, label, fmt, better in METRICS:
        c, b = s[key]["copilot"], s[key]["baseline"]
        rng = lambda x: f"{fmt.format(x['mean'])} ({fmt.format(x['min'])}–{fmt.format(x['max'])})"
        if key == "on_time_pct":
            change = f"{c['mean'] - b['mean']:+.1f} pts"
        elif b["mean"]:
            delta = (c["mean"] - b["mean"]) / b["mean"] * 100
            change = f"{delta:+.0f}%"
        else:
            change = "same" if c["mean"] == b["mean"] else f"{c['mean'] - b['mean']:+.1f}"
        lines.append(f"| {label} | {rng(c)} | {rng(b)} | {change} |")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=10)
    a = ap.parse_args()
    seeds = [1000 + i for i in range(a.days)]
    normal = [run_day(s, False) for s in seeds]
    stress = [run_day(s, True) for s in seeds]
    res = {"normal": summarise(normal), "stress": summarise(stress), "seeds": seeds}
    Path("docs").mkdir(exist_ok=True)
    Path("docs/impact.json").write_text(json.dumps(res, indent=2))
    # compact copy for the dashboard's "10-day evaluation" card
    pick = lambda part: {k: {f: round(v[f]["mean"], 1) for f in v} for k, v in res[part].items()}
    Path("frontend/src/impact.json").write_text(json.dumps({"days": a.days, "normal": pick("normal"),
                                                            "stress": pick("stress")}, indent=2))
    md = ["# Impact: copilot vs baseline (simulated)", "",
          "Both fleets drive identical routes from identical seeds. Baseline rule: below 20% SoC, "
          "go to the home hub and charge to 80%. Copilot: follows the pipeline's charge plans. "
          "All data is synthetic; see README for model assumptions.", "",
          table("Normal day", res["normal"], a.days), "",
          table("Stress day: heatwave, two charger faults, 4 extra routes", res["stress"], a.days), ""]
    Path("docs/impact.md").write_text("\n".join(md))
    print("\n".join(md))
