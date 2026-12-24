"""The breaking, the rates, the command and the synthetic example."""
import contextlib
import copy
import csv
import io
import random
import re
import sys
import tempfile
import unittest
from pathlib import Path

import check
import new_rule
import old_rule

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "example_tasks.csv"
COLUMNS = ["task_id", "cost", "fix_rounds", "questions", "incident", "incident_from_change"]


def run_main(path):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        check.main([str(path)])
    return out.getvalue()


class Broken(unittest.TestCase):
    def test_copy_is_worse_and_input_is_untouched(self):
        window = [{"cost": 1.5, "fix_rounds": 1.0}, {"cost": 2.0, "fix_rounds": 0.0}]
        before = copy.deepcopy(window)
        out = check.broken(window, cost_mult=2.0, extra_fix_rounds=2)
        self.assertEqual(window, before)
        self.assertEqual(out, [{"cost": 3.0, "fix_rounds": 3.0}, {"cost": 4.0, "fix_rounds": 2.0}])


class RollbackRate(unittest.TestCase):
    def test_same_as_the_article_snippet(self):
        tasks = check.read_tasks(EXAMPLE)
        random.seed(7)
        ours = check.rollback_rate(old_rule.verdict, tasks)
        random.seed(7)
        self.assertEqual(ours, old_rule.false_alarm_rate(tasks))

    def test_incidents_can_be_left_out(self):
        tasks = [{"cost": 1.0, "fix_rounds": 0.0, "questions": 0.0, "incident": 1,
                  "incident_from_change": "yes"} for _ in range(40)]
        self.assertEqual(check.rollback_rate(new_rule.verdict, tasks, runs=20), 1.0)
        self.assertEqual(check.rollback_rate(new_rule.verdict, tasks, runs=20, count_incidents=False), 0.0)
        self.assertTrue(all(t["incident_from_change"] == "yes" for t in tasks))


class BadInput(unittest.TestCase):
    def fail_text(self, rows, columns=COLUMNS):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tasks.csv"
            with open(path, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=columns)
                w.writeheader()
                w.writerows(rows)
            with self.assertRaises(SystemExit) as e:
                check.main([str(path)])
        return str(e.exception)

    def test_too_few_tasks(self):
        self.assertIn("need at least 35", self.fail_text([{"cost": "1.0"}] * 10))

    def test_empty_cost(self):
        rows = [{"cost": "1.0"}] * 39 + [{"cost": ""}]
        self.assertIn("every task needs a positive cost", self.fail_text(rows))

    def test_zero_cost(self):
        rows = [{"cost": "1.0"}] * 39 + [{"cost": "0"}]
        self.assertIn("every task needs a positive cost", self.fail_text(rows))

    def test_missing_column(self):
        columns = [c for c in COLUMNS if c != "fix_rounds"]
        self.assertIn("missing columns: fix_rounds", self.fail_text([{"cost": "1.0"}] * 40, columns))

    def test_runs_and_baseline_below_one(self):
        for flag in ("--runs", "--baseline"):
            with self.subTest(flag=flag), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as e:
                    check.main([str(EXAMPLE), flag, "0"])
                self.assertEqual(e.exception.code, 2)


class Example(unittest.TestCase):
    def test_contents(self):
        with open(EXAMPLE, newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
        self.assertEqual(reader.fieldnames, COLUMNS)
        self.assertEqual(len(rows), 200)
        share = sum(int(r["incident"]) for r in rows) / len(rows)
        self.assertTrue(0.10 <= share <= 0.20, share)
        self.assertTrue(all(float(r["cost"]) > 0 for r in rows))


class Output(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = run_main(EXAMPLE)

    def test_shape_and_ranges(self):
        lines = self.text.splitlines()
        self.assertEqual(len(lines), 9)
        rates = {}
        for line in lines[3:7]:
            m = re.match(r"^(nothing changed|cost doubled|cost tripled|two more fix rounds)\s+(\d+)%\s+(\d+)%", line)
            self.assertIsNotNone(m, line)
            rates[m[1]] = (int(m[2]), int(m[3]))
        old_nothing, new_nothing = rates["nothing changed"]
        self.assertGreaterEqual(old_nothing, 55)
        self.assertLessEqual(new_nothing, 30)
        self.assertGreaterEqual(rates["cost tripled"][1] - new_nothing, 35)

    @unittest.skipUnless(sys.version_info[:2] == (3, 11), "README numbers are pinned to Python 3.11")
    def test_readme_block(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        block = readme.split("<!-- output:start -->")[1].split("<!-- output:end -->")[0]
        lines = block.strip().splitlines()
        self.assertEqual(lines[0], "```text")
        self.assertEqual(lines[1], "$ python check.py example_tasks.csv")
        self.assertEqual(lines[-1], "```")
        self.assertEqual(lines[2:-1], self.text.splitlines())


if __name__ == "__main__":
    unittest.main()
