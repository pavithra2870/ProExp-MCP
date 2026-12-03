"""Fill a database with every planted case:  python -m sim"""

import argparse
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from data.db import create_tables, load_experiment
from sim.generate import generate
from sim.scenarios import DEMO_SEED, DEMO_USERS_PER_GROUP, SCENARIOS

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "proexp.duckdb"


def main() -> None:
    parser = argparse.ArgumentParser(description="Create simulated experiments.")
    parser.add_argument("--db", type=Path, default=DEFAULT_PATH)
    parser.add_argument("--seed", type=int, default=DEMO_SEED)
    parser.add_argument("--users-per-group", type=int, default=DEMO_USERS_PER_GROUP)
    parser.add_argument(
        "--now", type=datetime.fromisoformat, help="UTC time to build around (default: now)"
    )
    parser.add_argument(
        "--replace", action="store_true", help="delete the existing database first"
    )
    args = parser.parse_args()
    now = args.now or datetime.now(timezone.utc).replace(tzinfo=None)

    if args.db.exists():
        if not args.replace:
            raise SystemExit(f"{args.db} already exists. Use --replace to rebuild it.")
        args.db.unlink()

    with duckdb.connect(str(args.db)) as con:
        create_tables(con)
        for scenario in SCENARIOS.values():
            experiment = generate(scenario, now, args.seed, args.users_per_group)
            load_experiment(con, experiment)
            print(
                f"{scenario.experiment_id}  {scenario.key:<22}"
                f"{len(experiment.exposures['user_id']):>7} exposures"
                f"{len(experiment.events['user_id']):>8} events"
            )


if __name__ == "__main__":
    main()
