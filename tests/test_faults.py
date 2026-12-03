"""Planted faults and rule order. Written before the rules."""

from dataclasses import replace
from datetime import date, datetime, timedelta

import duckdb
import pytest

from data.db import create_tables, load_experiment
from data.plan import Metric, Plan
from rules.verdict import evaluate
from sim.generate import generate
from sim.scenarios import SCENARIOS

NOW = datetime(2026, 3, 20, 12, 0)
START = date(2026, 3, 1)
END = datetime(2026, 3, 11)  # first moment after the 10 planned days

PURCHASE = Metric(
    name="purchase_rate", role="success", kind="yes_no", event="purchase",
    good_direction="up", baseline=0.10, smallest_change=0.02,
)
REFUND = Metric(
    name="refund_rate", role="guardrail", kind="yes_no", event="refund",
    good_direction="down", baseline=0.02, limit=0.01,
)


def run(scenario, **kwargs):
    experiment = generate(scenario, NOW, **kwargs)
    con = duckdb.connect()
    create_tables(con)
    load_experiment(con, experiment)
    return evaluate(con, experiment.experiment_id, experiment.plan, 1, NOW)


def assert_no_results(result):
    assert "metrics" not in result.allowed_numbers


# --- the planted cases ---------------------------------------------------


@pytest.mark.parametrize(
    "key, fault",
    [
        ("broken_split", "uneven_split"),
        ("users_in_both", "users_in_both_groups"),
        ("missing_day", "missing_day"),
        ("stale_data", "stale_data"),
    ],
)
def test_planted_data_faults_are_invalid_and_hide_results(key, fault):
    result = run(SCENARIOS[key])
    assert result.status == "INVALID"
    assert [f["fault"] for f in result.allowed_numbers["faults"]] == [fault]
    assert_no_results(result)


def test_serious_harm_stops_the_test_and_shows_only_the_harm():
    result = run(SCENARIOS["serious_harm"])
    assert result.status == "STOP"
    assert [m["name"] for m in result.allowed_numbers["metrics"]] == ["refund_rate"]


def test_early_spike_is_too_early():
    result = run(SCENARIOS["early_spike"])
    assert result.status == "TOO EARLY"
    assert_no_results(result)


def test_refund_harm_is_dont_ship():
    assert run(SCENARIOS["gain_with_refund_harm"]).status == "DON'T SHIP"


def test_clear_gain_with_plenty_of_users_ships():
    assert run(SCENARIOS["real_gain"], users_per_group=60_000).status == "SHIP"


def test_no_effect_does_not_ship():
    assert run(SCENARIOS["no_effect"]).status in ("INCONCLUSIVE", "DON'T SHIP")


def test_effect_in_one_segment_gets_a_normal_final_verdict():
    result = run(SCENARIOS["one_segment_only"])
    assert result.status in ("SHIP", "INCONCLUSIVE")
    assert "segment" not in str(result.allowed_numbers)


# --- small hand-made experiments ----------------------------------------


def plan(**changes):
    settings = dict(
        start_date=START, planned_days=10, planned_users_per_group=1000,
        safety_look_days=(5,), metrics=(PURCHASE, REFUND),
    )
    return Plan(**{**settings, **changes})


class Shop:
    """An experiment built row by row: 100 users per group per day."""

    def __init__(self, days=10, per_day=100):
        self.users = []  # (user, group, day)
        self.events = []  # (user, name, time)
        for day in range(1, days + 1):
            for group in ("control", "treatment"):
                for i in range(per_day):
                    user = f"{group}-{day}-{i}"
                    self.users.append((user, group, day))
                    self.events.append((user, "page_load", self.at(day)))
                    if i % 10 == 0:
                        self.events.append((user, "purchase", self.at(day)))
                    if i % 50 == 0:
                        self.events.append((user, "refund", self.at(day)))

    @staticmethod
    def at(day, hour=12):
        return datetime(2026, 3, 1, hour) + timedelta(days=day - 1)

    def also_in_other_group(self, how_many):
        for user, group, day in self.users[:how_many]:
            other = "treatment" if group == "control" else "control"
            self.users.append((user, other, day))

    def lose_events(self, group, day):
        gone = {u for u, g, d in self.users if g == group and d == day}
        self.events = [e for e in self.events if e[0] not in gone]

    def refunds_for_everyone_in(self, group, share_every):
        for i, (user, g, day) in enumerate(self.users):
            if g == group and i % share_every == 0:
                self.events.append((user, "refund", self.at(day)))

    def verdict(self, now=END + timedelta(days=3), the_plan=None):
        con = duckdb.connect()
        create_tables(con)
        con.executemany(
            "INSERT INTO exposures VALUES ('x', ?, ?, 'mobile', ?)",
            [(u, g, self.at(d)) for u, g, d in self.users],
        )
        con.executemany("INSERT INTO events VALUES ('x', ?, ?, 1.0, ?)", self.events)
        the_plan = plan() if the_plan is None else the_plan
        return evaluate(con, "x", the_plan, 1, now)


def faults(result):
    return [f["fault"] for f in result.allowed_numbers.get("faults", [])]


def test_no_approved_plan():
    con = duckdb.connect()
    create_tables(con)
    result = evaluate(con, "x", None, None, NOW)
    assert result.status == "NOT PLANNED"
    assert result.allowed_numbers == {}


def test_healthy_hand_made_shop_is_inconclusive():
    assert Shop().verdict().status == "INCONCLUSIVE"


def test_one_stray_user_does_not_invalidate_even_a_tiny_test():
    shop = Shop(per_day=5)  # 100 users, so one stray is 1%
    shop.also_in_other_group(1)
    result = shop.verdict(the_plan=plan(planned_users_per_group=10))
    assert result.status != "INVALID"


def test_few_users_in_both_groups_are_removed_and_reported():
    shop = Shop()
    shop.also_in_other_group(8)  # 0.4%
    result = shop.verdict(the_plan=plan(planned_users_per_group=900))
    assert result.status == "INCONCLUSIVE"
    assert result.allowed_numbers["users_removed"] == 8


def test_too_many_users_in_both_groups_is_invalid():
    shop = Shop()
    shop.also_in_other_group(12)  # 0.6%
    assert faults(shop.verdict()) == ["users_in_both_groups"]


@pytest.mark.parametrize("hours, stale", [(47, False), (49, True)])
def test_stale_data_while_running(hours, stale):
    shop = Shop(days=5)
    now = shop.at(5) + timedelta(hours=hours)
    result = shop.verdict(now=now)
    assert ("stale_data" in faults(result)) is stale
    assert result.status == ("INVALID" if stale else "TOO EARLY")


def test_running_test_does_not_flag_days_after_the_newest_record():
    result = Shop(days=5).verdict(now=Shop.at(7, 9))
    assert result.status == "TOO EARLY"


def test_running_test_flags_an_empty_day_before_the_newest_record():
    shop = Shop(days=5)
    shop.lose_events("treatment", 3)
    assert faults(shop.verdict(now=Shop.at(6))) == ["missing_day"]


def test_today_is_not_a_full_day():
    shop = Shop(days=5)
    shop.lose_events("treatment", 5)
    assert shop.verdict(now=Shop.at(5, 18)).status == "TOO EARLY"


def test_late_data_within_48_hours_of_the_end_is_too_early():
    result = Shop(days=9).verdict(now=END + timedelta(hours=47))
    assert result.status == "TOO EARLY"
    assert_no_results(result)


def test_data_still_missing_48_hours_after_the_end_is_invalid():
    result = Shop(days=9).verdict(now=END + timedelta(hours=49))
    assert faults(result) == ["missing_day"]


def test_complete_data_needs_no_waiting_after_the_end():
    assert Shop().verdict(now=END + timedelta(hours=1)).status == "INCONCLUSIVE"


def test_planned_days_done_but_not_enough_users():
    result = Shop().verdict(the_plan=plan(planned_users_per_group=5000))
    assert result.status == "TOO EARLY"
    assert_no_results(result)


def test_broken_data_comes_before_serious_harm():
    shop = Shop()
    shop.refunds_for_everyone_in("treatment", 3)
    shop.also_in_other_group(50)
    assert shop.verdict().status == "INVALID"


def test_serious_harm_comes_before_too_early():
    shop = Shop(days=6)
    shop.refunds_for_everyone_in("treatment", 3)
    assert shop.verdict(now=Shop.at(7, 9)).status == "STOP"


def test_harm_is_not_acted_on_before_the_planned_safety_look():
    shop = Shop(days=3)
    shop.refunds_for_everyone_in("treatment", 3)
    assert shop.verdict(now=Shop.at(4, 9)).status == "TOO EARLY"


def test_records_after_now_are_ignored():
    shop = Shop()  # holds all 10 days, but we ask on day 4
    result = shop.verdict(now=Shop.at(4, 9))
    assert result.status == "TOO EARLY"
    assert result.allowed_numbers["users_so_far"] == 600
