"""Turn a scenario into users and events. No database needed."""

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from data.plan import Metric, Plan
from sim.scenarios import PLANNED_DAYS, Scenario
from stats.planning import required_users_per_group

# The made-up shop
PURCHASE_RATE = 0.10
REFUND_RATE = 0.02  # share of all exposed users who get a refund
LOAD_MS_MEAN = 1200.0
LOAD_MS_SD = 400.0
MOBILE_SHARE = 0.4
EXTRA_TRAFFIC = 1.05  # so chance does not leave a group just short of plan

METRICS = (
    Metric(
        name="purchase_rate",
        role="success",
        kind="yes_no",
        event="purchase",
        good_direction="up",
        baseline=PURCHASE_RATE,
        smallest_change=0.02,
    ),
    Metric(
        name="refund_rate",
        role="guardrail",
        kind="yes_no",
        event="refund",
        good_direction="down",
        baseline=REFUND_RATE,
        limit=0.01,
    ),
    Metric(
        name="page_load_ms",
        role="guardrail",
        kind="number",
        event="page_load",
        good_direction="down",
        baseline=LOAD_MS_MEAN,
        baseline_sd=LOAD_MS_SD,
        limit=100.0,
    ),
)

PLANNED_USERS_PER_GROUP = required_users_per_group(METRICS, alpha=0.05, power=0.8)


@dataclass
class Experiment:
    experiment_id: str
    name: str
    description: str
    plan: Plan
    now: datetime  # the moment the data is meant to be looked at
    exposures: dict  # column name -> numpy array
    events: dict


def generate(
    scenario: Scenario,
    now: datetime,
    seed: int = 0,
    users_per_group: int = PLANNED_USERS_PER_GROUP,
    extra_traffic: float = EXTRA_TRAFFIC,
) -> Experiment:
    """Build one experiment. Same inputs give the same data."""
    rng = np.random.default_rng([seed, int(scenario.experiment_id.split("-")[1])])
    start = now.date() - timedelta(days=scenario.asked_on_day - 1)
    plan = Plan(
        start_date=start,
        planned_days=PLANNED_DAYS,
        planned_users_per_group=users_per_group,
        safety_look_days=(4, 7),
        metrics=METRICS,
    )

    n = round(2 * users_per_group * extra_traffic)
    day = rng.integers(0, PLANNED_DAYS, n)  # 0 = start day
    treated = rng.random(n) < plan.split["treatment"]
    mobile = rng.random(n) < MOBILE_SHARE

    # What each user does. Treatment differs from control only by the planted effects.
    lift = np.full(n, scenario.purchase_lift)
    lift += scenario.mobile_only_lift * mobile
    if scenario.spike_days:
        later_days = PLANNED_DAYS - scenario.spike_days
        payback = -scenario.spike_lift * scenario.spike_days / later_days
        lift += np.where(day < scenario.spike_days, scenario.spike_lift, payback)
    bought = rng.random(n) < PURCHASE_RATE + lift * treated

    # Only buyers can be refunded, but the refund rate we plant is per exposed user.
    refund_rate = REFUND_RATE + scenario.refund_lift * treated
    chance_if_bought = refund_rate / (PURCHASE_RATE + lift * treated)
    refunded = bought & (rng.random(n) < chance_if_bought)

    shape = (LOAD_MS_MEAN / LOAD_MS_SD) ** 2
    load_ms = rng.gamma(shape, LOAD_MS_MEAN / shape, n)

    # Everything a user does happens within the hour, on the same day.
    midnight = np.datetime64(start, "us")
    second = day * 86400 + rng.integers(0, 86400 - 3600, n)
    exposed_at = midnight + second.astype("timedelta64[s]")

    def later(low, high):
        return exposed_at + rng.integers(low, high, n).astype("timedelta64[s]")

    users = np.array([f"u{i:06d}" for i in range(n)], dtype=object)
    variant = np.where(treated, "treatment", "control").astype(object)
    device = np.where(mobile, "mobile", "desktop").astype(object)

    # Which users made it into the logs
    logged = day < scenario.data_days
    logged &= ~(treated & (rng.random(n) < scenario.treatment_users_lost))

    # Users who were also shown the other version
    twice = logged & (rng.random(n) < scenario.users_in_both)
    other = np.where(treated, "control", "treatment").astype(object)

    exposures = {
        "experiment_id": _repeat(scenario.experiment_id, logged.sum() + twice.sum()),
        "user_id": np.concatenate([users[logged], users[twice]]),
        "variant": np.concatenate([variant[logged], other[twice]]),
        "device": np.concatenate([device[logged], device[twice]]),
        "exposed_at": np.concatenate(
            [exposed_at[logged], exposed_at[twice] + np.timedelta64(30, "s")]
        ),
    }

    parts = []
    for name, who, value, when in (
        ("page_load", logged, load_ms, exposed_at),
        ("purchase", logged & bought, np.ones(n), later(60, 1800)),
        ("refund", logged & refunded, np.ones(n), later(1800, 3500)),
    ):
        if scenario.missing_events_day is not None:
            lost = treated & (day == scenario.missing_events_day - 1)
            who = who & ~lost
        parts.append((users[who], _repeat(name, who.sum()), value[who], when[who]))

    user_id, name, value, occurred_at = (np.concatenate(c) for c in zip(*parts))
    events = {
        "experiment_id": _repeat(scenario.experiment_id, len(user_id)),
        "user_id": user_id,
        "name": name,
        "value": value,
        "occurred_at": occurred_at,
    }

    number = scenario.experiment_id.split("-")[1]
    return Experiment(
        experiment_id=scenario.experiment_id,
        name=scenario.name or f"Checkout test {number}",
        description=scenario.description,
        plan=plan,
        now=now,
        exposures=exposures,
        events=events,
    )


def _repeat(text: str, times: int) -> np.ndarray:
    return np.full(times, text, dtype=object)
