import random
from statistics import mean, median

WINDOW, MIN_FOR_GUARDS = 5, 3
GUARDS = {"questions": 1.0, "fix_rounds": 1.0}  # max rise in mean per task
MAX_COST_RATIO = 1.25

def vals(tasks, key):
    return [t[key] for t in tasks if t.get(key) is not None]

def verdict(metric, expected, baseline, window):
    """expected: e.g. -0.5 for "down 50%". baseline, window: one dict per task."""
    window = window[:WINDOW]
    if any(t.get("incident") for t in window):
        return "ROLL BACK (incident)"
    if len(window) >= MIN_FOR_GUARDS:
        for g, limit in GUARDS.items():
            new, old = vals(window, g), vals(baseline, g)
            if new and old and mean(new) - mean(old) > limit:
                return f"ROLL BACK (guard: {g})"
        if median(vals(window, "cost")) / median(vals(baseline, "cost")) > MAX_COST_RATIO:
            return "ROLL BACK (guard: cost)"
    new, old = vals(window, metric), vals(baseline, metric)
    if not new or not old:
        return "NO DATA for the target"
    shift = median(new) / median(old) - 1
    hit = shift * expected > 0 and abs(shift) >= abs(expected) / 2
    return "ACCEPT" if hit else f"TARGET MISSED ({shift:+.0%})"

def false_alarm_rate(tasks, runs=1500, baseline_size=30):
    """How often the rule says "roll back" when nothing changed."""
    alarms = 0
    for _ in range(runs):
        sample = random.sample(tasks, WINDOW + baseline_size)
        v = verdict("cost", -0.5, sample[WINDOW:], sample[:WINDOW])
        alarms += v.startswith("ROLL BACK")
    return alarms / runs
