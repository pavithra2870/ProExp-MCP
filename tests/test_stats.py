"""Sample sizes, corrections and ranges."""

import numpy as np
import pytest

from data.plan import Metric
from stats.compare import number_range, split_p_value, yes_no_range
from stats.planning import planning_beta, required_users_per_group, success_alpha


def metric(role, name="m", **changes):
    settings = dict(
        name=name, role=role, kind="yes_no", event=name,
        good_direction="up", baseline=0.10,
    )
    settings["smallest_change" if role == "success" else "limit"] = 0.02
    return Metric(**{**settings, **changes})


def guardrail(name):
    return metric("guardrail", name, good_direction="down", baseline=0.02, limit=0.01)


def test_sample_size_with_no_guardrails():
    assert required_users_per_group([metric("success")], 0.05, 0.8) == 3841


def test_sample_size_with_two_guardrails():
    metrics = [metric("success"), guardrail("a"), guardrail("b")]
    assert required_users_per_group(metrics, 0.05, 0.8) == 5862


def test_the_neediest_metric_sets_the_size():
    hungry = metric("guardrail", "hungry", good_direction="down", baseline=0.02, limit=0.002)
    assert required_users_per_group([metric("success"), hungry], 0.05, 0.8) > 30_000


def test_corrections():
    two_success = [metric("success", "a"), metric("success", "b")]
    assert success_alpha(two_success, 0.05) == pytest.approx(0.025)
    assert planning_beta([metric("success"), guardrail("a"), guardrail("b")], 0.8) == pytest.approx(0.2 / 3)
    assert planning_beta([guardrail("a"), guardrail("b")], 0.8) == pytest.approx(0.1)


def test_split_check():
    even = {"control": 0.5, "treatment": 0.5}
    assert split_p_value({"control": 5000, "treatment": 5000}, even) == pytest.approx(1.0)
    assert split_p_value({"control": 5300, "treatment": 4700}, even) < 0.0005


def test_yes_no_range_surrounds_the_difference():
    r = yes_no_range(100, 1000, 130, 1000, 0.05)
    assert r.difference == pytest.approx(0.03)
    assert r.low < 0.03 < r.high


def test_no_range_when_there_is_no_variation():
    r = yes_no_range(0, 50, 0, 50, 0.05)
    assert r.low is None and r.high is None
    r = number_range(np.ones(10), np.ones(10), 0.05)
    assert r.low is None and r.high is None
