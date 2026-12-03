"""The exploratory segment view. It never changes a verdict.

It only shows numbers when the verdict itself is allowed to show numbers, and only
after the planned end. Counts and rates per group, no p-values and no ranges, so it
cannot be read as a second test.
"""

import numpy as np

from data.plan import Plan
from data.rows import SEGMENTS, per_user
from rules.checks import Window
from rules.verdict import evaluate

FINAL_VERDICTS = ("SHIP", "DON'T SHIP", "INCONCLUSIVE")


class Unavailable(Exception):
    """Why no segment view can be given. The message holds no numbers."""


def segment_view(con, experiment_id: str, plan: Plan | None, plan_version, now, segment: str) -> dict:
    if segment not in SEGMENTS:
        raise Unavailable(f"'{segment}' is not a segment this server can split by.")
    if plan is None:
        raise Unavailable("There is no approved plan, so there is nothing to explore.")
    window = Window.of(plan)
    if now < window.end:
        raise Unavailable(
            f"A segment view is only given after the planned end ({window.end:%Y-%m-%d} UTC)."
        )
    verdict = evaluate(con, experiment_id, plan, plan_version, now)
    if verdict.status not in FINAL_VERDICTS:
        raise Unavailable(
            f"The verdict is {verdict.status}, so results are blocked. "
            "A segment view would show them by another route, so it is not given."
        )

    events = list(dict.fromkeys(m.event for m in plan.metrics))
    users = per_user(con, experiment_id, window.start, window.end, events, segment)
    keep = users["groups"] == 1  # users seen in both groups are left out, as in the verdict
    out = []
    for value in sorted(set(users["segment"][keep])):
        here = keep & (users["segment"] == value)
        control = here & (users["variant"] == "control")
        treatment = here & (users["variant"] == "treatment")
        metrics = []
        for metric in plan.metrics:
            column = users["events"][metric.event]
            happened = ~np.isnan(column)
            if metric.kind == "yes_no":
                c = happened[control].mean() if control.any() else None
                t = happened[treatment].mean() if treatment.any() else None
            else:
                c = column[control & happened].mean() if (control & happened).any() else None
                t = column[treatment & happened].mean() if (treatment & happened).any() else None
            metrics.append({
                "name": metric.name,
                "kind": metric.kind,
                "control": None if c is None else round(float(c), 6),
                "treatment": None if t is None else round(float(t), 6),
                "difference": None if c is None or t is None else round(float(t - c), 6),
            })
        out.append({
            "value": str(value),
            "users": {"control": int(control.sum()), "treatment": int(treatment.sum())},
            "metrics": metrics,
        })
    return {"verdict": verdict.status, "segment": segment, "segments": out}
