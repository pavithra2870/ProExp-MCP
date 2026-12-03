"""The tables, and loading simulated data into them."""

import duckdb

from data import audit
from data.plan import Plan

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (
    experiment_id VARCHAR PRIMARY KEY,
    name          VARCHAR NOT NULL,
    description   VARCHAR NOT NULL,
    created_at    TIMESTAMP NOT NULL
);
-- Plans are only ever added. A change is a new version; an approved row is
-- never updated. plan_hash is the fingerprint taken at approval.
CREATE TABLE IF NOT EXISTS plan_versions (
    experiment_id VARCHAR NOT NULL,
    version       INTEGER NOT NULL,
    plan_json     VARCHAR NOT NULL,
    status        VARCHAR NOT NULL CHECK (status IN ('draft', 'approved')),
    reason        VARCHAR,
    created_by    VARCHAR NOT NULL,
    created_at    TIMESTAMP NOT NULL,
    approved_by   VARCHAR,
    approved_at   TIMESTAMP,
    plan_hash     VARCHAR,
    PRIMARY KEY (experiment_id, version)
);
-- No primary key on exposures: a user showing up in both groups is a fault
-- we must be able to store and then catch.
CREATE TABLE IF NOT EXISTS exposures (
    experiment_id VARCHAR NOT NULL,
    user_id       VARCHAR NOT NULL,
    variant       VARCHAR NOT NULL,
    device        VARCHAR NOT NULL,
    exposed_at    TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    experiment_id VARCHAR NOT NULL,
    user_id       VARCHAR NOT NULL,
    name          VARCHAR NOT NULL,
    value         DOUBLE NOT NULL,
    occurred_at   TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS looks (
    experiment_id VARCHAR NOT NULL,
    asked_by      VARCHAR NOT NULL,
    what          VARCHAR NOT NULL,
    asked_at      TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    experiment_id VARCHAR PRIMARY KEY,  -- one decision per experiment
    plan_version  INTEGER,
    plan_hash     VARCHAR,
    verdict       VARCHAR NOT NULL,
    verdict_json  VARCHAR NOT NULL,
    decision      VARCHAR NOT NULL,
    is_override   BOOLEAN NOT NULL,
    reason        VARCHAR NOT NULL,
    decided_by    VARCHAR NOT NULL,
    role          VARCHAR NOT NULL,
    decided_at    TIMESTAMP NOT NULL
);
-- Each row carries the fingerprint of the row before it, so an edited or
-- removed row shows up as a break in the chain.
CREATE TABLE IF NOT EXISTS audit_log (
    seq           BIGINT PRIMARY KEY,
    happened_at   TIMESTAMP NOT NULL,
    actor         VARCHAR NOT NULL,
    role          VARCHAR NOT NULL,
    action        VARCHAR NOT NULL,
    experiment_id VARCHAR,
    detail        VARCHAR NOT NULL,
    prev_hash     VARCHAR NOT NULL,
    row_hash      VARCHAR NOT NULL
);
"""


def create_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(SCHEMA)


def _insert(con, table: str, columns: dict) -> None:
    """Insert a dict of equal-length numpy arrays, matched by column name."""
    if len(next(iter(columns.values()))) == 0:
        return
    con.register("incoming", columns)
    con.execute(f"INSERT INTO {table} BY NAME SELECT * FROM incoming")
    con.unregister("incoming")


def approved_plan(con, experiment_id: str):
    """(version, Plan) of the latest approved plan, or (None, None)."""
    row = con.execute(
        """SELECT version, plan_json FROM plan_versions
           WHERE experiment_id = ? AND status = 'approved' ORDER BY version DESC LIMIT 1""",
        [experiment_id],
    ).fetchone()
    if row is None:
        return None, None
    return row[0], Plan.model_validate_json(row[1])


def load_experiment(con, experiment) -> None:
    """Store one simulated experiment with its approved plan, as the simulator."""
    when = experiment.now
    plan_json = experiment.plan.model_dump_json()
    fingerprint = audit.plan_hash(plan_json)
    con.execute("BEGIN")
    con.execute(
        "INSERT INTO experiments VALUES (?, ?, ?, ?)",
        [experiment.experiment_id, experiment.name, experiment.description, when],
    )
    con.execute(
        """INSERT INTO plan_versions (experiment_id, version, plan_json, status, created_by,
               created_at, approved_by, approved_at, plan_hash)
           VALUES (?, 1, ?, 'approved', 'simulator', ?, 'simulator', ?, ?)""",
        [experiment.experiment_id, plan_json, when, when, fingerprint],
    )
    audit.append(
        con, when, "simulator", "system", "plan_approved", experiment.experiment_id,
        {"version": 1, "plan_hash": fingerprint},
    )
    _insert(con, "exposures", experiment.exposures)
    _insert(con, "events", experiment.events)
    con.execute("COMMIT")
