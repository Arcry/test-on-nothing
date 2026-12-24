"""A short version of the rule that replaced the old one. Same inputs as old_rule.verdict()."""
from statistics import mean, median

from old_rule import GUARDS, MIN_FOR_GUARDS, WINDOW, vals

MAX_COST_RATIO = 2.0  # was 1.25: the old limit sat inside the normal spread
TASK_CAP = 3.0        # one task adds at most +3 over the baseline mean to a count guard


def verdict(metric, expected, baseline, window):
    window = window[:WINDOW]
    with_incident = [t for t in window if t.get("incident")]
    if any(t.get("incident_from_change") == "yes" for t in with_incident):
        return "ROLL BACK (incident)"
    if len(window) >= MIN_FOR_GUARDS:
        for g, limit in GUARDS.items():
            new, old = vals(window, g), vals(baseline, g)
            if new and old and mean(min(v - mean(old), TASK_CAP) for v in new) > limit:
                return f"ROLL BACK (guard: {g})"
        if median(vals(window, "cost")) / median(vals(baseline, "cost")) > MAX_COST_RATIO:
            return "ROLL BACK (guard: cost)"
    if any(t.get("incident_from_change") not in ("yes", "no") for t in with_incident):
        return "REVIEW INCIDENT"
    new, old = vals(window, metric), vals(baseline, metric)
    if not new or not old:
        return "NO DATA for the target"
    shift = median(new) / median(old) - 1
    hit = shift * expected > 0 and abs(shift) >= abs(expected) / 2
    return "ACCEPT" if hit else f"TARGET MISSED ({shift:+.0%})"
