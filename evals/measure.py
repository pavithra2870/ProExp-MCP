"""Is the verdict right? Repeated simulations.  python -m evals.measure

Everything here is simulated data. Each run of a case uses its own seed
(the run number), so the whole thing can be repeated exactly.
"""

import argparse
import csv
import json
import os
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np
from scipy.stats import chi2

from data.db import create_tables, load_experiment
from rules import limits
from rules.verdict import evaluate
from sim.generate import METRICS, PLANNED_USERS_PER_GROUP, generate
from sim.scenarios import Scenario
from stats.compare import split_p_value
from stats.planning import required_users_per_group

NOW = datetime(2026, 3, 20, 12, 0)
RESULTS = Path(__file__).resolve().parent / "results"
PLANNED = PLANNED_USERS_PER_GROUP
# Size you would get by forgetting the guardrails when planning
SUCCESS_ONLY = required_users_per_group(METRICS[:1], alpha=0.05, power=0.8)

# 52/48 means treatment loses this share of its users
LOSS_52_48 = 1 - 0.48 / 0.52


def case(number, key, users_per_group=PLANNED, extra_traffic=1.0, **planted):
    return key, (Scenario(key, f"exp-{number}", **planted), users_per_group, extra_traffic)


CASES = dict(
    [
        case(101, "no_effect"),
        case(102, "real_gain", purchase_lift=0.02),
        case(103, "real_gain_guardrails_not_planned_for", SUCCESS_ONLY, purchase_lift=0.02),
        case(104, "refunds_worse_by_exactly_the_limit", purchase_lift=0.02, refund_lift=0.01),
        case(105, "refunds_worse_by_1.5_points", purchase_lift=0.02, refund_lift=0.015),
        case(106, "refunds_worse_by_5_points", purchase_lift=0.02, refund_lift=0.05),
        case(107, "split_52_48", extra_traffic=1 / (1 - LOSS_52_48 / 2),
             treatment_users_lost=LOSS_52_48),
        case(108, "users_in_both_2_percent", users_in_both=0.02),
        case(109, "missing_day", missing_events_day=6),
        case(110, "stale_data", asked_on_day=11, data_days=6),
    ]
)


def one_run(job):
    key, seed = job
    scenario, users_per_group, extra_traffic = CASES[key]
    experiment = generate(scenario, NOW, seed, users_per_group, extra_traffic)
    with duckdb.connect(config={"threads": 1}) as con:
        create_tables(con)
        load_experiment(con, experiment)
        result = evaluate(con, experiment.experiment_id, experiment.plan, 1, NOW)
    faults = [f["fault"] for f in result.allowed_numbers.get("faults", [])]
    return {"case": key, "seed": seed, "status": result.status, "faults": "+".join(faults)}


def split_detection(draws: int, rng) -> list[dict]:
    """How often the split check fires, drawing only the group counts."""
    critical = chi2.isf(limits.SPLIT_P_VALUE, df=1)

    def rate(total, share, n=draws):
        control = rng.binomial(total, share, n)
        statistic = (control - total / 2) ** 2 * 4 / total
        return float((statistic > critical).mean())

    # The shortcut above must agree with the check the server uses.
    for control in range(5700, 6100):
        server = split_p_value(
            {"control": control, "treatment": 11724 - control},
            {"control": 0.5, "treatment": 0.5},
        )
        assert (server < limits.SPLIT_P_VALUE) == ((control - 5862) ** 2 * 4 / 11724 > critical)

    rows = []
    for total in (2_000, 5_000, 2 * PLANNED, 50_000):
        # smallest imbalance, in steps of 0.1 point, caught in at least 95% of draws
        smallest = next(
            s / 1000 for s in range(501, 700) if rate(total, s / 1000) >= 0.95
        )
        row = {"total_users": total, "smallest_share_caught_95pct": smallest}
        for share in (0.51, 0.52, 0.53, 0.55):
            row[f"caught_{round(share * 100)}_{round(100 - share * 100)}"] = rate(total, share)
        row["false_alarm_healthy"] = rate(total, 0.5, 1_000_000)
        rows.append(row)
    return rows


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=2000)
    parser.add_argument("--workers", type=int, default=os.cpu_count())
    args = parser.parse_args()
    RESULTS.mkdir(exist_ok=True)

    jobs = [(key, seed) for key in CASES for seed in range(args.runs)]
    with ProcessPoolExecutor(args.workers) as pool:
        runs = list(pool.map(one_run, jobs, chunksize=20))
    write_csv(RESULTS / "verdict_runs.csv", runs)

    summary = {}
    for key in CASES:
        mine = [r for r in runs if r["case"] == key]
        summary[key] = {
            "runs": len(mine),
            "users_per_group_planned": CASES[key][1],
            "verdicts": dict(Counter(r["status"] for r in mine)),
            "faults": dict(Counter(r["faults"] for r in mine if r["faults"])),
        }
        print(f"{key:<40}{summary[key]['verdicts']}  {summary[key]['faults']}")

    splits = split_detection(20_000, np.random.default_rng(0))
    write_csv(RESULTS / "split_detection.csv", splits)
    for row in splits:
        print(row)
    (RESULTS / "summary.json").write_text(
        json.dumps({"verdicts": summary, "split_detection": splits}, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
