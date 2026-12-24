"""The commands: log, check, open, verdict, decide, mark, selfcheck. All on made-up session files."""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import tasklog  # noqa: E402
import trial  # noqa: E402
from fake_logs import DAY, HOUR, T0, Home, assistant, clock, user  # noqa: E402

START = T0 + 40 * DAY  # the moment the trial is opened
LATER = T0 + 60 * DAY  # the moment the verdict is asked for


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def run_cli(self, *argv, now=LATER):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = trial.main([str(a) for a in argv], now=now)
        self.assertEqual(code, 0)
        return out.getvalue()

    def fails(self, *argv, now=LATER):
        with self.assertRaises(SystemExit) as stopped, contextlib.redirect_stdout(io.StringIO()):
            trial.main([str(a) for a in argv], now=now)
        return str(stopped.exception.code)

    def before(self, count=35, cost=4.0):
        """Sessions that were over before START, one a day."""
        for i in range(count):
            self.home.session(f"b{i:02d}", T0 + i * DAY, cost=cost + (i % 5) * 0.1)

    def after(self, count=5, cost=4.0, first=0):
        """Sessions that started after START, one a day."""
        for i in range(first, first + count):
            self.home.session(f"w{i}", START + (i + 1) * DAY, cost=cost)

    def open(self, *extra):
        return self.run_cli("open", "--change", "a new rule in CLAUDE.md", "--metric", "cost", "--expected", "-0.3",
                            *extra, now=START)

    def mark_all(self, incident=0):
        for i in range(5):
            self.run_cli("mark", f"w{i}", "--incident", incident)

    def trials(self):
        return tasklog.read_csv(self.home.data / "trials.csv", trial.TRIAL_COLUMNS)


class Check(Base):
    def test_too_few_sessions(self):
        self.before(34)
        self.assertIn("34 sessions can go into the check, need at least 35", self.fails("check"))
        self.assertIn("34 sessions can go into the check", self.fails("open", "--change", "x", "--metric", "cost",
                                                                      "--expected", "-0.3"))
        self.assertFalse((self.home.data / "trials.csv").exists())

    def test_the_table_and_what_it_says(self):
        self.before(40)
        self.home.write("auto", [user(T0, origin="sdk"), assistant(T0 + 1, "m", out=5)])
        self.home.session("open", LATER - HOUR)
        self.home.session("other", T0, cwd="/somewhere/else")
        out = self.run_cli("check", "--runs", 200)
        self.assertIn("43 sessions in the log; 41 go into the check", out)
        self.assertIn("left out: 1 with no human turn, 0 with no cost, 1 still open, 0 of another project", out)
        rows = [line for line in out.splitlines() if " to " in line and "%" in line]
        self.assertEqual([r.split("  ")[0] for r in rows],
                         ["nothing changed", "cost x1.5", "cost doubled", "cost tripled"])
        self.assertIn("nothing changed            0%   0% to 0%   <- false alarms", out)
        self.assertIn("cost tripled             100%   100% to 100%", out)
        self.assertRegex(out, r'it misses a doubled cost in \d+% of windows')
        self.assertIn("fix_rounds: not recorded, this guard is off", out)
        self.assertEqual(out, self.run_cli("check", "--runs", 200))
        project = tasklog.read_journal(self.home.data)[0]["project"]
        self.assertIn("40 go into the check", self.run_cli("check", "--runs", 50, "--project", project))

    def test_a_rule_that_cannot_tell_is_called_out(self):
        for i in range(40):  # costs spread over a factor of 100: a doubled cost drowns in it
            self.home.session(f"b{i:02d}", T0 + i * DAY, cost=0.1 * 100 ** ((i * 7 % 40) / 39))
        out = self.run_cli("check", "--runs", 300)
        self.assertIn("cannot tell a doubled cost from no change", out)

    def test_targets(self):
        self.before(40)
        self.assertIn("The log has no column 'review_findings'. It fills these by itself: cost, human_turns, "
                      "subagents", self.fails("check", "--runs", 20, "--metric", "review_findings"))
        self.assertIn("Target fix_rounds: nothing is recorded yet",
                      self.fails("check", "--runs", 20, "--metric", "fix_rounds"))
        self.assertIn("Target subagents: its median is 0", self.fails("check", "--runs", 20, "--metric", "subagents"))
        self.run_cli("check", "--runs", 20, "--metric", "human_turns")


class Trial(Base):
    def test_open_writes_the_record_before_the_change(self):
        self.before()
        self.after(5)
        out = self.open("--before", "commit abc123")
        (row,) = self.trials()
        self.assertEqual((row["status"], row["started"], row["metric"], row["expected"], row["n"], row["baseline"]),
                         ("open", tasklog.iso(START), "cost", "-0.3", "5", "30"))
        self.assertIn("median cost is more than 2 times the baseline", row["thresholds"])
        self.assertRegex(row["check"], r"^nothing changed \d+%; cost x1\.5 \d+%; cost doubled \d+%; cost tripled \d+%$")
        self.assertTrue(row["setup_user"])
        self.assertIn("Make the change now", out)
        self.assertIn("is open. One trial at a time", self.fails("open", "--change", "x", "--metric", "cost",
                                                                 "--expected", "0.2", now=START))
        self.assertEqual(len(self.trials()), 1)

    def test_open_refuses_what_cannot_be_judged(self):
        self.before(40)
        for metric, expected, text in (("cost", "0", "--expected must not be 0"),
                                       ("tests", "-0.3", "no column 'tests'"),
                                       ("questions", "-0.3", "nothing is recorded yet")):
            self.assertIn(text, self.fails("open", "--change", "x", "--metric", metric, "--expected", expected))
        self.assertEqual(self.trials(), [])

    def test_wait_until_the_window_is_full_and_over(self):
        self.before()
        self.open()
        self.assertIn("verdict: WAIT (0 of 5 sessions)", self.run_cli("verdict", now=START + HOUR))
        self.after(5, cost=20.0)
        self.assertIn("verdict: WAIT (3 of 5 sessions)", self.run_cli("verdict", now=START + 4 * DAY))
        out = self.run_cli("verdict", now=START + 5 * DAY + 2 * HOUR)  # the fifth is less than 12 h old
        self.assertIn("verdict: WAIT (4 of 5 sessions)", out)
        self.assertIn("still open after it: 1", out)
        self.assertIn("verdict: REVIEW INCIDENTS (5 of 5 sessions not marked)", self.run_cli("verdict"))

    def test_an_open_session_holds_the_later_ones_back(self):
        self.before()
        self.open()
        self.after(6)
        never_quiet = [START + DAY - HOUR + i * 10 * HOUR for i in range(20)]
        self.home.write("robot", [user(t, origin="scheduled") for t in never_quiet]
                        + [assistant(never_quiet[0] + 60, "m", out=400_000)])
        out = self.run_cli("verdict", now=START + 8 * DAY)  # a session no person typed in does not hold the window
        self.assertIn("verdict: REVIEW INCIDENTS (5 of 5 sessions not marked)", out)
        self.home.write("w0", [user(t + HOUR) for t in never_quiet]
                        + [assistant(never_quiet[0] + 2 * HOUR, "m", out=400_000)])
        out = self.run_cli("verdict", now=START + 8 * DAY)  # w0 is the first of the window and is not over
        self.assertIn("verdict: WAIT (0 of 5 sessions)", out)
        self.assertIn("still open after it: 1", out)

    def test_sessions_around_the_start(self):
        self.before()
        self.home.write("across", [user(START - HOUR), assistant(START + HOUR, "m", out=9_000_000)])
        self.home.write("resumed", [user(START - 5 * DAY), assistant(START - 5 * DAY + 60, "m1", out=400_000),
                                    user(START + 2 * HOUR), assistant(START + 3 * HOUR, "m2", out=9_000_000)])
        self.home.write("auto", [user(START + HOUR, origin="sdk"), assistant(START + HOUR + 1, "m", out=9_000_000)])
        self.open()
        self.after(5, cost=2.0)
        self.mark_all()
        out = self.run_cli("verdict")
        self.assertIn("left out: 1 that were running at the start", out)
        self.assertIn("window: 5 of 5 sessions", out)
        self.assertIn("target cost: median 4.20 -> 2.00 (-52%), expected -30%", out)
        self.assertIn("verdict: ACCEPT", out)

    def test_verdicts_by_the_recorded_limits(self):
        for cost, verdict in ((9.0, "ROLL BACK (guard: cost)"), (4.0, "TARGET MISSED (-5%)"), (3.0, "ACCEPT")):
            with self.subTest(cost=cost):
                self.setUp()
                self.before()
                self.open()
                self.after(6, cost=cost)
                self.mark_all()
                out = self.run_cli("verdict")
                self.assertIn(f"verdict: {verdict}", out)
                self.assertIn("guard on fix_rounds: skipped, not recorded on both sides", out)
                self.assertIn("5 window sessions have no setup version", out)

    def test_incidents(self):
        self.before()
        self.open()
        self.after(2, cost=3.0)
        self.run_cli("mark", "w1", "--incident", 1, "--from-change", "yes")
        self.assertIn("verdict: ROLL BACK (incident)", self.run_cli("verdict", now=START + 4 * DAY))
        self.run_cli("mark", "w1", "--incident", 1)
        self.assertIn("verdict: WAIT (2 of 5 sessions)", self.run_cli("verdict", now=START + 4 * DAY))
        self.after(3, cost=3.0, first=2)
        out = self.run_cli("verdict")
        self.assertIn("verdict: REVIEW INCIDENTS (4 of 5 sessions not marked)", out)
        self.assertEqual(sum(line.startswith("  mark: w") for line in out.splitlines()), 5)
        for i in (0, 2, 3, 4):
            self.run_cli("mark", f"w{i}", "--incident", 0)
        out = self.run_cli("verdict")
        self.assertIn("verdict: REVIEW INCIDENT", out)
        self.assertEqual(sum(line.startswith("  mark: w") for line in out.splitlines()), 1)
        self.run_cli("mark", "w1", "--incident", 1, "--from-change", "no")
        self.assertIn("verdict: ACCEPT", self.run_cli("verdict"))

    def test_marks(self):
        self.before(3)
        self.assertIn("3 sessions in the log start with 'b0'", self.fails("mark", "b0", "--incident", 0))
        self.assertIn("0 sessions in the log start with 'zz'", self.fails("mark", "zz", "--incident", 0))
        self.assertIn("--from-change goes with --incident 1",
                      self.fails("mark", "b00", "--incident", 0, "--from-change", "no"))
        self.run_cli("mark", "b00", "--fix-rounds", 2, "--note", "sent back twice")
        self.run_cli("mark", "b00", "--questions", 1)
        marks = tasklog.read_marks(self.home.data)
        self.assertEqual((marks["b00"]["fix_rounds"], marks["b00"]["questions"], marks["b00"]["incident"],
                          marks["b00"]["note"]), ("2", "1", "", "sent back twice"))
        (self.home.data / "marks.csv").write_text("session,fix_rounds,questions,incident,incident_from_change,note\n"
                                                  "b00,many,,,,\n")
        self.assertIn("marks.csv, session b00", self.fails("log"))

    def test_fix_rounds_guard_works_once_marked(self):
        self.before()
        self.open()
        self.after(5, cost=3.0)
        self.run_cli("log")
        for i in range(35):
            self.run_cli("--no-sync", "mark", f"b{i:02d}", "--fix-rounds", 1)
        for i in range(5):
            self.run_cli("--no-sync", "mark", f"w{i}", "--incident", 0, "--fix-rounds", 3)
        self.assertIn("verdict: ROLL BACK (guard: fix_rounds)", self.run_cli("verdict"))

    def test_decide(self):
        self.before()
        self.open("--before", "commit abc123")
        self.after(5, cost=9.0)
        self.mark_all()
        self.assertIn("--reason is required to keep against it", self.fails("decide", "--decision", "keep"))
        out = self.run_cli("decide", "--decision", "keep", "--reason", "one huge session")
        self.assertIn("accepted; the script said: ROLL BACK (guard: cost)", out)
        (row,) = self.trials()
        self.assertEqual((row["status"], row["decision"], row["script_verdict"], row["decided"]),
                         ("accepted", "keep", "ROLL BACK (guard: cost)", tasklog.iso(LATER)))
        self.assertEqual(row["window"], " ".join(f"w{i}=9.0000" for i in range(5)))
        self.assertIn("0 open trials", self.fails("verdict"))
        self.open()
        self.assertIn("--reason is required to drop", self.fails("decide", "--decision", "drop"))
        self.run_cli("decide", "--decision", "drop", "--reason", "changed my mind")
        self.open()
        self.assertIn("decided trials: 1; the person went against the script in 1",
                      self.run_cli("verdict", now=START + 1))
        out = self.run_cli("decide", "--decision", "roll-back", now=START + 1)
        self.assertIn("rolled_back; the script said: WAIT (0 of 5 sessions)", out)
        self.assertIn("Restore the old version yourself: no way back was recorded", out)
        self.assertEqual([(t["trial_id"], t["status"]) for t in self.trials()],
                         [("t-20261211", "accepted"), ("t-20261211-2", "dropped"), ("t-20261211-3", "rolled_back")])

    def test_a_trial_for_one_project(self):
        self.before()
        for i in range(35):
            self.home.session(f"x{i:02d}", T0 + i * DAY + HOUR, cost=50.0, cwd="/other/place", project="-other-place")
        label = tasklog.project_label("/home/private-parent/proj")
        self.open("--project", label)
        self.after(5, cost=3.0)
        for i in range(5):
            self.home.session(f"y{i}", START + (i + 1) * DAY - HOUR, cost=500.0, cwd="/other/place",
                              project="-other-place")
        self.mark_all()
        out = self.run_cli("verdict")
        self.assertIn(f"project {label}", out)
        self.assertIn("verdict: ACCEPT", out)

    def test_another_change_in_the_window_is_seen(self):
        self.before()
        self.open()
        self.after(5, cost=3.0)
        (self.home.config / "CLAUDE.md").write_text("one")
        for i in range(5):
            if i == 3:
                (self.home.config / "CLAUDE.md").write_text("two")
            with clock(START + (i + 1) * DAY):
                tasklog.note_setup(self.home.data, {"session_id": f"w{i}", "cwd": ""})
        self.mark_all()
        out = self.run_cli("verdict")
        self.assertIn("the window ran on 2 versions of your user setup, so it mixes changes. "
                      "Files that differ: CLAUDE.md", out)
        self.assertNotIn("have no setup version", out)

    def test_another_project_setup_in_the_window_is_seen(self):
        self.before()
        self.open()
        self.after(5, cost=3.0)
        project = self.home.root / "work"
        project.mkdir()
        for i in range(5):
            (project / "CLAUDE.md").write_text("one" if i < 3 else "two")
            with clock(START + (i + 1) * DAY):
                tasklog.note_setup(self.home.data, {"session_id": f"w{i}", "cwd": str(project)})
        self.mark_all()
        out = self.run_cli("verdict")
        self.assertIn("the window ran on 2 versions of your project setup, so it mixes changes. "
                      "Files that differ: CLAUDE.md", out)
        self.assertNotIn("versions of your user setup", out)

    def test_a_reason_is_needed_to_roll_back_an_accept(self):
        self.before()
        self.open()
        self.after(5, cost=3.0)
        self.mark_all()
        self.assertIn("--reason is required to roll-back against it", self.fails("decide", "--decision", "roll-back"))

    def test_a_rule_that_is_not_the_recorded_one_is_named(self):
        self.before()
        self.open()
        said = "is not the one written down when the trial was opened; this verdict uses the current rule"
        self.assertNotIn(said, self.run_cli("verdict"))
        path = self.home.data / "trials.csv"
        path.write_text(path.read_text().replace("more than 2 times", "more than 1.25 times"))
        self.assertIn(said, self.run_cli("verdict"))

    def test_an_expected_shift_that_is_not_a_fraction(self):
        self.before()
        text = '--expected is a signed fraction: write -0.3 for "down 30%"'
        for expected in ("nan", "inf", "-30", "-1", "10.5"):
            self.assertIn(text, self.fails("open", "--change", "x", "--metric", "cost", "--expected", expected))
        self.assertEqual(self.trials(), [])
        self.open()
        path = self.home.data / "trials.csv"
        good = path.read_text()
        for expected in ("nan", "-30"):
            path.write_text(good.replace(",cost,-0.3,", f",cost,{expected},"))
            self.assertIn("the row was changed by hand", self.fails("verdict"))

    def test_the_baseline_and_the_window_by_session(self):
        self.before()
        self.home.write("resumed", [user(START - 5 * DAY), assistant(START - 5 * DAY + 60, "m1", out=400_000),
                                    user(START + 2 * HOUR), assistant(START + 3 * HOUR, "m2", out=9)])
        self.home.write("across", [user(START - HOUR), assistant(START + HOUR, "m", out=9)])
        for sid, ts in (("auto-old", START - 2 * DAY), ("auto-new", START + HOUR)):
            self.home.write(sid, [user(ts, origin="sdk"), assistant(ts + 1, f"m-{sid}", out=9)])
        self.after(6)
        self.run_cli("log")
        tasks, _ = trial.load_tasks(self.home.data, LATER)
        baseline, window, across, waiting = trial.split(tasks, START, 5, 30)
        self.assertEqual([t["session"] for t in baseline], [f"b{i:02d}" for i in range(6, 35)] + ["resumed"])
        self.assertEqual([t["session"] for t in window], [f"w{i}" for i in range(5)])
        self.assertEqual((across, waiting), (1, 0))

    def test_five_forks_of_an_old_session_have_their_own_numbers(self):
        self.before()
        old = [user(T0, uuid="u0"), assistant(T0 + 60, "m0", out=9_000_000, uuid="a0")]
        born = {"old": 0, **{f"w{i}": i + 1 for i in range(5)}}
        self.home.write("old", old)
        for i in range(5):
            ts = START + (i + 1) * DAY
            self.home.write(f"w{i}", old + [user(ts, uuid=f"u-w{i}"),
                                            assistant(ts + 60, f"m-w{i}", out=300_000, uuid=f"a-w{i}")])
        with mock.patch.object(tasklog, "born_of", lambda p, st: born.get(Path(p).stem, -1), create=True):
            self.open()
            self.mark_all()
            out = self.run_cli("verdict")
        rows = {r["session"]: r for r in tasklog.read_journal(self.home.data)}
        self.assertEqual([(rows[f"w{i}"]["cost"], rows[f"w{i}"]["human_turns"]) for i in range(5)], [(3.0, 1)] * 5)
        self.assertEqual(rows["old"]["cost"], 90.0)
        self.assertIn("window: 5 of 5 sessions", out)
        self.assertIn("target cost: median 4.20 -> 3.00", out)

    def test_a_row_changed_by_hand(self):
        self.before()
        self.open()
        text = (self.home.data / "trials.csv").read_text()
        (self.home.data / "trials.csv").write_text(text.replace(",cost,-0.3,5,30,", ",cost,-0.3,10,30,"))
        self.assertIn("the row was changed by hand and cannot be judged", self.fails("verdict"))
        (self.home.data / "trials.csv").write_text("trial_id,started\n")
        self.assertIn("trials.csv: missing columns: change, metric", self.fails("verdict"))


class Rest(Base):
    def test_log_says_what_is_in_it(self):
        self.assertIn("0 sessions.", self.run_cli("log"))
        self.before(3)
        self.home.write("auto", [user(T0, origin="sdk"), assistant(T0 + 1, "m", "new-model", out=5)])
        self.home.write("old", [user(T0, origin=None), assistant(T0 + 1, "m", out=5)])
        out = self.run_cli("log")
        self.assertIn("5 sessions, 2026-11-01 to 2026-11-03 (UTC)", out)
        self.assertIn("4 can go into the rule; left out: 1 with no human turn, 0 with no cost, 0 still open", out)
        self.assertIn("no weight for: new-model.", out)
        self.assertIn("1 sessions come from a Claude Code version that does not mark human turns", out)
        self.assertIn("no open trial", out)

    def test_projects_are_named(self):
        self.before(3)
        self.home.session("other", T0, cwd="/other/place")
        self.home.write("auto", [user(T0, origin="sdk", cwd="/quiet/robot"),
                                 assistant(T0 + 1, "m", out=5, cwd="/quiet/robot")])
        a, b, c = (tasklog.project_label(x) for x in ("/home/private-parent/proj", "/other/place", "/quiet/robot"))
        listed = f"{a} (3), {b} (1), {c} (0)"
        self.assertIn(f"projects: {listed}", self.run_cli("log"))
        for command in (["check"], ["open", "--change", "x", "--metric", "cost", "--expected", "-0.3"]):
            said = self.fails(*command, "--project", "proj")
            self.assertEqual(said, f"no project 'proj' in the log; it has: {listed}")

    def test_the_list_of_projects_stops_at_ten(self):
        for i in range(12):
            self.home.session(f"s{i}", T0, cwd=f"/work/p{i:02d}")
        (line,) = [x for x in self.run_cli("log").splitlines() if x.startswith("projects: ")]
        self.assertEqual(line.count("(1)"), 10)

    def test_the_weights_format_is_said(self):
        self.home.write("s1", [user(T0), assistant(T0 + 1, "m", "new-model", out=5)])
        self.assertIn('{"models": {"<name>": [5 numbers]}}', self.run_cli("log"))

    def test_mark_keeps_added_columns(self):
        self.before(2)
        self.run_cli("log")
        (self.home.data / "marks.csv").write_text(
            "\ufeffsession,fix_rounds,questions,incident,incident_from_change,note,mine\nb00,1,,,,,kept\n",
            encoding="utf-8")
        self.run_cli("mark", "b01", "--incident", 0)
        marks = tasklog.read_marks(self.home.data)
        self.assertEqual((marks["b00"]["mine"], marks["b00"]["fix_rounds"], marks["b01"]["mine"]), ("kept", "1", ""))

    def test_selfcheck_names_failed_files_and_no_path(self):
        self.before(2)
        real = tasklog.parse_file

        def fails_on_b01(path, *args):
            if Path(path).name == "b01.jsonl":
                raise RuntimeError("boom")
            return real(path, *args)

        with mock.patch.object(tasklog, "parse_file", fails_on_b01):
            out = self.run_cli("selfcheck")
        self.assertIn("files that could not be read: 1", out)
        self.assertIn("main files with no row (no dated record, or only a copy of another session): 0", out)
        self.assertNotIn(str(self.home.root), out)

    def test_selfcheck_prints_numbers(self):
        self.home.write("s1", [user(T0), assistant(T0 + 1, "m1", out=500), assistant(T0 + 2, "m1", out=500),
                               {"type": "cost-state", "modelUsage": {"m": {"inputTokens": 100, "outputTokens": 500}}},
                               '{"type":"assistant" broken'])
        self.home.write("s1", [assistant(T0 + 3, "a1", out=100, isSidechain=True)], agent="x")
        out = self.run_cli("selfcheck")
        for line in ("session files read: 1 main, 1 of subagents; rows: 1", "records that could not be read: 1",
                     "messages counted once: 2; tokens: 600",
                     "tokens if every record were added up: 1100 (1.83 times more)",
                     "in 1 sessions that have one: median 1.00",
                     "sessions with a human turn: 1; turns guessed from text in 0",
                     "hook errors logged: 0"):
            self.assertIn(line, out)

    def test_nothing_outside_the_log_folder_is_written(self):
        self.before()
        (self.home.config / "CLAUDE.md").write_text("mine")

        def snapshot():
            return {str(p): p.read_bytes() for p in self.home.config.rglob("*") if p.is_file()}

        seen = snapshot()
        self.open()
        self.after(5)
        after = snapshot()
        self.mark_all()
        for command in (["log"], ["check", "--runs", 20], ["verdict"], ["selfcheck"], ["decide", "--decision", "keep"]):
            self.run_cli(*command)
        self.assertEqual({k: v for k, v in snapshot().items() if k in seen}, seen)
        self.assertEqual(snapshot(), after)

    def test_a_damaged_log_is_reported_not_rebuilt(self):
        self.before(2)
        self.run_cli("log")
        (self.home.data / "state.json").write_text("{half")
        self.assertIn("state.json cannot be read. Move it aside", self.fails("log"))
        self.assertEqual((self.home.data / "state.json").read_text(), "{half")


if __name__ == "__main__":
    unittest.main()
