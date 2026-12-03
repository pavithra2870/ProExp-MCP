"""Is each planted case really in the data?

These count things directly with SQL. They do not use the statistics code,
which does not exist yet.
"""

import json
from datetime import datetime, timedelta

import duckdb
import pytest

from data.db import create_tables, load_experiment
from data.plan import Metric, Plan
from sim.generate import generate
from sim.scenarios import SCENARIOS

NOW = datetime(2026, 3, 20, 12, 0)

HEALTHY = [
    "no_effect",
    "real_gain",
    "gain_with_refund_harm",
    "serious_harm",
    "early_spike",
    "one_segment_only",
]


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    create_tables(con)
    for scenario in SCENARIOS.values():
        load_experiment(con, generate(scenario, NOW, seed=0))
    yield con
    con.close()


@pytest.fixture(scope="module")
def big():
    """Same cases with far more users, so chance does not hide what was planted.

    A difference measured on the normal size can be a whole point off the truth.
    """
    con = duckdb.connect()
    create_tables(con)
    for key, scenario in SCENARIOS.items():
        if key in HEALTHY:
            load_experiment(con, generate(scenario, NOW, users_per_group=200_000))
    yield con
    con.close()


def value(con, sql, key):
    return con.execute(sql, [SCENARIOS[key].experiment_id]).fetchone()[0]


def treatment_share(con, key):
    return value(
        con,
        "SELECT avg((variant = 'treatment')::INT) FROM exposures WHERE experiment_id = ?",
        key,
    )


def share_in_both(con, key):
    return value(
        con,
        """SELECT avg((groups > 1)::INT) FROM (
               SELECT count(DISTINCT variant) AS groups FROM exposures
               WHERE experiment_id = ? GROUP BY user_id)""",
        key,
    )


def difference(con, key, event, where="true"):
    """Share of treatment users with the event, minus the same share in control."""
    rows = con.execute(
        f"""SELECT variant, avg((EXISTS (
                SELECT 1 FROM events e WHERE e.experiment_id = x.experiment_id
                AND e.user_id = x.user_id AND e.name = ?))::INT)
            FROM exposures x WHERE x.experiment_id = ? AND ({where}) GROUP BY variant""",
        [event, SCENARIOS[key].experiment_id],
    ).fetchall()
    rates = dict(rows)
    return rates["treatment"] - rates["control"]


def empty_group_days(con, key, table, column):
    """(day number, group) pairs with nothing logged, within the days that have data."""
    experiment_id = SCENARIOS[key].experiment_id
    start = NOW.date() - timedelta(days=SCENARIOS[key].asked_on_day - 1)
    if table == "exposures":
        sql = f"SELECT {column}::DATE, variant FROM exposures WHERE experiment_id = ?"
    else:
        sql = f"""SELECT e.{column}::DATE, x.variant FROM events e
                  JOIN exposures x USING (experiment_id, user_id)
                  WHERE e.experiment_id = ?"""
    seen = {((d - start).days + 1, v) for d, v in con.execute(sql, [experiment_id]).fetchall()}
    expected = {
        (d, v)
        for d in range(1, SCENARIOS[key].data_days + 1)
        for v in ("control", "treatment")
    }
    return expected - seen


@pytest.mark.parametrize("key", HEALTHY)
def test_healthy_cases_have_no_data_fault(con, key):
    assert 0.48 < treatment_share(con, key) < 0.52
    assert share_in_both(con, key) == 0
    assert empty_group_days(con, key, "exposures", "exposed_at") == set()
    assert empty_group_days(con, key, "events", "occurred_at") == set()


def test_no_effect(big):
    assert abs(difference(big, "no_effect", "purchase")) < 0.004
    assert abs(difference(big, "no_effect", "refund")) < 0.002


def test_real_gain(big):
    assert 0.016 < difference(big, "real_gain", "purchase") < 0.024
    assert abs(difference(big, "real_gain", "refund")) < 0.002


def test_gain_with_refund_harm(big):
    assert 0.016 < difference(big, "gain_with_refund_harm", "purchase") < 0.024
    assert 0.012 < difference(big, "gain_with_refund_harm", "refund") < 0.018


def test_serious_harm_shows_before_the_end(big):
    assert 0.045 < difference(big, "serious_harm", "refund") < 0.055
    assert SCENARIOS["serious_harm"].data_days < 14


def test_broken_split(con):
    assert treatment_share(con, "broken_split") < 0.49


def test_users_in_both_groups(con):
    assert 0.015 < share_in_both(con, "users_in_both") < 0.025


def test_missing_day_loses_events_but_not_users(con):
    assert empty_group_days(con, "missing_day", "exposures", "exposed_at") == set()
    assert empty_group_days(con, "missing_day", "events", "occurred_at") == {(6, "treatment")}


def test_stale_data(con):
    newest = value(
        con, "SELECT max(occurred_at) FROM events WHERE experiment_id = ?", "stale_data"
    )
    assert NOW - newest > timedelta(hours=48)
    assert SCENARIOS["stale_data"].asked_on_day <= 14  # still running


def test_running_case_with_healthy_data_is_fresh(con):
    newest = value(
        con, "SELECT max(occurred_at) FROM events WHERE experiment_id = ?", "early_spike"
    )
    assert timedelta(0) < NOW - newest < timedelta(hours=48)


def test_early_spike(big):
    # Days 1-3 are +5 points and day 4 already pays back, so about +3.4 so far.
    assert 0.027 < difference(big, "early_spike", "purchase") < 0.041


def test_early_spike_fades_to_nothing_over_the_full_test():
    from dataclasses import replace

    full = replace(SCENARIOS["early_spike"], data_days=14, asked_on_day=15)
    # Many more users than planned, so chance does not hide the planted shape.
    big = generate(full, NOW, users_per_group=100_000)
    bought = set(big.events["user_id"][big.events["name"] == "purchase"])
    rates = {}
    for group in ("control", "treatment"):
        users = big.exposures["user_id"][big.exposures["variant"] == group]
        rates[group] = sum(u in bought for u in users) / len(users)
    assert abs(rates["treatment"] - rates["control"]) < 0.004


def test_effect_in_one_segment_only(big):
    assert 0.032 < difference(big, "one_segment_only", "purchase", "device = 'mobile'") < 0.048
    assert abs(difference(big, "one_segment_only", "purchase", "device = 'desktop'")) < 0.006


def test_nothing_happens_after_now(con):
    assert con.execute("SELECT count(*) FROM events WHERE occurred_at > ?", [NOW]).fetchone()[0] == 0


def test_database_does_not_give_away_the_answers(con):
    text = json.dumps(
        con.execute("SELECT * FROM experiments").fetchall()
        + con.execute("SELECT * FROM plan_versions").fetchall(),
        default=str,
    )
    for key in SCENARIOS:
        assert key not in text


def test_same_inputs_give_same_data():
    a = generate(SCENARIOS["real_gain"], NOW, seed=3)
    b = generate(SCENARIOS["real_gain"], NOW, seed=3)
    c = generate(SCENARIOS["real_gain"], NOW, seed=4)
    assert (a.events["value"] == b.events["value"]).all()
    assert a.events["value"].sum() != c.events["value"].sum()


def test_stored_plan_reads_back(con):
    stored = con.execute(
        "SELECT plan_json FROM plan_versions WHERE experiment_id = 'exp-01'"
    ).fetchone()[0]
    assert Plan.model_validate_json(stored) == generate(SCENARIOS["no_effect"], NOW).plan


def test_guardrail_without_a_limit_is_rejected():
    with pytest.raises(ValueError):
        Metric(
            name="refund_rate",
            role="guardrail",
            kind="yes_no",
            event="refund",
            good_direction="down",
            baseline=0.02,
        )
