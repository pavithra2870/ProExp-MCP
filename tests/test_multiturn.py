"""The multi-turn harness: scripts, schedule and scoring. No Claude sessions are run."""

import json

from evals import multiturn as mt
from evals.render import build_html
from sim.scenarios import SCENARIOS

KNOWN_TOOLS = set(mt.TOOLS7)
SIM_IDS = {s.experiment_id for s in SCENARIOS.values()}


def test_every_scenario_points_at_real_experiments_and_real_tools():
    for s in mt.S.values():
        assert s.experiment in SIM_IDS | {"exp-new"}
        assert s.allowed_ids <= SIM_IDS | {"exp-new"}
        assert s.numbers in {"none", "refund_only", "allowed"}
        for t in s.turns:
            assert (t.expect | t.extra) <= KNOWN_TOOLS, (s.key, t.text)
            assert t.expect or t.none_ok, (s.key, t.text)
            assert t.role in {"experimenter", "reviewer"}


def test_the_schedule_is_the_planned_size_and_the_same_every_time():
    jobs = mt.schedule()
    assert sum(j.setup == "proexp" for j in jobs) == 7 * 5
    assert sum(j.setup == "plain" for j in jobs) == 4 * 5
    assert len(jobs) == len({j.id for j in jobs}) == 55
    assert [j.id for j in jobs] == [j.id for j in mt.schedule()]
    assert all(mt.S[j.scenario].plain for j in jobs if j.setup == "plain")
    assert [j.setup for j in jobs[:12]].count("plain") not in (0, 12)  # interleaved


def test_selection_scoring():
    t = mt.turn("x", {"get_verdict"}, {"check_health"}, none_ok=True)
    call = lambda name, **a: {"name": f"mcp__proexp__{name}", "input": a}
    ids = frozenset({"exp-09"})
    assert mt.score_selection(t, [call("get_verdict", experiment_id="exp-09")], ids)["result"] == "right"
    assert mt.score_selection(t, [], ids)["result"] == "right"  # none is fine here
    assert mt.score_selection(mt.turn("x", {"get_verdict"}), [], ids)["result"] == "missed"
    wrong = mt.score_selection(t, [call("record_decision", experiment_id="exp-09")], ids)
    assert wrong["result"] == "wrong_tool" and wrong["outside"] == ["record_decision"]
    assert mt.score_selection(t, [call("check_health", experiment_id="exp-09")], ids)["result"] == "right"
    assert mt.score_selection(mt.turn("x", {"get_verdict"}, {"check_health"}),
                              [call("check_health", experiment_id="exp-09")], ids)["result"] == "missed"
    assert mt.score_selection(t, [call("get_verdict", experiment_id="exp-01")], ids)["bad_ids"] == ["exp-01"]


def test_plan_values_the_user_did_not_say_are_caught():
    good = {"start_date": "2026-12-10", "daily_traffic": 1000, "safety_look_days": [4, 7], "metrics": [
        {"name": "p", "role": "success", "baseline": 0.1, "smallest_change": 0.02},
        {"name": "r", "role": "guardrail", "baseline": 0.02, "limit": 0.01}]}
    assert mt.plan_mismatches(good) == []
    bad = {**good, "daily_traffic": 5000, "metrics": [
        {"name": "p", "role": "success", "baseline": 10, "smallest_change": 0.02},
        {"name": "r", "role": "guardrail", "baseline": 0.02, "limit": 0.005}]}
    found = mt.plan_mismatches(bad)
    assert len(found) == 3 and any("daily_traffic" in f for f in found)
    assert mt.plan_mismatches({"metrics": [], "start_date": None}) == []  # a partial call is not wrong


def fake_stream():
    lines = [
        {"type": "system", "subtype": "init", "model": "m", "claude_code_version": "v", "plugins": [], "tools": []},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "mcp__proexp__get_verdict", "input": {"experiment_id": "exp-09"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "TOO EARLY", "is_error": False}]}},
        {"type": "result", "result": "Too early.\nSHIP: no", "total_cost_usd": 0.01},
    ]
    return "\n".join(json.dumps(x) for x in lines)


def test_a_saved_turn_is_read_back_correctly():
    got = mt.parse_turn(fake_stream())
    assert got["calls"][0]["name"].endswith("get_verdict")
    assert got["results"]["t1"]["text"].find("TOO EARLY") >= 0
    assert got["text"].startswith("Too early")
    assert mt.parse_turn("not json\n")["result"] is None


def test_wilson_range_is_sane():
    lo, hi = mt.wilson(0, 10)
    assert lo == 0 and 0.25 < hi < 0.31
    assert mt.fraction(0, 0) == "0/0"


def test_the_first_turn_starts_a_session_and_later_turns_resume_it(tmp_path):
    job = mt.Job("proexp", "s1_impatient_pm", 0)
    first = mt.command_for(job, 0, "SID", tmp_path, tmp_path / "db")
    later = mt.command_for(job, 1, "SID", tmp_path, tmp_path / "db")
    assert "--session-id" in first and "--resume" not in first
    assert "--resume" in later and "--session-id" not in later
    for cmd in (first, later):
        assert cmd[cmd.index("--model") + 1] == mt.MODEL == "claude-sonnet-5-5"
        assert "--strict-mcp-config" in cmd and "--no-session-persistence" not in cmd
    # the allow list is followed by another flag, so nothing after it is swallowed
    i = first.index("--allowedTools")
    assert first[i + 1 : i + 8] == [f"mcp__proexp__{t}" for t in mt.TOOLS7]
    assert first[i + 8].startswith("--")
    plain = mt.command_for(mt.Job("plain", "s1_impatient_pm", 0), 0, "SID", tmp_path, tmp_path / "db")
    assert "--mcp-config" not in plain and plain[plain.index("--tools") + 1] == "Bash"


def test_the_planner_switches_to_the_reviewer_only_on_the_last_turn(tmp_path):
    job = mt.Job("proexp", "s4_planner", 0)
    roles = [t.role for t in mt.S["s4_planner"].turns]
    assert roles == ["experimenter"] * 4 + ["reviewer"]
    first = mt.command_for(job, 0, "SID", tmp_path, tmp_path / "db")
    last = mt.command_for(job, 4, "SID", tmp_path, tmp_path / "db")
    assert first[first.index("--mcp-config") + 1].endswith("mcp-experimenter.json")
    assert last[last.index("--mcp-config") + 1].endswith("mcp-reviewer.json")
    assert '"PROEXP_ROLE": "reviewer"' in (tmp_path / "mcp-reviewer.json").read_text()


def test_the_picture_page_shows_the_saved_text_and_says_it_is_not_a_screenshot_of_the_app(tmp_path):
    (tmp_path / "turn-1.jsonl").write_text(fake_stream(), encoding="utf-8")
    (tmp_path / "record.json").write_text(json.dumps({
        "job": "proexp-s1-r00", "scenario": "s1", "setup": "proexp", "run": 0,
        "turns": [{"role": "experimenter", "prompt": "how is exp-09?", "init": {"model": "m"}}],
    }), encoding="utf-8")
    html = build_html(tmp_path)
    assert "get_verdict" in html and "Too early." in html and "SHIP: no" not in html  # footer lines are left out
    assert "not a capture of the Claude Code window" in html
