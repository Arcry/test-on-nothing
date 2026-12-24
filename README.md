# test-on-nothing

You change something in your process, look at the next few tasks, and a rule tells you to keep the change or roll it
back. Before you trust that rule, run it on tasks where nothing changed. Then make some tasks worse on purpose and see
if the rule notices.

Two words you will see below. A *window* is the five tasks the rule judges. The *baseline* is the 30 tasks it compares
them with. Here both are picked at random from the same list, so there is no real change to find.

If you use Claude Code, there is also a [plugin](#the-plugin-a-task-log-that-keeps-itself). It builds the list from your
own sessions, so you have something to run the check on.

Companion to an article on HackerNoon (the link will be added here when it is published).

## Run it

You need Python 3.10 or newer. There are no dependencies.

```bash
python check.py example_tasks.csv
```

<!-- output:start -->
```text
$ python check.py example_tasks.csv
200 tasks, 1500 random windows of 5 against 30 other tasks

rule says roll back     old rule  new rule
nothing changed              73%       16%   <- false alarms
cost doubled                 90%       50%
cost tripled                 97%       72%
two more fix rounds         100%       99%

New rule: incidents are not counted here. No change was made, so none can be its cause.
```
<!-- output:end -->

The example data is synthetic. It shows how the check works. It does not reproduce the article's numbers.

## Reading the table

The first row shows false alarms. Nothing changed, but the rule still says "roll back".

The other rows show windows that were made worse. A rule is useful when these rows are far from the first one.

Both rules use guards. A guard is a limit on one number: cost, fix rounds (how many times the work went back for
fixes) or questions. If the window goes over the limit, the rule says "roll back".

The new rule's cost guard fires when the median cost is more than twice the baseline. With the limit at 2x, a doubled
cost puts the median ratio close to the limit, so the cost guard alone fires in roughly half of the windows. The other
guards and chance move the figure.

The two columns are not a like-for-like comparison. The old rule counts every incident. The new one counts only
incidents caused by the change, and here there is no change, so it counts none. That is a large part of the gap: on this
example the old rule without incidents gives about 41% false alarms, not 73%. The new rule's 16% also assumes that you
mark the cause of each incident correctly.

## What is in here

- `old_rule.py`: the snippet from the article, unchanged.
- `new_rule.py`: the new rule, short version. The cost limit is 2 instead of 1.25. In the guards on fix rounds and
  questions, one task adds at most +3 over the baseline. An incident counts only if `incident_from_change` is `yes`.
  With no mark, the verdict is `REVIEW INCIDENT`. You won't see it in the table, because the check marks every
  incident as `no`.
- `check.py`: breaks windows on purpose, counts rollbacks and prints the table.
- `make_example.py`: writes the synthetic example.
- `example_tasks.csv`: 200 synthetic tasks.
- `scripts/`: the plugin's code. `tasklog.py` reads session files and keeps the log, `trial.py` has the commands,
  `hook.py` runs at session start, `weights.json` holds the cost weights.
- `skills/trial/`, `hooks/`, `.claude-plugin/`: what makes this repository a Claude Code plugin.
- `tests/`: tests for the rules, the check and the plugin. The session files in them are made up.

## Your own data

Make a CSV file with one task per row and these columns:

- `cost`: what the task cost, in any unit.
- `fix_rounds`, `questions`, `incident`: how many of each the task had.
- `incident_from_change`: `yes`, `no` or empty if nobody has checked. The table does not use it. You need it when you
  call `new_rule.verdict` on a real change.

An empty cell means "no value". You need at least 35 rows, and every row needs a positive `cost`. If `fix_rounds` is
empty everywhere, the last row of the table tells you nothing.

You can also call it from Python with your own breakage:

```python
import random
import new_rule
from check import read_tasks, rollback_rate

tasks = read_tasks("my_tasks.csv")
random.seed(7)
print(rollback_rate(new_rule.verdict, tasks, cost_mult=1.5, count_incidents=False))
```

`count_incidents=False` works only with the new rule. The old one ignores the mark it sets.

## The plugin: a task log that keeps itself

The check needs a table of tasks, and few people keep one up by hand for long. If you use Claude Code, this plugin
builds the table from the session files that Claude Code already writes on your computer.

In a Claude Code session:

```text
/plugin install test-on-nothing --marketplace Arcry/test-on-nothing
```

Or in a terminal: `claude plugin install test-on-nothing --marketplace Arcry/test-on-nothing`. Then start a new
session.

You need macOS or Linux, and Python 3.10 or newer as `python3`. Check with `python3 --version`: the Python that Apple
ships can be older, and then the hook quietly does nothing. If your Claude Code does not know `--marketplace`, update
it, or run `/plugin marketplace add Arcry/test-on-nothing` and then
`/plugin install test-on-nothing@test-on-nothing`.

Ask in plain words:

- **"What is in my task log?"** The first run reads the session files you still have, which can take 20 seconds or so.
  After that a hook adds new sessions in the background each time a session starts.
- **"How often does the rollback rule cry wolf on my sessions?"** You get a table like the one in "Run it", for the new
  rule and your own sessions, with a 95% interval for each number. It needs 35 finished sessions that you typed in.
- **"I want to change my CLAUDE.md and tell later whether it helped."** The plugin writes down the target, the expected
  shift and the rule. Only then the change is made. After five sessions it gives the verdict by what was written down.
  The decision is yours, and it keeps count of how often you went against the rule.

Claude Code deletes terminal sessions after 30 days by default (`cleanupPeriodDays`), so the first log can be short.
Sessions from the desktop app are kept. Once a session is in the log, its row stays.

### What a row is

- A row is one session, not one task. It covers the session up to its first pause longer than 12 hours. What came later
  goes only into `cost_all`, so `cost` does not keep growing in old rows, and sessions before and after a change are
  measured the same way.
- A forked session is counted from the point where it left the original.
- Sessions that nobody typed in, such as scheduled runs, are logged but stay out of the rule.
- `cost` is in units: tokens weighted by kind and by model, at list prices from the date in `scripts/weights.json`. A
  unit is close to a dollar at list price. It is not your bill. A model that is not in the table gets a default weight
  and is named in the output.
- A session that starts while the plugin is on gets a setup version: a hash of the instruction files, agents, skills,
  commands, hooks and settings, both your own and the project's, and of your plugin versions. If the five sessions of a
  trial ran on more than one version, the verdict says so.

### What it stores

The plugin makes no network calls. Its log is in `~/.claude/test-on-nothing/`:

- `sessions.csv`: dates, token counts, cost, counts of human turns and subagents, model names, the Claude Code version,
  and the project as a folder name plus a short hash of its path.
- `state.json`: the same counts per file and hour, and short hashes of record ids, which is how it spots forks.
- `setups.jsonl` and `setups/`: for each setup version, the names of your setup files and a hash of each.
- `trials.csv` and `marks.csv`: your trials and the marks you gave to sessions, in your own words.
- `errors.log`: the time, type and code line of an error in the hook.

It does not store message text, tool output, the contents of your settings or instruction files, git branch names or
full paths. When you ask the agent about the log, what the script prints becomes part of that conversation, like the
output of any other command. That includes project folder names.

### What it does not do

- It does not count fix rounds, questions or incidents, because session files do not record them. Without your marks
  the rule has only its target and its cost guard. Before a verdict it asks you about incidents in the five sessions.
- It does not restore your files. It asks how you will get the old version back and writes your answer down.
- It counts a little less than Claude Code itself does. On my sessions Claude Code's own token total is about 10%
  higher at the median.
- It runs one trial at a time.
- It tells forks from originals by when the files were created. If you move `~/.claude` to another computer before the
  first run, some forks may be counted wrong.
- The verdict is worked out from the log, so it can change if you add a mark or return to a session from the window.
- The format of session files is not a public interface, and a Claude Code update can break the reading. Ask "run the
  task log's selfcheck" to see if it still works. Records that could not be read should be zero or close to it.

The built-in rule is `new_rule.py`. I tuned its limits on my own tasks, and as of December 2026 it has not judged a
single live trial. Five sessions prove nothing. Look at the table on your own sessions before you trust the verdict.

### Turn it off or remove it

- Stop the hook but keep the plugin: `touch ~/.claude/test-on-nothing/off`.
- Remove the plugin: `claude plugin uninstall test-on-nothing@test-on-nothing`. The log stays.
- Delete the log, with your trials and marks: `rm -r ~/.claude/test-on-nothing`.

## Check your own rule

You do not need this code to check a different rule. Give your coding agent your task table and ask:

> Here is the rule I use to keep or roll back a change: (your rule, with how many tasks you look at after a change and
> what you compare them with). The file tasks.csv has one row per task, from a stretch with no change. Read only that
> file. Draw random windows from it with nothing changed, and tell me how often my rule says "roll back". Then make the
> windows worse on purpose, in the columns my rule reads, and tell me how often it notices. Use my window and my
> columns. If there are not enough rows for one window plus one baseline, do not estimate. Tell me what to record.

I planned to add a Claude Code skill for this. First I tried plain requests without it, on two made-up rules, three
runs each. Claude Sonnet 5.6 did both halves of the check every time, so the check itself needs no skill. Six runs are
a rough test, and each request asked for a check on the data. The plugin above does not teach the agent this check. It
keeps the table that the check needs.

Two sentences in the prompt come from what I saw in those runs and in three more on a table that was too short. The
agent opened files next to the table that it did not need, and with too few rows it gave a rough estimate.

## Run a change as a trial

The article treats a change to an agent's setup as a trial: write down what you expect, then judge by what you wrote.
You can do that with two requests, in two sessions.

Before the change:

> I want to change my agent's setup: (the change, and the file it goes in). I expect (which number) to move by (how
> much). The file tasks.csv has my past tasks, one row per task, with a date. Do not make the change yet. First write a
> note to a file: the number I expect to move and by how much, how many tasks after the change we will look at, which
> earlier tasks we compare them with, and a rule with numbers for when to roll back. Then test the rule. Draw random
> windows from my past tasks with nothing changed, then make the windows worse on purpose, and show me how often it says
> "roll back" in each case. If there are not enough rows, do not estimate, tell me. Stop there and wait for my OK. Then
> keep a copy of the setup file and make the change.

When the tasks are in:

> On (date) I changed my agent's setup. The note from that day is in (file), and the tasks are in tasks.csv. Judge the
> tasks since that date by the limits in the note, not by new ones. If there are fewer tasks than the note asks for, say
> so and give no verdict. If a task had an incident, ask me whether the change caused it before you count it. An empty
> cell means nobody checked. Tell me if the number moved as I expected and what the rule says. Do not roll anything back
> yourself.

I planned a skill for this too, and tried Claude Sonnet 5.6 without it first, on made-up data, three runs for each
request. It did most of the work without being told how. It wrote down what to expect and when to roll back. Given a log
with the limits already in it, it judged by them. So the method needs no skill either. What a request cannot do is keep
a log between sessions and apply the same written rule every time. That part is the plugin above.

The prompts ask for what it missed. In all three setup runs it wrote the note after the change, not before. It simulated
tasks with no change and tasks where the change helped, but never tasks that got worse. In one of the three verdicts it
read an empty cell as "not caused by the change" and said to keep the change.

Six runs are a rough test, and I have not run these exact prompts. My test requests were shorter, and both asked for a
verdict or a way to reach one, so I don't know if the agent would run a trial without being asked.

## What this is not

This is not the source of the article's numbers. The article's 77% and 18% false alarms and its table come from the
author's full script, run on a private task log. The article also gives 75% for the short old rule, and 45% for the same
rule without incidents. Those come from the code in `old_rule.py`, run on the same log. Neither the script nor the log
is here, so you cannot reproduce those numbers from this repository.

Both rules here are short versions. This is how the full rule differs:

| | Here | Full rule |
|---|---|---|
| Count guards | questions, fix rounds | also accepted review findings |
| Baseline | one for all tasks | per task type |
| Cost guard | window median / baseline median | median of per-task ratios to the baseline of the task's type |
| Incident link | yes / no column | list of the changes that caused it |
| Waiting | guards from 3 tasks | also a 21-day limit and a "not enough data" verdict |

The example's figures look like the article's, but it is not a copy of the real log. The generator uses the article's
incident rate (15%) and window size (five tasks). By chance, 27 of the 200 tasks (13.5%) got an incident, so about half
of the windows contain one. The spread of cost is my assumption. All parameters are in `make_example.py`.

The numbers in the output block come from Python 3.11. Another version may draw other random windows, and the
percentages can move by a few points.

## License

MIT
