"""Writes example_tasks.csv: synthetic tasks, not real ones."""
import csv
import random

TASKS, SEED = 200, 1
INCIDENT_RATE = 0.15    # share of tasks with an incident
HEAVY_RATE = 0.06       # share of tasks with 4-7 fix rounds
FIX_RATE = 0.30         # share of the other tasks with one fix round
QUESTION_RATE = 0.20    # share of tasks with one question
COST_MU, COST_SIGMA = 1.2, 1.0  # log-normal cost
UNREVIEWED = 3          # incidents left without a yes/no mark


def make():
    r = random.Random(SEED)
    rows = []
    for i in range(1, TASKS + 1):
        cost = round(r.lognormvariate(COST_MU, COST_SIGMA), 2)
        heavy = r.random() < HEAVY_RATE
        fix = r.choice([4, 5, 6, 7]) if heavy else int(r.random() < FIX_RATE)
        questions = int(r.random() < QUESTION_RATE)
        incident = int(r.random() < INCIDENT_RATE)
        rows.append({"task_id": f"t{i:03d}", "cost": f"{cost:.2f}", "fix_rounds": fix,
                     "questions": questions, "incident": incident,
                     "incident_from_change": "no" if incident else ""})
    for row in [x for x in rows if x["incident"]][-UNREVIEWED:]:
        row["incident_from_change"] = ""
    return rows


if __name__ == "__main__":
    rows = make()
    with open("example_tasks.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
