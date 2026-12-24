"""The task log, the check of the rollback rule on it, and trials of setup changes. Run with a command name."""
import argparse
import random
import sys
import time
from pathlib import Path
from statistics import mean, median

if sys.version_info < (3, 10):
    sys.exit("test-on-nothing needs Python 3.10 or newer; this is Python %d.%d" % sys.version_info[:2])

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # the repository root: new_rule.py
import new_rule  # noqa: E402
import tasklog  # noqa: E402

N = new_rule.WINDOW           # sessions the rule judges
BASELINE = 30                 # sessions it compares them with
AUTO = ["cost", "human_turns", "subagents"]  # targets the log fills by itself
BY_HAND = ["fix_rounds", "questions"]        # targets that need marks.csv
BREAKS = [("nothing changed", 1.0), ("cost x1.5", 1.5), ("cost doubled", 2.0), ("cost tripled", 3.0)]
TRIAL_COLUMNS = ["trial_id", "started", "change", "metric", "expected", "n", "baseline", "project", "rule",
                 "thresholds", "check", "before", "setup_user", "setup_project", "status", "script_verdict",
                 "decision", "reason", "decided", "window", "note"]
THRESHOLDS = (f"Roll back if an incident was caused by the change; or median cost is more than "
              f"{new_rule.MAX_COST_RATIO:g} times the baseline; or fix_rounds or questions, where recorded, rise by "
              f"more than 1 per session on average (one session adds at most {new_rule.TASK_CAP:g}). Accept if the "
              f"median of the target moves the expected way by at least half of the expected shift. A row is a "
              f"session up to its first pause longer than {tasklog.PAUSE_HOURS} hours.")
STATUS = {"keep": "accepted", "roll-back": "rolled_back", "drop": "dropped"}


def stop(message):
    sys.exit(message)


def number(text):
    return float(text) if text else None


def usable_shift(expected):
    """A finite signed fraction that a median can move by."""
    return -1 < expected <= 10 and expected != 0


def against_script(script_verdict, decision):
    """The person went against a clear script verdict."""
    return ((script_verdict.startswith("ROLL BACK") and decision == "keep")
            or (script_verdict == "ACCEPT" and decision == "roll-back"))


def project_list(tasks):
    """The projects of the log with their sessions that can go into the rule, the fullest first."""
    good = {}
    for t in tasks:
        if t["project"]:
            fits = t["closed"] and t["human_turns"] >= 1 and t["cost"] > 0
            good[t["project"]] = good.get(t["project"], 0) + fits
    return ", ".join(f"{name} ({n})" for name, n in sorted(good.items(), key=lambda p: (-p[1], p[0]))[:10])


def need_project(tasks, project):
    if project and all(t["project"] != project for t in tasks):
        stop(f"no project {project!r} in the log; it has: {project_list(tasks)}")


def load_tasks(folder, now, project=""):
    """Rows of the log joined with the marks, and why some of them stay out of the rule."""
    marks = tasklog.read_marks(folder)
    tasks, left_out = [], {"no human turn": 0, "no cost": 0, "another project": 0}
    for r in tasklog.read_journal(folder):
        m = marks.get(r["session"], {})
        try:
            t = dict(r, fix_rounds=number(m.get("fix_rounds")), questions=number(m.get("questions")),
                     incident=number(m.get("incident")),
                     incident_from_change=(m.get("incident_from_change") or "").lower())
        except ValueError:
            stop(f"marks.csv, session {r['session']}: fix_rounds, questions and incident must be numbers or empty")
        t["closed"] = tasklog.is_closed(r, now)
        reason = ("another project" if project and r["project"] != project else
                  "no human turn" if r["human_turns"] < 1 else "no cost" if r["cost"] <= 0 else "")
        t["ok"] = not reason
        if reason:
            left_out[reason] += 1
        tasks.append(t)
    return tasks, left_out


def vals(tasks, key):
    return [t[key] for t in tasks if t.get(key) is not None]


def judge(metric, expected, baseline, window):
    try:
        return new_rule.verdict(metric, expected, baseline, window)
    except ZeroDivisionError:
        return "NO DATA for the target (the baseline median is 0)"


def rollback_rate(pool, cost_mult, runs, r):
    """How often the rule says "roll back" on random windows from the pool, made worse or not."""
    alarms = 0
    for _ in range(runs):
        sample = r.sample(pool, N + BASELINE)
        window = [dict(t, cost=t["cost"] * cost_mult, incident_from_change="no") for t in sample[:N]]
        alarms += judge("cost", -0.5, sample[N:], window).startswith("ROLL BACK")
    return alarms / runs


def rates(pool, runs=1500, seed=7, resamples=100):
    """For each break: the rate, and a 95% interval from resampling the sessions."""
    out = []
    for label, mult in BREAKS:
        r = random.Random(seed)
        rate = rollback_rate(pool, mult, runs, r)
        boot = sorted(rollback_rate(r.choices(pool, k=len(pool)), mult, max(runs // 10, 1), r)
                      for _ in range(resamples))
        low = boot[int(len(boot) * 0.025)] if boot else rate
        high = boot[min(int(len(boot) * 0.975), len(boot) - 1)] if boot else rate
        out.append((label, rate, min(low, rate), max(high, rate)))
    return out


def pool_for_check(tasks):
    return [t for t in tasks if t["ok"] and t["closed"]]


def need_pool(pool):
    if len(pool) < N + BASELINE:
        stop(f"{len(pool)} sessions can go into the check, need at least {N + BASELINE} "
             f"({N} to judge, {BASELINE} to compare with). The log keeps growing by itself; no trial yet.")


def open_trials(folder):
    return [t for t in tasklog.read_csv(folder / "trials.csv", TRIAL_COLUMNS) if t["status"] == "open"]


def save_trials(folder, trials):
    tasklog.write_atomic(folder / "trials.csv", tasklog.csv_text(TRIAL_COLUMNS, trials))


def describe(folder):
    return f"log: {folder / 'sessions.csv'}"


# --- commands ---------------------------------------------------------------------------------------------------

def cmd_log(a, folder, now):
    tasks, left_out = load_tasks(folder, now)
    print(describe(folder))
    if not tasks:
        print("0 sessions. The log is built from Claude Code's session files; none were found.")
        return 0
    pool = pool_for_check(tasks)
    print(f"{len(tasks)} sessions, {tasks[0]['started'][:10]} to {tasks[-1]['started'][:10]} (UTC)")
    print(f"{len(pool)} can go into the rule; left out: {left_out['no human turn']} with no human turn, "
          f"{left_out['no cost']} with no cost, {sum(t['ok'] and not t['closed'] for t in tasks)} still open "
          f"(quiet for less than {tasklog.PAUSE_HOURS} h)")
    if pool:
        print(f"median cost {median(vals(pool, 'cost')):.2f} units, median human turns "
              f"{median(vals(pool, 'human_turns')):g}; {sum(bool(t['setup_user']) for t in tasks)} sessions have "
              f"a setup version (recorded only while the plugin's hook runs)")
    if project_list(tasks):
        print(f"projects: {project_list(tasks)}")
    unknown = sorted({m for t in tasks for m in t["unknown_models"].split(";") if m})
    if unknown:
        print(f"no weight for: {', '.join(unknown)}. Their tokens are counted at the default weight; "
              f"add them to weights.json in the log's folder: " '{"models": {"<name>": [5 numbers]}}')
    by_text = sum(t["turns_by"] == "text" for t in tasks)
    if by_text:
        print(f"{by_text} sessions come from a Claude Code version that does not mark human turns; "
              f"there they are guessed from the text.")
    trials = open_trials(folder)
    print(f"open trial: {trials[0]['trial_id']} ({trials[0]['change']})" if trials else "no open trial")
    return 0


def cmd_check(a, folder, now):
    tasks, left_out = load_tasks(folder, now, a.project)
    need_project(tasks, a.project)
    pool = pool_for_check(tasks)
    need_pool(pool)
    if a.metric:
        check_metric(a.metric, pool)
    weights = tasklog.load_weights(folder)
    print(f"{len(tasks)} sessions in the log; {len(pool)} go into the check")
    print(f"left out: {left_out['no human turn']} with no human turn, {left_out['no cost']} with no cost, "
          f"{sum(t['ok'] and not t['closed'] for t in tasks)} still open, "
          f"{left_out['another project']} of another project")
    print(f"{a.runs} random windows of {N} against {BASELINE} others, seed {a.seed}; "
          f"cost in units (weights of {weights['as_of']})")
    print()
    print(f"{'rule says roll back':<22}{'share':>7}   95% interval")
    table = rates(pool, a.runs, a.seed)
    for i, (label, rate, low, high) in enumerate(table):
        print(f"{label:<22}{rate:>7.0%}   {low:.0%} to {high:.0%}" + ("   <- false alarms" if i == 0 else ""))
    print()
    nothing, doubled = table[0][1], table[2][1]
    print(f"With nothing changed, this rule says \"roll back\" in {nothing:.0%} of windows.")
    print(f"When every session in the window costs twice as much, it says \"roll back\" in {doubled:.0%}: "
          f"it misses a doubled cost in {1 - doubled:.0%} of windows.")
    if doubled - nothing < 0.2:
        print("These two numbers are close. On your sessions this rule cannot tell a doubled cost from no change.")
    print(f"The cost limit is {new_rule.MAX_COST_RATIO:g} times the baseline median.")
    for g in BY_HAND:
        k = len(vals(pool, g))
        print(f"{g}: " + (f"recorded for {k} of {len(pool)} sessions" if k else "not recorded, this guard is off"))
    print("Incidents are not counted here. No change was made, so none can be its cause.")
    print("The interval comes from resampling your sessions. Random windows mix weeks; real windows are "
          "consecutive, so read the table as rough.")
    return 0


def check_metric(metric, pool):
    if metric not in AUTO + BY_HAND:
        stop(f"The log has no column {metric!r}. It fills these by itself: {', '.join(AUTO)}. You can keep "
             f"{' or '.join(BY_HAND)} by hand in marks.csv. A number that was not recorded before the change "
             f"cannot be judged after it.")
    values = vals(pool, metric)
    if not values:
        stop(f"Target {metric}: nothing is recorded yet. Fill it in marks.csv for past sessions first, "
             f"or pick one of: {', '.join(AUTO)}.")
    if not median(values):
        stop(f"Target {metric}: its median is 0, so a relative shift cannot be scored. Pick another target.")


def cmd_open(a, folder, now):
    if open_trials(folder):
        stop(f"trial {open_trials(folder)[0]['trial_id']} is open. One trial at a time: decide it or drop it first.")
    if not a.expected:
        stop("--expected must not be 0: write the shift you expect, for example -0.3 for \"down 30%\"")
    if not usable_shift(a.expected):
        stop("--expected is a signed fraction: write -0.3 for \"down 30%\"")
    tasks, _ = load_tasks(folder, now, a.project)
    need_project(tasks, a.project)
    pool = pool_for_check(tasks)
    need_pool(pool)
    check_metric(a.metric, pool)
    table = rates(pool, resamples=0)
    user, project = tasklog.fingerprint(folder, a.project_dir)
    trials = tasklog.read_csv(folder / "trials.csv", TRIAL_COLUMNS)
    day = time.strftime("t-%Y%m%d", time.gmtime(now))
    taken = {t["trial_id"] for t in trials}
    trial = dict.fromkeys(TRIAL_COLUMNS, "")
    trial.update(trial_id=next(i for i in [day] + [f"{day}-{k}" for k in range(2, 1000)] if i not in taken),
                 started=tasklog.iso(now),
                 change=a.change, metric=a.metric, expected=f"{a.expected:g}", n=N, baseline=BASELINE,
                 project=a.project, rule="built-in", thresholds=THRESHOLDS,
                 check="; ".join(f"{label} {rate:.0%}" for label, rate, _, _ in table), before=a.before,
                 setup_user=user, setup_project=project, status="open", note=a.note)
    save_trials(folder, trials + [trial])
    print(f"trial {trial['trial_id']} is open, started {trial['started']}")
    print(f"target {a.metric}, expected {a.expected:+.0%}; the rule: {THRESHOLDS}")
    print(f"the rule on your past sessions: {trial['check']}")
    print(f"Make the change now. Sessions that start after this moment count; the verdict comes after {N} of them "
          f"are over (quiet for {tasklog.PAUSE_HOURS} h).")
    return 0


def split(tasks, started, n, size):
    """Baseline: sessions over before the start. Window: the first n that started after it, once they are over."""
    baseline = [t for t in tasks if t["ok"] and t["ended_ts"] < started][-size:]
    across = sum(t["ok"] and t["started_ts"] <= started <= t["ended_ts"] for t in tasks)
    window, waiting = [], 0
    for t in (t for t in tasks if t["started_ts"] > started):
        if len(window) == n:
            break
        if not t["closed"] and t["ok"]:  # an open session may still grow: wait for it, and for those after it
            waiting = sum(u["ok"] and not u["closed"] for u in tasks if u["started_ts"] > started)
            break
        if t["ok"]:
            window.append(t)
    return baseline, window, across, waiting


def evaluate(folder, trial, now):
    started = tasklog.parse_ts(trial["started"])
    try:
        expected, n, size = float(trial["expected"]), int(trial["n"]), int(trial["baseline"])
    except ValueError:
        stop(f"trials.csv, trial {trial['trial_id']}: expected, n and baseline must be numbers")
    if started is None or not usable_shift(expected) or n != N or size < 1 or trial["metric"] not in AUTO + BY_HAND:
        stop(f"trials.csv, trial {trial['trial_id']}: the row was changed by hand and cannot be judged "
             f"(started, metric, expected, n={N}, baseline)")
    tasks, _ = load_tasks(folder, now, trial["project"])
    baseline, window, across, waiting = split(tasks, started, n, size)
    if not baseline:
        stop(f"no sessions were over before {trial['started']}, nothing to compare with")
    unmarked = [t for t in window if t["incident"] is None]
    if any(t["incident"] and t["incident_from_change"] == "yes" for t in window):
        v = "ROLL BACK (incident)"
    elif len(window) < n:
        v = f"WAIT ({len(window)} of {n} sessions)"
    elif unmarked:
        v = f"REVIEW INCIDENTS ({len(unmarked)} of {n} sessions not marked)"
    else:
        v = judge(trial["metric"], expected, baseline, window)
    return v, baseline, window, across, waiting, unmarked


def mixed_versions(folder, sessions, key, what):
    """Say so when the sessions ran on more than one version of a setup."""
    versions = list(dict.fromkeys(t[key] for t in sessions if t[key]))
    if len(versions) > 1:
        names = tasklog.setup_diff(folder, versions[0], versions[-1])
        print(f"the window ran on {len(versions)} versions of your {what}, so it mixes changes. "
              f"Files that differ: {', '.join(names[:10]) or 'unknown'}" + (" ..." if len(names) > 10 else ""))


def overrides(trials):
    """Decided trials where the person went against a clear script verdict."""
    decided = [t for t in trials if t["decision"] in ("keep", "roll-back")]
    against = [t for t in decided if against_script(t["script_verdict"], t["decision"])]
    return len(against), len(decided)


def the_open_trial(folder):
    trials = open_trials(folder)
    if len(trials) != 1:
        stop(f"{len(trials)} open trials in trials.csv, need exactly one")
    return trials[0]


def cmd_verdict(a, folder, now):
    trial = the_open_trial(folder)
    v, baseline, window, across, waiting, unmarked = evaluate(folder, trial, now)
    metric, expected = trial["metric"], float(trial["expected"])
    print(f"trial {trial['trial_id']}: {trial['change']}")
    print(f"started {trial['started']}, target {metric}, expected {expected:+.0%}"
          + (f", project {trial['project']}" if trial["project"] else ""))
    print(f"window: {len(window)} of {trial['n']} sessions that started after it and are over; "
          f"baseline: {len(baseline)} sessions over before it")
    if across or waiting:
        print(f"left out: {across} that were running at the start; still open after it: {waiting}")
    if window:
        print()
        print(f"{'':<22}{'baseline':>10}{'window':>10}")
        for key, how in (("cost", median), ("human_turns", median), ("subagents", mean), ("fix_rounds", mean),
                         ("questions", mean)):
            old, new = vals(baseline, key), vals(window, key)
            cells = "".join(f"{how(x):>10.2f}" if x else f"{'-':>10}" for x in (old, new))
            print(f"{key + ' (' + how.__name__ + ')':<22}{cells}")
        old, new = vals(baseline, metric), vals(window, metric)
        if old and new and median(old):
            print(f"target {metric}: median {median(old):.2f} -> {median(new):.2f} "
                  f"({median(new) / median(old) - 1:+.0%}), expected {expected:+.0%}")
        for g in BY_HAND:
            if not (vals(baseline, g) and vals(window, g)):
                print(f"guard on {g}: skipped, not recorded on both sides")
        mixed_versions(folder, window, "setup_user", "user setup")
        for project in dict.fromkeys(t["project"] for t in window):
            mixed_versions(folder, [t for t in window if t["project"] == project], "setup_project", "project setup")
        blind = sum(not t["setup_user"] for t in window)
        if blind:
            print(f"{blind} window sessions have no setup version (the hook did not run), other changes cannot be seen")
    print()
    if trial["thresholds"] != THRESHOLDS:
        print("the rule in this version of the plugin is not the one written down when the trial was opened; "
              "this verdict uses the current rule")
    print(f"verdict: {v}")
    if v.startswith("REVIEW"):
        for t in window:
            if t["incident"] is None or (t["incident"] and t["incident_from_change"] not in ("yes", "no")):
                print(f"  mark: {t['session']}  started {t['started']}  {t['project']}  cost {t['cost']:.2f}  "
                      f"human turns {t['human_turns']}")
        print("  for each: trial.py mark SESSION --incident 0, or --incident 1 --from-change yes|no")
    against, decided = overrides(tasklog.read_csv(folder / "trials.csv", TRIAL_COLUMNS))
    print(f"decided trials: {decided}; the person went against the script in {against}")
    return 0


def cmd_decide(a, folder, now):
    trial = the_open_trial(folder)
    if a.decision == "drop":
        v, window = "", []
    else:
        v, _, window, _, _, _ = evaluate(folder, trial, now)
    against = against_script(v, a.decision)
    if (against or a.decision == "drop") and not a.reason:
        stop(f"the script says {v or 'nothing yet'}; --reason is required to {a.decision} against it"
             if against else "--reason is required to drop a trial")
    trials = tasklog.read_csv(folder / "trials.csv", TRIAL_COLUMNS)
    for t in trials:
        if t["trial_id"] == trial["trial_id"]:
            t.update(status=STATUS[a.decision], script_verdict=v, decision=a.decision, reason=a.reason,
                     decided=tasklog.iso(now), window=" ".join(f"{w['session']}={w['cost']:.4f}" for w in window))
    save_trials(folder, trials)
    print(f"trial {trial['trial_id']}: {STATUS[a.decision]}; the script said: {v or '-'}")
    if a.decision == "roll-back":
        print(f"Restore the old version yourself: {trial['before'] or 'no way back was recorded'}")
    return 0


def cmd_mark(a, folder, now):
    known = {r["session"] for r in tasklog.read_journal(folder)}
    found = [s for s in known if s.startswith(a.session)]
    if len(found) != 1:
        stop(f"{len(found)} sessions in the log start with {a.session!r}, need exactly one")
    if a.from_change and not a.incident:
        stop("--from-change goes with --incident 1")
    marks = tasklog.read_marks(folder)
    row = marks.setdefault(found[0], dict.fromkeys(tasklog.MARK_COLUMNS, ""))
    row["session"] = found[0]
    for key, value in (("incident", a.incident), ("fix_rounds", a.fix_rounds), ("questions", a.questions)):
        if value is not None:
            row[key] = str(value)
    if a.incident is not None:
        row["incident_from_change"] = a.from_change or ""
    if a.note:
        row["note"] = a.note
    columns = list(dict.fromkeys(tasklog.MARK_COLUMNS + [k for m in marks.values() for k in m]))  # keep added ones
    tasklog.write_atomic(folder / "marks.csv", tasklog.csv_text(columns, marks.values()))
    print(f"marked {found[0]}")
    return 0


def cmd_selfcheck(a, folder, now):
    """Numbers only: is the log reading your session files correctly?"""
    state = tasklog.load_state(folder)
    files = list(state["files"].values())
    rows = tasklog.read_journal(folder)
    main = [f for f in files if not f["sub"]]
    messages = sum(m[5] for f in files for b in f["h"].values() for m in b["m"].values())
    counted = sum(sum(m[:5]) for f in files for b in f["h"].values() for m in b["m"].values())
    naive = sum(f["naive"] for f in files)
    print(f"session files read: {len(main)} main, {len(files) - len(main)} of subagents; rows: {len(rows)}")
    print(f"main files with no row (no dated record, or only a copy of another session): {len(main) - len(rows)}")
    print(f"files that could not be read: {a.sync_failed}")
    print(f"records that could not be read: {sum(f['skipped'] for f in files)}")
    print(f"messages counted once: {messages}; tokens: {counted}")
    print(f"tokens if every record were added up: {naive} ({naive / counted:.2f} times more)" if counted else
          "no tokens were found: the format of the session files may have changed")
    by_sid = {}
    for f in files:
        by_sid[f["sid"]] = by_sid.get(f["sid"], 0) + sum(sum(m[:5]) for b in f["h"].values() for m in b["m"].values())
    ratios = sorted(f["cs"] / by_sid[f["sid"]] for f in main if f["cs"] and by_sid.get(f["sid"]))
    if ratios:
        print(f"Claude Code's own token total against this log, in {len(ratios)} sessions that have one: median "
              f"{median(ratios):.2f}, middle 80% from {ratios[len(ratios) // 10]:.2f} "
              f"to {ratios[len(ratios) * 9 // 10]:.2f}")
    else:
        print("Claude Code's own token total: not found in the session files, nothing to compare with")
    print(f"sessions with a human turn: {sum(r['human_turns'] >= 1 for r in rows)}; turns guessed from text in "
          f"{sum(r['turns_by'] == 'text' for r in rows)}")
    print(f"sessions with a model that has no weight: {sum(bool(r['unknown_models']) for r in rows)}")
    print(f"sessions with a setup version: {sum(bool(r['setup_user']) for r in rows)}")
    print(f"sessions that went on after a pause of {tasklog.PAUSE_HOURS} h: "
          f"{sum(r['later_activity'] == 'yes' for r in rows)} (the row covers the part before the pause)")
    errors = folder / "errors.log"
    print(f"hook errors logged: {len(errors.read_text('utf-8').splitlines()) if errors.exists() else 0}")
    print(f"last sync: {a.sync_seconds:.1f} s, {a.sync_read} files read again")
    return 0


def main(argv=None, now=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--no-sync", action="store_true", help="do not read the session files first")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("log", help="bring the log up to date and say what is in it").set_defaults(run=cmd_log)
    c = sub.add_parser("check", help="how often the rule says roll back on your sessions, changed or not")
    c.add_argument("--project", default="", help="only sessions of this project, as written in the log")
    c.add_argument("--metric", help="the target you plan to use; stops when it cannot be scored")
    c.add_argument("--runs", type=int, default=1500)
    c.add_argument("--seed", type=int, default=7)
    c.set_defaults(run=cmd_check)
    o = sub.add_parser("open", help="write the trial's row. Run it before the change")
    o.add_argument("--change", required=True, help="one sentence: what is changed")
    o.add_argument("--metric", required=True)
    o.add_argument("--expected", required=True, type=float, help="signed fraction: -0.3 is down 30%%")
    o.add_argument("--project", default="", help="judge only sessions of this project, as written in the log")
    o.add_argument("--project-dir", default="", help="the project folder, to note its setup version")
    o.add_argument("--before", default="", help="how to get the old version back: a commit, or where the copy is")
    o.add_argument("--note", default="")
    o.set_defaults(run=cmd_open)
    sub.add_parser("verdict", help="the verdict on the open trial").set_defaults(run=cmd_verdict)
    d = sub.add_parser("decide", help="record the person's decision on the open trial")
    d.add_argument("--decision", required=True, choices=list(STATUS))
    d.add_argument("--reason", default="")
    d.set_defaults(run=cmd_decide)
    m = sub.add_parser("mark", help="mark one session by hand")
    m.add_argument("session", help="the session id, or its first characters")
    m.add_argument("--incident", type=int, choices=[0, 1])
    m.add_argument("--from-change", choices=["yes", "no"])
    m.add_argument("--fix-rounds", type=int)
    m.add_argument("--questions", type=int)
    m.add_argument("--note", default="")
    m.set_defaults(run=cmd_mark)
    sub.add_parser("selfcheck", help="numbers that show whether the log reads your files correctly"
                   ).set_defaults(run=cmd_selfcheck)
    a = p.parse_args(argv)
    if a.command == "check" and a.runs < 1:
        p.error("--runs must be at least 1")
    folder = tasklog.data_dir()
    now = time.time() if now is None else now
    try:
        t0 = time.time()
        result = None if a.no_sync else tasklog.sync(folder, wait=60)
        if result is None and not a.no_sync:
            stop("another process has been updating the log for a minute; try again")
        a.sync_seconds, a.sync_read = time.time() - t0, (result or {}).get("read", 0)
        a.sync_failed = (result or {}).get("failed", 0)
        with tasklog.locked(folder, wait=60) as mine:
            if not mine:
                stop("another process is using the log; try again")
            return a.run(a, folder, now)
    except tasklog.Damaged as e:
        stop(str(e))


if __name__ == "__main__":
    sys.exit(main())
