---
name: trial
description: A task log that keeps itself from Claude Code's session files, a check of the rollback rule on that log, and trials of changes to the agent's setup (instructions file, agents, skills, hooks, settings). Use when the user asks what is in their task log, asks how often a rollback rule cries wolf on their own sessions, wants to change the setup and tell later whether it helped, or asks about the open trial or its verdict. Do not use for a plain request to edit those files.
---

# Task log and trials

The script is `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/trial.py"`, written `trial.py` below. It needs Python 3.10 or
newer. It reads Claude Code's session files, keeps one row per session in `~/.claude/test-on-nothing/sessions.csv`,
and writes every file of the log itself. Do not edit `sessions.csv` or `trials.csv` by hand, and do not judge a trial
by eye: run the script and show what it printed.

| The person wants | Run |
|---|---|
| to see what the log holds | `trial.py log` |
| to know how often the rule cries wolf | `trial.py check` |
| to change the setup and judge it later | `trial.py open ...`, see below |
| the verdict on the open trial | `trial.py verdict`, then `trial.py decide ...` |
| to know whether the log reads their files correctly | `trial.py selfcheck` |

A row is one session up to its first pause longer than 12 hours. Sessions that no person typed in stay out of the
rule. A forked session is counted from the point where it left the original. Cost is in units: tokens weighted by kind
and by model, close to list-price dollars but not a bill.

## Open a trial

The change itself comes last.

1. Agree on one sentence that says what changes, the target (`cost`, `human_turns` or `subagents`; `fix_rounds` or
   `questions` only if the person keeps them in `marks.csv`), and the expected shift as a signed fraction (`-0.3` is
   "down 30%"). If the person gave no number, ask. If you cannot ask, pick one and say so in `--note`.
2. Run `trial.py check --metric <target>` and show the table. If the change is in one project's files, take the
   project's label from `trial.py log` and run `trial.py check --metric <target> --project <label>`. If it says the
   rule cannot tell a doubled cost from no change, say so plainly before going on. If it stops because there are fewer
   than 35 sessions, there is no trial yet: the log keeps growing by itself.
3. Make sure the old version can be restored. If the files are in git with no uncommitted changes, that is the
   current commit. Otherwise ask the person to keep a copy. Do not commit anything and do not copy settings files
   yourself: they can hold secrets.
4. Run `trial.py open --change "..." --metric <target> --expected <shift> --before "<commit or where the copy is>"`.
   Add `--project <label> --project-dir <folder>`, with the same label as in step 2, when the change is in one
   project's files.
5. Only now make the change. Tell the person that the verdict comes after 5 sessions that start from now on, each
   quiet for 12 hours.

## Give the verdict

1. Run `trial.py verdict` and show the output.
2. `WAIT`: say how many sessions are in, and stop.
3. `REVIEW`: the script lists sessions. Ask the person once, for all of them: did anything go wrong in it beyond
   normal fixes, and if so, did the change cause it? The answer is theirs. Record each with
   `trial.py mark <session> --incident 0` or `--incident 1 --from-change yes|no`, then run the verdict again.
   If you cannot ask, stop here and leave the trial open.
4. If the output says the window ran on several versions of the setup, tell the person: the window mixes changes.
5. The decision is the person's. Record it with `trial.py decide --decision keep|roll-back|drop --reason "..."`.
   A reason is required when they go against the script, and always for `drop`. Do not restore files until they say so.

## Say this once per trial

- Five sessions prove nothing. The verdict is a signal, and `trial.py check` shows how often this rule is wrong on
  the person's own sessions.
- The rule's limits were tuned on its author's task log.
- Without marks, only the target and the cost guard work. Incidents are the person's judgment.
