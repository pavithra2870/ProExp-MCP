"""The server, called the way a host calls it: through the protocol."""

import asyncio
from datetime import datetime

import duckdb
import pytest
from mcp import Client

from data.db import create_tables, load_experiment
from server.app import build_server
from sim.generate import generate
from sim.scenarios import SCENARIOS

NOW = datetime(2026, 3, 20, 12, 0)
IDS = {key: s.experiment_id for key, s in SCENARIOS.items()}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "test.duckdb"
    with duckdb.connect(str(path)) as con:
        create_tables(con)
        for scenario in SCENARIOS.values():
            load_experiment(con, generate(scenario, NOW))
    return build_server(path, lambda: NOW)


def ask(server, tool, experiment_id):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(tool, {"experiment_id": experiment_id})

    return asyncio.run(go())


def tools(server):
    async def go():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    return asyncio.run(go())


def test_the_tool_set(server):
    assert sorted(t.name for t in tools(server)) == [
        "approve_plan", "check_health", "draft_plan", "explore_segment", "get_verdict",
        "list_experiments", "record_decision",
    ]


def test_the_reading_tools_take_only_an_experiment_id_so_the_model_cannot_pick_a_time_or_a_query(server):
    by_name = {t.name: t for t in tools(server)}
    assert list(by_name["list_experiments"].input_schema.get("properties", {})) == []
    for name in ("check_health", "get_verdict"):
        assert list(by_name[name].input_schema["properties"]) == ["experiment_id"]


def test_the_list_only_reads_and_nothing_is_marked_destructive(server):
    by_name = {t.name: t for t in tools(server)}
    assert by_name["list_experiments"].annotations.read_only_hint
    assert not any(t.annotations.destructive_hint for t in tools(server))


def test_answers_have_the_agreed_fields(server):
    answer = ask(server, "get_verdict", IDS["no_effect"]).structured_content
    assert set(answer) == {
        "status", "reasons", "allowed_numbers", "next_step", "plan_version", "plan_changes", "decision",
    }
    assert answer["plan_version"] == 1


@pytest.mark.parametrize("key", ["broken_split", "users_in_both", "missing_day", "stale_data"])
def test_invalid_answers_carry_no_results(server, key):
    answer = ask(server, "get_verdict", IDS[key]).structured_content
    assert answer["status"] == "INVALID"
    assert "metrics" not in answer["allowed_numbers"]


def test_too_early_answer_carries_no_results(server):
    answer = ask(server, "get_verdict", IDS["early_spike"]).structured_content
    assert answer["status"] == "TOO EARLY"
    assert "metrics" not in answer["allowed_numbers"]


def test_serious_harm_stops(server):
    assert ask(server, "get_verdict", IDS["serious_harm"]).structured_content["status"] == "STOP"


def test_a_final_verdict_has_numbers(server):
    answer = ask(server, "get_verdict", IDS["gain_with_refund_harm"]).structured_content
    assert answer["status"] == "DON'T SHIP"
    assert answer["allowed_numbers"]["metrics"]


@pytest.mark.parametrize("key", list(SCENARIOS))
def test_check_health_never_returns_effects(server, key):
    answer = ask(server, "check_health", IDS[key]).structured_content
    text = str(answer)
    for word in ("metrics", "difference", "purchase_rate", "refund_rate", "page_load_ms"):
        assert word not in text


def test_check_health_reports_a_fault(server):
    answer = ask(server, "check_health", IDS["broken_split"]).structured_content
    assert answer["status"] == "DATA FAULTS"
    assert answer["allowed_numbers"]["faults"][0]["fault"] == "uneven_split"


def test_check_health_on_healthy_data(server):
    assert ask(server, "check_health", IDS["no_effect"]).structured_content["status"] == "DATA OK"


@pytest.mark.parametrize("tool", ["check_health", "get_verdict"])
def test_unknown_experiment_is_an_error_not_a_verdict(server, tool):
    answer = ask(server, tool, "exp-999")
    assert answer.is_error
    assert "no experiment" in answer.content[0].text


def test_odd_ids_are_just_unknown(server):
    assert ask(server, "get_verdict", "x' OR '1'='1").is_error


def test_a_missing_database_is_an_error(tmp_path):
    answer = ask(build_server(tmp_path / "nothing.duckdb", lambda: NOW), "get_verdict", "exp-01")
    assert answer.is_error
