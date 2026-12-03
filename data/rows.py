"""The SQL. Everything is limited to records from the start up to a cut-off time."""

import numpy as np

# One row per user: group, how many groups they appear in, and one column per metric.
PER_USER = """
WITH x AS (
    SELECT user_id, min(variant) AS variant, count(DISTINCT variant) AS groups,
           min(exposed_at) AS first_seen{segment_in}
    FROM exposures
    WHERE experiment_id = $id AND exposed_at >= $start AND exposed_at < $cutoff
    GROUP BY user_id
),
e AS (  -- one row per user and event name, counting only events after exposure
    SELECT e.user_id, e.name, avg(e.value) AS value
    FROM events e JOIN x USING (user_id)
    WHERE e.experiment_id = $id AND e.occurred_at >= x.first_seen AND e.occurred_at < $cutoff
    GROUP BY e.user_id, e.name
)
SELECT any_value(x.variant) AS variant, any_value(x.groups) AS groups{segment_out}{columns}
FROM x LEFT JOIN e USING (user_id)
GROUP BY x.user_id
ORDER BY x.user_id
"""


# The only parts of the data a segment view may split by. The column name comes from
# this list and never from the caller.
SEGMENTS = {"device": "device"}


def per_user(con, experiment_id, start, cutoff, event_names, segment=None) -> dict:
    """Arrays with one entry per user. A metric column is NaN if the event never happened.
    With a segment, also a "segment" array (one of the allowed names in SEGMENTS)."""
    columns = "".join(
        f", max(e.value) FILTER (WHERE e.name = $event{i}) AS m{i}"
        for i in range(len(event_names))
    )
    values = {"id": experiment_id, "start": start, "cutoff": cutoff}
    values |= {f"event{i}": name for i, name in enumerate(event_names)}
    segment_in = segment_out = ""
    if segment is not None:
        column = SEGMENTS[segment]  # a KeyError, not SQL, for anything else
        segment_in = f", min({column}) AS segment"
        segment_out = ", any_value(x.segment) AS segment"
    sql = PER_USER.format(columns=columns, segment_in=segment_in, segment_out=segment_out)
    got = con.execute(sql, values).fetchnumpy()
    out = {
        "variant": np.asarray(got["variant"], dtype=object),
        "groups": np.asarray(got["groups"], dtype=int),
        "events": {
            name: np.ma.filled(np.ma.asarray(got[f"m{i}"], dtype=float), np.nan)
            for i, name in enumerate(event_names)
        },
    }
    if segment is not None:
        out["segment"] = np.asarray(got["segment"], dtype=object)
    return out


def newest_record(con, experiment_id, now):
    return con.execute(
        """SELECT max(t) FROM (
               SELECT max(exposed_at) AS t FROM exposures
               WHERE experiment_id = $id AND exposed_at <= $now
               UNION ALL
               SELECT max(occurred_at) FROM events
               WHERE experiment_id = $id AND occurred_at <= $now)""",
        {"id": experiment_id, "now": now},
    ).fetchone()[0]


def group_days(con, experiment_id, start, cutoff) -> tuple[set, set]:
    """The (date, group) pairs that have users, and those that have events."""
    values = {"id": experiment_id, "start": start, "cutoff": cutoff}
    with_users = con.execute(
        """SELECT DISTINCT exposed_at::DATE, variant FROM exposures
           WHERE experiment_id = $id AND exposed_at >= $start AND exposed_at < $cutoff""",
        values,
    ).fetchall()
    with_events = con.execute(
        """SELECT DISTINCT e.occurred_at::DATE, x.variant
           FROM events e
           JOIN (SELECT DISTINCT user_id, variant FROM exposures WHERE experiment_id = $id) x
             USING (user_id)
           WHERE e.experiment_id = $id AND e.occurred_at >= $start AND e.occurred_at < $cutoff""",
        values,
    ).fetchall()
    return set(with_users), set(with_events)
