"""Test a rollback rule on nothing, then break the window on purpose."""
import argparse
import csv
import random
import sys

import new_rule
import old_rule
from old_rule import WINDOW

BREAKS = [  # label, cost multiplier, extra fix rounds per task
    ("nothing changed", 1.0, 0),
    ("cost doubled", 2.0, 0),
    ("cost tripled", 3.0, 0),
    ("two more fix rounds", 1.0, 2),
]
COLUMNS = ["cost", "fix_rounds", "questions", "incident"]  # the check needs these in the CSV header


def read_tasks(path):
    tasks = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            sys.exit(f"{path}: missing columns: {', '.join(missing)}")
        for row in reader:
            tasks.append({
                "cost": float(row["cost"]) if row.get("cost") else None,
                "fix_rounds": float(row["fix_rounds"]) if row.get("fix_rounds") else None,
                "questions": float(row["questions"]) if row.get("questions") else None,
                "incident": int(float(row["incident"])) if row.get("incident") else None,
                "incident_from_change": (row.get("incident_from_change") or "").strip().lower(),
            })
    return tasks


def broken(window, cost_mult=1.0, extra_fix_rounds=0):
    """A copy of the window, made worse on purpose."""
    out = []
    for t in window:
        t = dict(t)
        t["cost"] = t["cost"] * cost_mult
        if t["fix_rounds"] is not None:
            t["fix_rounds"] += extra_fix_rounds
        out.append(t)
    return out


def rollback_rate(verdict, tasks, cost_mult=1.0, extra_fix_rounds=0, runs=1500,
                  baseline_size=30, count_incidents=True):
    """How often the rule says "roll back" on random windows, broken or not."""
    alarms = 0
    for _ in range(runs):
        sample = random.sample(tasks, WINDOW + baseline_size)
        window = broken(sample[:WINDOW], cost_mult, extra_fix_rounds)
        if not count_incidents:
            for t in window:
                t["incident_from_change"] = "no"
        v = verdict("cost", -0.5, sample[WINDOW:], window)
        alarms += v.startswith("ROLL BACK")
    return alarms / runs


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv")
    p.add_argument("--runs", type=int, default=1500)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--baseline", type=int, default=30)
    a = p.parse_args(argv)
    if a.runs < 1 or a.baseline < 1:
        p.error("--runs and --baseline must be at least 1")
    tasks = read_tasks(a.csv)
    need = WINDOW + a.baseline
    if len(tasks) < need:
        sys.exit(f"{a.csv}: {len(tasks)} tasks, need at least {need}")
    if any(t["cost"] is None or t["cost"] <= 0 for t in tasks):
        sys.exit(f"{a.csv}: every task needs a positive cost")
    print(f"{len(tasks)} tasks, {a.runs} random windows of {WINDOW} against {a.baseline} other tasks")
    print()
    print(f'{"rule says roll back":<22}{"old rule":>10}{"new rule":>10}')
    for i, (label, mult, fix) in enumerate(BREAKS):
        random.seed(a.seed)
        old = rollback_rate(old_rule.verdict, tasks, mult, fix, a.runs, a.baseline)
        random.seed(a.seed)
        new = rollback_rate(new_rule.verdict, tasks, mult, fix, a.runs, a.baseline, count_incidents=False)
        print(f"{label:<22}{old:>10.0%}{new:>10.0%}" + ("   <- false alarms" if i == 0 else ""))
    print()
    print("New rule: incidents are not counted here. No change was made, so none can be its cause.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
