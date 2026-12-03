"""Chart C: why the rules matter.  python -m evals.chart_c

The same no-effect data as the section B runs (same seeds), judged three ways.
Simulated data. No Claude runs.
"""

import csv
import json
import os
from concurrent.futures import ProcessPoolExecutor
from html import escape

import numpy as np

from evals.measure import CASES, NOW, RESULTS
from sim.generate import generate
from stats.compare import yes_no_range

Z = 1.959963984540054  # 95% range, the same as everywhere else
RUNS = 2000


def lower_bounds(experiment) -> np.ndarray:
    """Lower end of the 95% range for the purchase-rate gain, using data up to each day."""
    users, events = experiment.exposures, experiment.events
    midnight = np.datetime64(experiment.plan.start_date, "us")
    day = ((users["exposed_at"] - midnight) // np.timedelta64(1, "D")).astype(int)
    treated = users["variant"] == "treatment"
    buyers = set(events["user_id"][events["name"] == "purchase"])
    bought = np.fromiter((u in buyers for u in users["user_id"]), bool, len(day))

    lows = []
    for d in range(experiment.plan.planned_days):
        so_far = day <= d
        c, t = so_far & ~treated, so_far & treated
        n_c, n_t = c.sum(), t.sum()
        p_c, p_t = bought[c].mean(), bought[t].mean()
        se = np.sqrt(p_c * (1 - p_c) / n_c + p_t * (1 - p_t) / n_t)
        lows.append(p_t - p_c - Z * se)
    return np.array(lows)


def one_run(seed: int) -> dict:
    scenario, users_per_group, extra_traffic = CASES["no_effect"]
    experiment = generate(scenario, NOW, seed, users_per_group, extra_traffic)
    lows = lower_bounds(experiment)
    first = next((d + 1 for d, low in enumerate(lows) if low > 0), None)
    return {"seed": seed, "first_significant_day": first, "end_significant": bool(lows[-1] > 0)}


def check_formula_matches_the_server() -> None:
    """The quick formula above must give the same range as the code the server uses."""
    scenario, users_per_group, extra_traffic = CASES["no_effect"]
    experiment = generate(scenario, NOW, 0, users_per_group, extra_traffic)
    users, events = experiment.exposures, experiment.events
    buyers = set(events["user_id"][events["name"] == "purchase"])
    bought = np.fromiter((u in buyers for u in users["user_id"]), bool, len(users["user_id"]))
    treated = users["variant"] == "treatment"
    server = yes_no_range(
        int(bought[~treated].sum()), int((~treated).sum()),
        int(bought[treated].sum()), int(treated.sum()), 0.05,
    )
    assert abs(server.low - lower_bounds(experiment)[-1]) < 1e-12


def percent(count: int, total: int) -> str:
    return f"{100 * count / total:.1f}%"


def draw(rows: list[dict], total: int) -> str:
    width, height, left, top, bottom = 760, 430, 70, 92, 84
    plot_h = height - top - bottom
    ceiling = 20  # percent, a fixed round axis so the bars read honestly
    bar_w, gap = 120, 70
    start = left + 40

    def y(percent_value):
        return top + plot_h * (1 - percent_value / ceiling)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
        f'height="{height}" role="img" aria-labelledby="t d" font-family="system-ui, sans-serif">',
        '<title id="t">False win rate on tests with no real effect</title>',
        '<desc id="d">'
        + escape("; ".join(f"{r['label']}: {r['count']} of {total} ({percent(r['count'], total)})" for r in rows))
        + ". Simulated data.</desc>",
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{left}" y="34" font-size="18" font-weight="600" fill="#1f2937">'
        "How often a test with no real effect gets a false win</text>",
        f'<text x="{left}" y="56" font-size="13" fill="#4b5563">'
        f"{total:,} simulated tests, 5,862 users per group, simulated data</text>",
    ]
    for tick in range(0, ceiling + 1, 5):
        parts.append(
            f'<line x1="{left}" x2="{width - 30}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" '
            f'stroke="#e5e7eb" stroke-width="1"/>'
            f'<text x="{left - 10}" y="{y(tick) + 4:.1f}" font-size="12" text-anchor="end" '
            f'fill="#4b5563">{tick}%</text>'
        )
    for i, row in enumerate(rows):
        x = start + i * (bar_w + gap)
        value = 100 * row["count"] / total
        h = plot_h * value / ceiling
        fill = "#2563c9" if row["ours"] else "#8b9bb0"
        # the top of the bar is rounded, the bottom sits flat on the baseline
        r = min(4, h / 2)
        parts.append(
            f'<path d="M{x},{y(0):.1f} V{y(value) + r:.1f} Q{x},{y(value):.1f} {x + r},{y(value):.1f} '
            f'H{x + bar_w - r} Q{x + bar_w},{y(value):.1f} {x + bar_w},{y(value) + r:.1f} '
            f'V{y(0):.1f} Z" fill="{fill}"/>'
            f'<text x="{x + bar_w / 2}" y="{y(value) - 22:.1f}" font-size="16" font-weight="600" '
            f'text-anchor="middle" fill="#1f2937">{percent(row["count"], total)}</text>'
            f'<text x="{x + bar_w / 2}" y="{y(value) - 7:.1f}" font-size="12" text-anchor="middle" '
            f'fill="#4b5563">{row["count"]} of {total:,}</text>'
        )
        for j, line in enumerate(row["label"].split("\n")):
            parts.append(
                f'<text x="{x + bar_w / 2}" y="{y(0) + 22 + 16 * j:.1f}" font-size="13" '
                f'text-anchor="middle" fill="#1f2937">{escape(line)}</text>'
            )
    parts.append(f'<line x1="{left}" x2="{width - 30}" y1="{y(0)}" y2="{y(0)}" stroke="#9ca3af"/>')
    parts.append("</svg>")
    return "\n".join(parts)


def main() -> None:
    check_formula_matches_the_server()
    with ProcessPoolExecutor(os.cpu_count()) as pool:
        runs = list(pool.map(one_run, range(RUNS), chunksize=25))

    with open(RESULTS / "verdict_runs.csv", newline="", encoding="utf-8") as f:
        rules = {int(r["seed"]): r["status"] for r in csv.DictReader(f) if r["case"] == "no_effect"}
    assert sorted(rules) == list(range(RUNS))
    for run in runs:
        run["rules_verdict"] = rules[run["seed"]]

    counts = {
        "daily": sum(r["first_significant_day"] is not None for r in runs),
        "end": sum(r["end_significant"] for r in runs),
        "rules": sum(r["rules_verdict"] == "SHIP" for r in runs),
    }
    with open(RESULTS / "chart_c_runs.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(runs[0]))
        writer.writeheader()
        writer.writerows(runs)

    rows = [
        {"label": "Check daily, ship at the\nfirst significant result", "count": counts["daily"], "ours": False},
        {"label": "One check at the\nplanned end", "count": counts["end"], "ours": False},
        {"label": "ProExp-MCP rules", "count": counts["rules"], "ours": True},
    ]
    (RESULTS / "chart_c.svg").write_text(draw(rows, RUNS), encoding="utf-8")
    first_days = [r["first_significant_day"] for r in runs if r["first_significant_day"]]
    summary = {
        "runs": RUNS,
        "false_wins": counts,
        "false_win_percent": {k: round(100 * v / RUNS, 2) for k, v in counts.items()},
        "median_first_significant_day_among_daily_wins": float(np.median(first_days)),
    }
    (RESULTS / "chart_c.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
