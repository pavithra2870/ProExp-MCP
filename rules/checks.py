"""Data checks and progress. Nothing here looks at whether the change worked."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from data.plan import Plan
from data.rows import group_days, newest_record, per_user
from rules import limits
from stats.compare import split_p_value


@dataclass(frozen=True)
class Window:
    start: datetime  # first moment of the test
    end: datetime  # first moment after the planned days

    @classmethod
    def of(cls, plan: Plan):
        start = datetime.combine(plan.start_date, time())
        return cls(start, start + timedelta(days=plan.planned_days))


@dataclass
class Health:
    faults: list  # each: {"fault": ..., "message": ..., plus details}
    waiting_for_late_data: bool
    users: int  # counted users, without those in both groups
    users_removed: int
    days_completed: int


def check_data(con, experiment_id: str, plan: Plan, now: datetime) -> Health:
    window = Window.of(plan)
    ended = now >= window.end
    cutoff = min(now, window.end)
    faults = []

    # Users in both groups, then the split on whoever is left
    users = per_user(con, experiment_id, window.start, cutoff, [])
    unknown = set(users["variant"]) - set(plan.split)
    if unknown:
        raise ValueError(f"groups that are not in the plan: {sorted(unknown)}")
    total = len(users["variant"])
    both = int((users["groups"] > 1).sum())
    if both > limits.BOTH_GROUPS_USERS and both > limits.BOTH_GROUPS_SHARE * total:
        faults.append(
            {
                "fault": "users_in_both_groups",
                "message": f"{both} of {total} users ({both / total:.1%}) were in both groups.",
                "users_in_both": both,
            }
        )

    kept = users["variant"][users["groups"] == 1]
    counts = {group: int((kept == group).sum()) for group in plan.split}
    if len(kept) and split_p_value(counts, plan.split) < limits.SPLIT_P_VALUE:
        expected = "/".join(f"{share:.0%}" for share in plan.split.values())
        got = "/".join(f"{counts[g] / len(kept):.1%}" for g in plan.split)
        faults.append(
            {
                "fault": "uneven_split",
                "message": f"Expected {expected}, got {got}.",
                "users_per_group": counts,
            }
        )

    # Missing days and stale data
    newest = newest_record(con, experiment_id, now)
    waiting = False
    with_users, with_events = group_days(con, experiment_id, window.start, cutoff)

    def empty_days(before):
        """Group-days from the start up to (not including) this date with nothing logged."""
        found = []
        day = window.start.date()
        while day < before:
            for group in plan.split:
                missing = [
                    what
                    for what, seen in (("users", with_users), ("events", with_events))
                    if (day, group) not in seen
                ]
                if missing:
                    number = (day - window.start.date()).days + 1
                    found.append(
                        {"day": number, "date": day.isoformat(), "group": group, "missing": missing}
                    )
            day += timedelta(days=1)
        return found

    if not ended:
        if now - (newest or window.start) > limits.STALE_AFTER:
            hours = (now - (newest or window.start)).total_seconds() / 3600
            faults.append(
                {"fault": "stale_data", "message": f"No new data for {hours:.0f} hours."}
            )
        # Today is not over. Days after the newest record are the stale check's job.
        up_to = window.start.date()
        if newest:
            up_to = min(now.date(), newest.date() + timedelta(days=1))
        empty = empty_days(up_to)
    else:
        empty = empty_days(window.end.date())
        if empty and now - window.end < limits.LATE_DATA_ALLOWANCE:
            waiting, empty = True, []

    if empty:
        where = ", ".join(f"day {e['day']} {e['group']} ({' and '.join(e['missing'])})" for e in empty)
        faults.append(
            {"fault": "missing_day", "message": f"Nothing logged for: {where}.", "empty": empty}
        )

    return Health(
        faults=faults,
        waiting_for_late_data=waiting,
        users=len(kept),
        users_removed=both,
        days_completed=max(0, min(plan.planned_days, (now - window.start).days)),
    )
