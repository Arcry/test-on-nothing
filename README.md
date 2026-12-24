# test-on-nothing

You change something in your process, look at the next few tasks, and a rule tells you to keep the change or roll it
back. Before you trust that rule, run it on tasks where nothing changed. Then make some tasks worse on purpose and see
if the rule notices.

Two words you will see below. A *window* is the five tasks the rule judges. The *baseline* is the 30 tasks it compares
them with. Here both are picked at random from the same list, so there is no real change to find.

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
- `tests/`: tests for the rules and the check.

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

## Check your own rule

You do not need this code to check a different rule. Give your coding agent your task table and ask:

> Here is the rule I use to keep or roll back a change: (your rule, with how many tasks you look at after a change and
> what you compare them with). The file tasks.csv has one row per task, from a stretch with no change. Read only that
> file. Draw random windows from it with nothing changed, and tell me how often my rule says "roll back". Then make the
> windows worse on purpose, in the columns my rule reads, and tell me how often it notices. Use my window and my
> columns. If there are not enough rows for one window plus one baseline, do not estimate. Tell me what to record.

I planned to add a Claude Code skill for this. First I tried plain requests without it, on two made-up rules, three
runs each. Claude Sonnet 5.6 did both halves of the check every time, so there is no skill. Six runs are a rough test,
and each request asked for a check on the data.

Two sentences in the prompt come from what I saw in those runs and in three more on a table that was too short. The
agent opened files next to the table that it did not need, and with too few rows it gave a rough estimate.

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
