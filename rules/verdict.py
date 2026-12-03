"""The verdict rules, checked in order. The first that applies wins.

When a verdict says results are blocked, the numbers are never put in the answer.
"""

from dataclasses import asdict, dataclass
from datetime import timedelta

import numpy as np
from pydantic import BaseModel

from data.plan import Metric, Plan
from data.rows import per_user
from rules import limits
from rules.checks import Window, check_data
from stats.compare import Range, number_range, yes_no_range
from stats.planning import success_alpha

NEXT_STEPS = {
    "uneven_split": "Check redirects, bot filtering and exposure logging by group.",
    "users_in_both_groups": "Check how users are assigned to groups.",
    "missing_day": "Check event logging for those days and groups.",
    "stale_data": "Check that the data load is still running.",
}


class Result(BaseModel):
    status: str
    reasons: list[str]
    allowed_numbers: dict
    next_step: str
    plan_version: int | None


@dataclass(frozen=True)
class Judged:
    """One metric, its range, and what that range means."""

    metric: Metric
    values: Range

    def gain(self):
        """The range turned so that above zero always means better."""
        low, high = self.values.low, self.values.high
        if low is None:
            return float("-inf"), float("inf")
        return (low, high) if self.metric.good_direction == "up" else (-high, -low)

    @property
    def clearly_better(self):
        return self.gain()[0] > 0

    @property
    def clearly_worse(self):
        return self.gain()[1] < 0

    @property
    def within_limit(self):
        return self.gain()[0] > -self.metric.limit

    @property
    def beyond_limit(self):
        return self.gain()[1] < -self.metric.limit

    def numbers(self):
        return {"name": self.metric.name, "role": self.metric.role, **asdict(self.values)}

    def range_text(self):
        if self.values.low is None:
            return "no range can be worked out"
        low, high = self.values.low, self.values.high
        if self.metric.kind == "yes_no":
            return f"difference range {100 * low:+.2f} to {100 * high:+.2f} points"
        return f"difference range {low:+.2f} to {high:+.2f}"


def _measure(metrics, users, alphas) -> list[Judged]:
    """Compare the groups on each metric, leaving out users seen in both."""
    clean = users["groups"] == 1
    control = clean & (users["variant"] == "control")
    treatment = clean & (users["variant"] == "treatment")
    judged = []
    for metric, alpha in zip(metrics, alphas):
        column = users["events"][metric.event]
        happened = ~np.isnan(column)
        if metric.kind == "yes_no":
            values = yes_no_range(
                int(happened[control].sum()), int(control.sum()),
                int(happened[treatment].sum()), int(treatment.sum()),
                alpha,
            )
        else:
            values = number_range(column[control & happened], column[treatment & happened], alpha)
        judged.append(Judged(metric, values))
    return judged


def _users(con, experiment_id, plan, cutoff):
    events = list(dict.fromkeys(m.event for m in plan.metrics))
    return per_user(con, experiment_id, Window.of(plan).start, cutoff, events)


def _serious_harm(con, experiment_id, plan, now):
    """Look at the guardrails on each safety day that has passed."""
    guardrails = [m for m in plan.metrics if m.role == "guardrail"]
    if not guardrails or not plan.safety_look_days:
        return None, []
    strict = plan.alpha / len(plan.safety_look_days)
    window = Window.of(plan)
    for day in sorted(plan.safety_look_days):
        cutoff = window.start + timedelta(days=day)
        if now < cutoff:
            break
        users = _users(con, experiment_id, plan, cutoff)
        harmed = [
            j for j in _measure(guardrails, users, [strict] * len(guardrails)) if j.beyond_limit
        ]
        if harmed:
            return day, harmed
    return None, []


def evaluate(con, experiment_id: str, plan: Plan | None, plan_version: int | None, now) -> Result:
    def result(status, reasons, next_step, numbers=None):
        return Result(
            status=status,
            reasons=reasons,
            allowed_numbers=numbers or {},
            next_step=next_step,
            plan_version=plan_version,
        )

    # 1. No approved plan
    if plan is None:
        return result(
            "NOT PLANNED",
            ["There is no approved plan for this experiment."],
            "Write a plan and have a reviewer approve it.",
        )

    # 2. Data faults
    health = check_data(con, experiment_id, plan, now)
    if health.faults:
        return result(
            "INVALID",
            [f["message"] for f in health.faults] + ["Do not read the results."],
            " ".join(NEXT_STEPS[f["fault"]] for f in health.faults),
            {"faults": health.faults},
        )

    removed_note = []
    if health.users_removed:
        removed_note = [f"{health.users_removed} users seen in both groups were left out."]

    # 3. Serious harm at a planned safety look
    day, harmed = _serious_harm(con, experiment_id, plan, now)
    if harmed:
        return result(
            "STOP",
            [
                f"Serious harm on {j.metric.name} at the day {day} safety look: "
                f"{j.range_text()}, beyond the limit of {j.metric.limit:g}."
                for j in harmed
            ]
            + removed_note,
            "Stop the test and find the cause.",
            {"safety_look_day": day, "metrics": [j.numbers() for j in harmed]},
        )

    # 4. Too early
    window = Window.of(plan)
    planned_users = 2 * plan.planned_users_per_group
    waiting = health.waiting_for_late_data
    if now < window.end or health.users < planned_users or waiting:
        unlock = window.end.date()
        reasons = [
            f"Day {health.days_completed} of {plan.planned_days} complete.",
            f"{health.users} of {planned_users} planned users.",
            "Data checks pass. No serious harm found at any safety look so far.",
        ]
        if waiting:
            reasons[-1] = "Some planned days have no data yet; late data is still allowed."
            next_step = f"Ask again after {window.end + limits.LATE_DATA_ALLOWANCE} UTC."
        elif now < window.end:
            next_step = f"Wait. Results unlock on {unlock.isoformat()} if enough users arrive."
        else:
            next_step = "Not enough users arrived. A reviewer must approve a changed plan."
        return result(
            "TOO EARLY",
            reasons + removed_note,
            next_step,
            {
                "days_completed": health.days_completed,
                "planned_days": plan.planned_days,
                "users_so_far": health.users,
                "planned_users": planned_users,
                "users_removed": health.users_removed,
            },
        )

    # 5 to 7. Final results
    users = _users(con, experiment_id, plan, window.end)
    a_success = success_alpha(plan.metrics, plan.alpha)
    judged = _measure(
        plan.metrics,
        users,
        [a_success if m.role == "success" else plan.alpha for m in plan.metrics],
    )
    numbers = {
        "users": health.users,
        "users_removed": health.users_removed,
        "metrics": [j.numbers() for j in judged],
    }
    success = [j for j in judged if j.metric.role == "success"]
    guardrails = [j for j in judged if j.metric.role == "guardrail"]
    better = [j for j in success if j.clearly_better]
    worse = [j for j in judged if j.clearly_worse]
    unsure = [j for j in guardrails if not j.within_limit]

    if better and not unsure and not worse:
        return result(
            "SHIP",
            [f"{j.metric.name} is clearly better: {j.range_text()}." for j in better]
            + [f"{j.metric.name} is within its limit: {j.range_text()}." for j in guardrails]
            + removed_note,
            "Ship it, and record the decision.",
            numbers,
        )
    if worse:
        return result(
            "DON'T SHIP",
            [f"{j.metric.name} is clearly worse: {j.range_text()}." for j in worse]
            + removed_note,
            "Do not ship. Record the decision.",
            numbers,
        )
    reasons = []
    if not better:
        reasons.append("No success metric is clearly better.")
    reasons += [
        f"{j.metric.name} may or may not be within its limit: {j.range_text()}." for j in unsure
    ]
    return result(
        "INCONCLUSIVE",
        reasons + removed_note,
        "Do not call this a win. Keep the current version, or plan a new test.",
        numbers,
    )


def report_health(con, experiment_id: str, plan: Plan | None, plan_version: int | None, now) -> Result:
    """Data checks and progress only. Never any sign of whether the change worked."""
    if plan is None:
        return Result(
            status="NOT PLANNED",
            reasons=["There is no approved plan for this experiment."],
            allowed_numbers={},
            next_step="Write a plan and have a reviewer approve it.",
            plan_version=plan_version,
        )
    health = check_data(con, experiment_id, plan, now)
    status = "DATA FAULTS" if health.faults else "DATA OK"
    reasons = [f["message"] for f in health.faults]
    if health.waiting_for_late_data:
        status = "WAITING FOR LATE DATA"
        reasons = ["Some planned days have no data yet; late data is still allowed."]
    elif not health.faults:
        reasons = ["Data checks pass."]
    if health.users_removed and not health.faults:
        reasons.append(f"{health.users_removed} users seen in both groups are left out.")
    return Result(
        status=status,
        reasons=reasons,
        allowed_numbers={
            "days_completed": health.days_completed,
            "planned_days": plan.planned_days,
            "users_so_far": health.users,
            "planned_users": 2 * plan.planned_users_per_group,
            "users_removed": health.users_removed,
            "faults": health.faults,
        },
        next_step=" ".join(NEXT_STEPS[f["fault"]] for f in health.faults)
        or "Ask for the verdict when the planned days and users are reached.",
        plan_version=plan_version,
    )
