"""The audit log: who did what and when, in a chain that shows edits.

This makes tampering visible, not impossible. Anyone who can rewrite the whole
file could rebuild the whole chain. What it catches is an edit to part of it.
"""

import hashlib
import json
from datetime import datetime


class IntegrityError(Exception):
    pass


def plan_hash(plan_json: str) -> str:
    return hashlib.sha256(plan_json.encode("utf-8")).hexdigest()


def _row_hash(prev_hash, seq, when, actor, role, action, experiment_id, detail) -> str:
    parts = [prev_hash, str(seq), when.isoformat(), actor, role, action, experiment_id or "", detail]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def append(con, when: datetime, actor: str, role: str, action: str, experiment_id, detail: dict):
    last = con.execute("SELECT seq, row_hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    seq, prev = (last[0] + 1, last[1]) if last else (1, "")
    text = json.dumps(detail, sort_keys=True, default=str)
    con.execute(
        "INSERT INTO audit_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [seq, when, actor, role, action, experiment_id, text, prev,
         _row_hash(prev, seq, when, actor, role, action, experiment_id, text)],
    )


def verify(con) -> None:
    """Raise IntegrityError if the log or anything it vouches for has been changed."""
    expected_seq, expected_prev = 1, ""
    approvals, decided = {}, set()
    rows = con.execute(
        """SELECT seq, happened_at, actor, role, action, experiment_id, detail, prev_hash, row_hash
           FROM audit_log ORDER BY seq"""
    ).fetchall()
    for seq, when, actor, role, action, experiment_id, detail, prev, row in rows:
        if seq != expected_seq:
            raise IntegrityError(f"The audit log is missing entry {expected_seq}.")
        if prev != expected_prev or row != _row_hash(
            prev, seq, when, actor, role, action, experiment_id, detail
        ):
            raise IntegrityError(f"The audit log entry {seq} was changed.")
        expected_seq, expected_prev = seq + 1, row
        if action == "plan_approved":
            approvals[(experiment_id, json.loads(detail)["version"])] = json.loads(detail)["plan_hash"]
        if action == "decision_recorded":
            decided.add(experiment_id)

    for experiment_id, version, plan_json, stored in con.execute(
        "SELECT experiment_id, version, plan_json, plan_hash FROM plan_versions WHERE status = 'approved'"
    ).fetchall():
        logged = approvals.get((experiment_id, version))
        if logged is None:
            raise IntegrityError(
                f"The audit log has no approval for plan version {version} of {experiment_id}."
            )
        if not (plan_hash(plan_json) == stored == logged):
            raise IntegrityError(
                f"The approved plan version {version} of {experiment_id} was changed after approval."
            )
    for (experiment_id,) in con.execute("SELECT experiment_id FROM decisions").fetchall():
        if experiment_id not in decided:
            raise IntegrityError(f"The audit log has no record of the decision on {experiment_id}.")
