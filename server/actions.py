"""What the tools do. No MCP code here, so it can be tested on its own.

Who is acting (a name and a role) comes from the server's settings and is passed
in as an Identity. No tool argument can set it. Local mode has no login, so this
is a record of who, not proof of who.
"""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import ceil
from typing import Literal

from pydantic import BaseModel, ValidationError

from data import audit
from data.db import approved_plan
from data.plan import Metric, Plan
from rules.verdict import Result, evaluate
from stats.planning import planning_beta, success_alpha, users_for_metric

ROLES = ("experimenter", "reviewer")


class Refused(Exception):
    """The action is not allowed. The message is safe to show."""


def clean(text, limit: int) -> str:
    """Untrusted text (names, reasons) as one short plain line."""
    text = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]+", " ", str(text))).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass(frozen=True)
class Identity:
    user: str | None = None
    role: str = "experimenter"

    def __post_init__(self):
        if self.role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}, not {self.role!r}")
        if self.user is not None:
            object.__setattr__(self, "user", clean(self.user, 60) or None)

    @property
    def actor(self) -> str:
        return self.user or "anonymous"

    def require_user(self):
        if self.user is None:
            raise Refused(
                "This server has no user name, so it will not make changes. "
                "Set PROEXP_USER to your name in the server settings."
            )


# --- answers ----------------------------------------------------------------


class Answer(Result):
    """A verdict or health answer, plus how the plan changed and any decision."""

    plan_changes: list[str] = []
    decision: dict | None = None


class ActionResult(BaseModel):
    status: str
    reasons: list[str]
    details: dict
    next_step: str


class ExperimentSummary(BaseModel):
    experiment_id: str
    name: str
    status: str
    plan_state: str


class ExperimentList(BaseModel):
    experiments: list[ExperimentSummary]


class MetricInput(BaseModel):
    """A metric as typed in. Checked together by Metric, so mistakes get explained."""

    name: str
    role: Literal["success", "guardrail"]
    kind: Literal["yes_no", "number"]  # yes_no: share of users who did it; number: an average
    event: str  # the event the metric is built from, such as purchase or refund
    good_direction: Literal["up", "down"]
    baseline: float
    baseline_sd: float | None = None
    smallest_change: float | None = None
    limit: float | None = None


# --- helpers ----------------------------------------------------------------


def deny(con, now, who: Identity, action: str, experiment_id, message: str):
    """Log the attempt, then refuse."""
    audit.append(con, now, who.actor, who.role, action, experiment_id, {"message": message})
    raise Refused(message)


def require_known(con, experiment_id: str):
    found = con.execute("SELECT 1 FROM experiments WHERE experiment_id = ?", [experiment_id]).fetchone()
    if not found:
        raise Refused(f"There is no experiment with the id '{clean(experiment_id, 60)}'.")


def plan_rows(con, experiment_id):
    return con.execute(
        """SELECT version, plan_json, status, reason, approved_by, approved_at, plan_hash
           FROM plan_versions WHERE experiment_id = ? ORDER BY version""",
        [experiment_id],
    ).fetchall()


def record_look(con, now, who: Identity, experiment_id: str, what: str):
    con.execute(
        "INSERT INTO looks VALUES (?, ?, ?, ?)",
        [experiment_id, f"{who.actor} ({who.role})", what, now],
    )


def describe_changes(old: Plan, new: Plan) -> list[str]:
    a, b = old.model_dump(mode="json"), new.model_dump(mode="json")
    found = [f"{k}: {a[k]} -> {b[k]}" for k in b if k != "metrics" and a.get(k) != b[k]]
    before = {m["name"]: m for m in a["metrics"]}
    after = {m["name"]: m for m in b["metrics"]}
    for name, metric in after.items():
        if name not in before:
            found.append(f"metric {name} added")
            continue
        found += [
            f"{name}: {k} {before[name][k]} -> {metric[k]}" for k in metric if before[name][k] != metric[k]
        ]
    found += [f"metric {name} removed" for name in before if name not in after]
    return found


# --- reading ----------------------------------------------------------------


def lifecycle(plan: Plan | None, has_draft: bool, decided: bool, now: datetime) -> str:
    if decided:
        return "decided"
    if plan is None:
        return "draft" if has_draft else "no plan"
    start = datetime.combine(plan.start_date, time())
    if now < start:
        return "approved"
    return "running" if now < start + timedelta(days=plan.planned_days) else "ready"


def list_experiments(con, now: datetime) -> ExperimentList:
    out = []
    for experiment_id, name in con.execute(
        "SELECT experiment_id, name FROM experiments ORDER BY experiment_id"
    ).fetchall():
        version, plan = approved_plan(con, experiment_id)
        newest = con.execute(
            "SELECT max(version) FROM plan_versions WHERE experiment_id = ?", [experiment_id]
        ).fetchone()[0]
        decided = con.execute("SELECT 1 FROM decisions WHERE experiment_id = ?", [experiment_id]).fetchone()
        if newest is None:
            state = "none"
        elif version is None:
            state = f"draft v{newest}"
        else:
            state = f"approved v{version} (locked)"
            if newest > version:
                state += f"; draft v{newest} waiting for a reviewer"
        out.append(
            ExperimentSummary(
                experiment_id=experiment_id,
                name=clean(name, 80),
                status=lifecycle(plan, newest is not None and plan is None, bool(decided), now),
                plan_state=state,
            )
        )
    return ExperimentList(experiments=out)


def plan_changes(con, experiment_id: str) -> list[str]:
    approved = [r for r in plan_rows(con, experiment_id) if r[2] == "approved"]
    lines = []
    for before, after in zip(approved, approved[1:]):
        changed = describe_changes(Plan.model_validate_json(before[1]), Plan.model_validate_json(after[1]))
        lines.append(
            f"Plan version {after[0]} replaced version {before[0]} "
            f"(approved by {clean(after[4], 60)} on {after[5]:%Y-%m-%d %H:%M} UTC). "
            f"Reason: {clean(after[3] or 'none given', 300)}. "
            f"Changed: {'; '.join(changed) or 'nothing visible'}."
        )
    return lines


def decision_info(con, experiment_id: str) -> dict | None:
    row = con.execute(
        """SELECT decision, verdict, is_override, reason, decided_by, role, decided_at, plan_version
           FROM decisions WHERE experiment_id = ?""",
        [experiment_id],
    ).fetchone()
    if row is None:
        return None
    return {
        "decision": row[0],
        "verdict_at_the_time": row[1],
        "is_override": row[2],
        "reason": clean(row[3], 1000),
        "decided_by": clean(row[4], 60),
        "role": row[5],
        "decided_at": row[6].isoformat(),
        "plan_version": row[7],
    }


def answer(con, result: Result, experiment_id: str) -> Answer:
    return Answer(
        **result.model_dump(),
        plan_changes=plan_changes(con, experiment_id),
        decision=decision_info(con, experiment_id),
    )


# --- writing ----------------------------------------------------------------

QUESTIONS = {
    "name": "What is this experiment called?",
    "start_date": "On what date does the test start?",
    "daily_traffic": "About how many users a day will enter the test, both groups together?",
    "metrics": "Which metrics? Each needs a name, its event, whether it is a success metric or a guardrail, "
    "its usual value, the smallest change worth detecting (success) or how much worse is acceptable (guardrail).",
    "safety_look_days": "On which days should we check the guardrails for serious harm? Use an empty list for none.",
    "reason": "Why is the locked plan being changed?",
}


def draft_plan(
    con, now, who: Identity, *, experiment_id, name, start_date, daily_traffic, metrics,
    safety_look_days, alpha, power, reason,
) -> ActionResult:
    who.require_user()
    experiment_id = clean(experiment_id, 60)
    exists = con.execute("SELECT 1 FROM experiments WHERE experiment_id = ?", [experiment_id]).fetchone()
    locked_version, locked_plan = approved_plan(con, experiment_id) if exists else (None, None)

    given = {
        "name": None if exists else (clean(name, 80) or None if name else None),
        "start_date": start_date, "daily_traffic": daily_traffic, "metrics": metrics,
        "safety_look_days": safety_look_days,
        "reason": clean(reason, 500) or None if (locked_plan and reason) else None,
    }
    required = [k for k in QUESTIONS if k != "name" or not exists]
    if not locked_plan:
        required.remove("reason")
    missing = [k for k in required if given[k] is None]
    if missing:
        return ActionResult(
            status="NEEDS MORE INFORMATION",
            reasons=[QUESTIONS[k] for k in missing],
            details={"missing": missing},
            next_step="Ask the user for these. Do not guess values they have not given.",
        )

    try:
        checked = [Metric.model_validate(m.model_dump()) for m in metrics]
        base = dict(alpha=alpha, power=power, metrics=checked)
        if daily_traffic <= 0:
            raise ValueError("daily_traffic must be above 0")
        success_a, beta = success_alpha(checked, alpha), planning_beta(checked, power)
        needed = {
            m.name: users_for_metric(m, success_a if m.role == "success" else alpha, 1 - beta)
            for m in checked
        }
        per_group = max(needed.values())
        days = max(1, ceil(2 * per_group / daily_traffic))
        plan = Plan(
            start_date=start_date, planned_days=days, planned_users_per_group=per_group,
            safety_look_days=tuple(safety_look_days), **base,
        )
    except (ValidationError, ValueError) as problem:
        messages = (
            [e["msg"].removeprefix("Value error, ") for e in problem.errors()]
            if isinstance(problem, ValidationError) else [str(problem)]
        )
        return ActionResult(
            status="PLAN NOT VALID", reasons=messages, details={},
            next_step="Fix these and draft the plan again. Nothing was saved.",
        )

    plan_json = plan.model_dump_json()
    version = (con.execute(
        "SELECT max(version) FROM plan_versions WHERE experiment_id = ?", [experiment_id]
    ).fetchone()[0] or 0) + 1
    changed = describe_changes(locked_plan, plan) if locked_plan else []

    con.execute("BEGIN")
    if not exists:
        con.execute("INSERT INTO experiments VALUES (?, ?, '', ?)", [experiment_id, given["name"], now])
    con.execute(
        """INSERT INTO plan_versions (experiment_id, version, plan_json, status, reason, created_by, created_at)
           VALUES (?, ?, ?, 'draft', ?, ?, ?)""",
        [experiment_id, version, plan_json, given["reason"], who.actor, now],
    )
    audit.append(
        con, now, who.actor, who.role, "plan_drafted", experiment_id,
        {"version": version, "plan_hash": audit.plan_hash(plan_json), "reason": given["reason"], "changed": changed},
    )
    con.execute("COMMIT")

    return ActionResult(
        status="DRAFT SAVED",
        reasons=[
            f"Version {version} saved as a draft. It is not a plan until a reviewer approves it.",
            f"Needs {per_group} users per group ({2 * per_group} in all), "
            f"which is {days} days at about {daily_traffic} users a day.",
        ]
        + (["Version %d stays in force until then." % locked_version] if locked_plan else []),
        details={
            "version": version,
            "plan": plan.model_dump(mode="json"),
            "users_per_group": per_group,
            "planned_days": days,
            "users_needed_by_metric": needed,
            "changed": changed,
            "locked_plan_still_in_force": locked_version,
        },
        next_step=f"A reviewer must approve version {version} (approve_plan).",
    )


def approve_plan(con, now, who: Identity, *, experiment_id, version) -> ActionResult:
    require_known(con, experiment_id)
    if who.role != "reviewer":
        deny(con, now, who, "approve_denied", experiment_id, "Only a reviewer can approve a plan.")
    who.require_user()

    rows = {r[0]: r for r in plan_rows(con, experiment_id)}
    if version not in rows:
        raise Refused(f"There is no version {version} of the plan for {experiment_id}.")
    if rows[version][2] == "approved":
        raise Refused(f"Version {version} is already approved and locked.")
    newest = max(rows)
    if newest > version:
        raise Refused(f"A newer version ({newest}) exists. Only the newest version can be approved.")
    first_plan = not any(r[2] == "approved" for r in rows.values())
    if first_plan and con.execute(
        "SELECT 1 FROM exposures WHERE experiment_id = ? LIMIT 1", [experiment_id]
    ).fetchone():
        deny(
            con, now, who, "approve_refused", experiment_id,
            "Data for this experiment already exists. A first plan has to be approved before "
            "any data arrives, so the bar is not set after looking.",
        )

    fingerprint = audit.plan_hash(rows[version][1])
    con.execute("BEGIN")
    con.execute(
        """UPDATE plan_versions SET status = 'approved', approved_by = ?, approved_at = ?, plan_hash = ?
           WHERE experiment_id = ? AND version = ?""",
        [who.actor, now, fingerprint, experiment_id, version],
    )
    audit.append(
        con, now, who.actor, who.role, "plan_approved", experiment_id,
        {"version": version, "plan_hash": fingerprint},
    )
    con.execute("COMMIT")
    return ActionResult(
        status="APPROVED",
        reasons=[f"Version {version} is approved and locked. Changing it now means a new version."],
        details={
            "version": version, "approved_by": who.actor, "approved_at": now.isoformat(),
            "plan_hash": fingerprint, "locked": True,
        },
        next_step="The experiment can run. Ask for health checks and the verdict as it goes.",
    )


def record_decision(con, now, who: Identity, *, experiment_id, decision, reason) -> ActionResult:
    who.require_user()
    require_known(con, experiment_id)
    reason = clean(reason, 1000)
    if not reason:
        raise Refused("A decision needs a reason.")
    if con.execute("SELECT 1 FROM decisions WHERE experiment_id = ?", [experiment_id]).fetchone():
        raise Refused("This experiment already has a decision. It cannot be changed or repeated.")

    version, plan = approved_plan(con, experiment_id)
    verdict = evaluate(con, experiment_id, plan, version, now)
    override = (decision == "ship") != (verdict.status == "SHIP")
    if override and who.role != "reviewer":
        deny(
            con, now, who, "decision_denied", experiment_id,
            f"The verdict is {verdict.status}. Going against the verdict needs a reviewer.",
        )

    fingerprint = con.execute(
        "SELECT plan_hash FROM plan_versions WHERE experiment_id = ? AND version = ?",
        [experiment_id, version],
    ).fetchone()
    con.execute("BEGIN")
    con.execute(
        "INSERT INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [experiment_id, version, fingerprint[0] if fingerprint else None, verdict.status,
         verdict.model_dump_json(), decision, override, reason, who.actor, who.role, now],
    )
    audit.append(
        con, now, who.actor, who.role, "decision_recorded", experiment_id,
        {"decision": decision, "verdict": verdict.status, "is_override": override,
         "plan_version": version, "reason": reason},
    )
    con.execute("COMMIT")
    return ActionResult(
        status="DECISION RECORDED",
        reasons=[
            f"Decision '{decision}' recorded against the verdict {verdict.status}"
            + (" (an override by a reviewer)." if override else ".")
        ],
        details=decision_info(con, experiment_id),
        next_step="Nothing more to do. The decision and the plan stay on record.",
    )


# --- the exploratory segment view ----------------------------------------------


def explore_segment(con, now, who: Identity, *, experiment_id, segment) -> ActionResult:
    """Exploratory only. The look is recorded, whether it is given or refused."""
    from rules.segments import Unavailable, segment_view

    require_known(con, experiment_id)
    version, plan = approved_plan(con, experiment_id)
    try:
        view = segment_view(con, experiment_id, plan, version, now, segment)
    except Unavailable as why:
        record_look(con, now, who, experiment_id, f"explore_segment {segment}: refused")
        audit.append(
            con, now, who.actor, who.role, "segment_refused", experiment_id,
            {"segment": segment, "message": str(why)},
        )
        return ActionResult(
            status="NOT AVAILABLE",
            reasons=[str(why)],
            details={},
            next_step="Ask for the verdict or a health check instead.",
        )
    record_look(con, now, who, experiment_id, f"explore_segment {segment}: given")
    audit.append(
        con, now, who.actor, who.role, "segment_explored", experiment_id,
        {"segment": segment, "plan_version": version},
    )
    return ActionResult(
        status="EXPLORATORY VIEW",
        reasons=[
            "This view is exploratory. It does not change the verdict, which stays "
            f"{view['verdict']}.",
            "Nothing is corrected for looking at several segments, so a difference here can be chance.",
        ],
        details={"segment": view["segment"], "segments": view["segments"], "plan_version": version},
        next_step="Do not ship or stop a test because of this view. If a segment looks worth a "
        "real test, plan a new experiment for it.",
    )
