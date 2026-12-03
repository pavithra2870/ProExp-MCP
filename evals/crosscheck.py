"""Do Python and R agree on the same inputs?  python -m evals.crosscheck"""

import csv
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from data.plan import Metric
from stats.compare import number_range, split_p_value, yes_no_range
from stats.planning import users_for_metric

HERE = Path(__file__).resolve().parent


def find_rscript() -> str:
    found = shutil.which("Rscript")
    if found:
        return found
    installed = sorted(Path("C:/Program Files/R").glob("*/bin/Rscript.exe"))
    if installed:
        return str(installed[-1])
    raise SystemExit("Rscript not found")


def write(folder, name, rows):
    with open(folder / name, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def metric(role, kind, **settings):
    return Metric(name="m", role=role, kind=kind, event="m", good_direction="up", **settings)


def main():
    python = {}  # (check, case, item) -> value
    rng = np.random.default_rng(0)

    split = [
        dict(control=c, treatment=t, share_control=s)
        for c, t, s in ((5862, 5862, 0.5), (6090, 5634, 0.5), (6363, 5622, 0.5),
                        (52, 48, 0.5), (9100, 900, 0.9))
    ]
    for i, s in enumerate(split, 1):
        python["split check", i, "p value"] = split_p_value(
            {"c": s["control"], "t": s["treatment"]},
            {"c": s["share_control"], "t": 1 - s["share_control"]},
        )

    yes_no = [
        dict(x_control=c, n_control=n, x_treatment=t, n_treatment=m, alpha=a)
        for c, n, t, m, a in ((586, 5862, 704, 5862, 0.05), (117, 5862, 230, 5862, 0.025),
                              (3, 200, 9, 210, 0.05), (900, 1000, 880, 1000, 0.01))
    ]
    for i, s in enumerate(yes_no, 1):
        r = yes_no_range(s["x_control"], s["n_control"], s["x_treatment"], s["n_treatment"], s["alpha"])
        python["yes/no range", i, "low"], python["yes/no range", i, "high"] = r.low, r.high

    number, values = [], []
    for i, (n_c, n_t, sd_c, sd_t, alpha) in enumerate(
        ((500, 500, 400, 400, 0.05), (40, 300, 100, 900, 0.05), (2000, 1800, 5, 7, 0.01)), 1
    ):
        control, treatment = rng.normal(1200, sd_c, n_c), rng.normal(1230, sd_t, n_t)
        number.append(dict(case=i, alpha=alpha))
        values += [dict(case=i, group="control", value=repr(float(v))) for v in control]
        values += [dict(case=i, group="treatment", value=repr(float(v))) for v in treatment]
        r = number_range(control, treatment, alpha)
        python["number range", i, "low"], python["number range", i, "high"] = r.low, r.high

    success = [
        dict(p1=p1, p2=p2, power=pw, alpha=a)
        for p1, p2, pw, a in ((0.10, 0.12, 0.8, 0.05), (0.10, 0.12, 1 - 0.2 / 3, 0.05),
                              (0.02, 0.025, 0.9, 0.025), (0.50, 0.45, 0.8, 0.05))
    ]
    for i, s in enumerate(success, 1):
        m = metric("success", "yes_no", baseline=s["p1"], smallest_change=abs(s["p2"] - s["p1"]))
        if s["p2"] < s["p1"]:
            m = m.model_copy(update={"good_direction": "down"})
        python["size: yes/no success", i, "users per group"] = users_for_metric(m, s["alpha"], s["power"])

    guard = []
    for i, (kind, baseline, sd, limit) in enumerate(
        (("number", 1200, 400, 100), ("yes_no", 0.02, None, 0.01), ("yes_no", 0.3, None, 0.02)), 1
    ):
        power = 1 - 0.2 / 3
        m = metric("guardrail", kind, baseline=baseline, baseline_sd=sd, limit=limit)
        spread = sd if kind == "number" else (baseline * (1 - baseline)) ** 0.5
        guard.append(dict(kind=kind, limit=limit, sd=repr(float(spread)), power=power, alpha=0.05))
        label = "number" if kind == "number" else "yes_no"
        python[f"size: {label} guardrail", i, "users per group"] = users_for_metric(m, 0.05, power)

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for name, rows in (("split.csv", split), ("yes_no.csv", yes_no), ("number.csv", number),
                           ("number_values.csv", values), ("size_success.csv", success),
                           ("size_guardrail.csv", guard)):
            write(folder, name, rows)
        done = subprocess.run(
            [find_rscript(), str(HERE / "crosscheck.R"), str(folder)],
            capture_output=True, text=True,
        )
        if done.returncode:
            raise SystemExit(done.stderr)
        print(done.stdout.strip())
        with open(folder / "r_output.csv", newline="", encoding="utf-8") as f:
            from_r = {(r["check"], int(r["case"]), r["item"]): float(r["r"]) for r in csv.DictReader(f)}

    assert set(from_r) == set(python), "Python and R did not cover the same cases"
    rows = [
        dict(check=k[0], case=k[1], item=k[2], python=python[k], r=from_r[k],
             gap=abs(python[k] - from_r[k]),
             relative_gap=abs(python[k] - from_r[k]) / max(abs(from_r[k]), 1e-300))
        for k in python
    ]
    (HERE / "results").mkdir(exist_ok=True)
    write(HERE / "results", "r_check.csv", rows)
    for check in dict.fromkeys(r["check"] for r in rows):
        mine = [r for r in rows if r["check"] == check]
        print(f"{check:<24} {len(mine):>2} numbers, largest gap {max(r['gap'] for r in mine):.2e}"
              f", relative {max(r['relative_gap'] for r in mine):.2e}")
        if check.startswith("size"):
            print("    python / R:", [(int(r["python"]), int(r["r"])) for r in mine])


if __name__ == "__main__":
    main()
