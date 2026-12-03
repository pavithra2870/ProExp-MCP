"""The rules in words, for a person or an assistant to read.

The limits are read from where they live, so this text cannot drift from the code.
"""

from rules import limits


def hours(delta) -> str:
    return f"{int(delta.total_seconds() // 3600)} hours"


def rulebook() -> str:
    return f"""# ProExp-MCP rulebook

Every number and verdict comes from code. Rules are checked in this order, and the first that applies wins.

1. NOT PLANNED: there is no approved plan.
2. INVALID: a data fault. No results are shown.
3. STOP: clear serious harm on a guardrail at a planned safety look.
4. TOO EARLY: the planned users or days are not reached. No results are shown.
5. SHIP: at least one success metric is clearly better, every guardrail is clearly within its limit, and nothing is clearly worse.
6. DON'T SHIP: something is clearly worse.
7. INCONCLUSIVE: anything else.

"Clearly worse" means the whole range is on the bad side of zero. "Serious harm" means that, on a guardrail, the whole range is beyond the plan's limit, using the stricter safety threshold.

## Data faults (starting values, kept in one place)

- Uneven split: a chi-square test of the user counts against the planned split gives p below {limits.SPLIT_P_VALUE}.
- Users in both groups: more than {limits.BOTH_GROUPS_SHARE:.1%} of users and more than {limits.BOTH_GROUPS_USERS} user. Below that limit they are removed and counted.
- Missing day: on a full day a group has no users or no events at all. After the test ends, {hours(limits.LATE_DATA_ALLOWANCE)} are allowed for late data; until then the verdict is TOO EARLY, not INVALID.
- Stale data: while the test runs, the newest record is over {hours(limits.STALE_AFTER)} old.

## Statistics

- Ranges are two-sided, 95% at the default alpha (0.05). Power defaults to 0.8.
- Yes/no metrics: two-proportion test. Number metrics: Welch's t-test.
- Success metrics must be better than control. With several, alpha is divided by how many.
- Guardrails: non-inferiority. They must not be worse than control by more than the plan's limit.
- Safety looks are fixed days in the plan, with a stricter threshold (alpha divided by the number of looks).
- Segment views are exploratory, shown only after the planned end and only when results are allowed. They never change the verdict.

## Not allowed

- Removing days or users after seeing results.
- Showing results while the verdict is NOT PLANNED, INVALID or TOO EARLY.
- Approving a plan or overriding a verdict as an experimenter. Only a reviewer can.
"""
