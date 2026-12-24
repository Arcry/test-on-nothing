"""The task log: reading session files, the rows, the files of the log, the setup's fingerprint."""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import tasklog  # noqa: E402
from fake_logs import DAY, HOUR, T0, Home, assistant, clock, user  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def rows(self):
        result = tasklog.sync()
        self.assertIsNotNone(result)
        self.result = result
        return {r["session"]: r for r in tasklog.read_journal(self.home.data)}


class Reading(Base):
    def test_a_message_in_several_records_is_counted_once(self):
        self.home.write("s1", [user(T0), assistant(T0 + 1, "m1", out=10), assistant(T0 + 2, "m1", out=50),
                               assistant(T0 + 3, "m1", out=200_000), assistant(T0 + 4, "m2", out=100_000)])
        row = self.rows()["s1"]
        self.assertEqual(row["tokens_out"], "300000")
        self.assertEqual(row["cost"], 3.0)

    def test_subagent_files_belong_to_their_session(self):
        self.home.write("s1", [user(T0), assistant(T0 + 1, "m1", out=100_000)])
        self.home.write("s1", [user(T0 + 2, isSidechain=True), assistant(T0 + 3, "a1", out=200_000, isSidechain=True)],
                        agent="x")
        self.home.write("s1", [], agent="empty")
        row = self.rows()["s1"]
        self.assertEqual((row["cost"], row["subagents"], row["human_turns"]), (3.0, 1, 1))

    def test_who_counts_as_a_human(self):
        tool = [{"type": "tool_result", "content": "x"}]
        self.home.write("s1", [
            user(T0), user(T0 + 1, [{"type": "text", "text": "<file> with words"}]),
            user(T0 + 2, origin="sdk"), user(T0 + 3, origin="host_synthetic"), user(T0 + 4, origin="peer"),
            user(T0 + 5, origin="task_notification"), user(T0 + 6, isCompactSummary=True),
            user(T0 + 7, tool), assistant(T0 + 8, "m1", out=1)])
        self.home.write("s2", [user(T0, origin="sdk"), assistant(T0 + 1, "m1", out=1)])
        rows = self.rows()
        self.assertEqual((rows["s1"]["human_turns"], rows["s1"]["turns_by"]), (2, "field"))
        self.assertEqual(rows["s2"]["human_turns"], 0)

    def test_without_the_field_turns_are_guessed_from_text(self):
        self.home.write("s1", [
            user(T0, origin=None), user(T0 + 1, "<command-name>x</command-name>", origin=None),
            user(T0 + 2, "[Request interrupted]", origin=None), user(T0 + 3, origin=None, isMeta=True),
            user(T0 + 4, origin=None, toolUseResult={"a": 1}), user(T0 + 5, "  ", origin=None),
            assistant(T0 + 6, "m1", out=1)])
        row = self.rows()["s1"]
        self.assertEqual((row["human_turns"], row["turns_by"]), (1, "text"))

    def test_weights_by_model(self):
        self.home.write("s1", [user(T0), assistant(T0 + 1, "m1", "claude-opus-5-6", inp=1_000_000),
                               assistant(T0 + 2, "m2", "claude-haiku-4-5-20251001", cr=1_000_000),
                               assistant(T0 + 3, "m3", "claude-haiku-5-5", inp=100_000),
                               assistant(T0 + 4, "m4", "claude-haiku-5-5", inp=200_000),
                               assistant(T0 + 5, "m5", "claude-sonnet-5-6[1m]", w5=1_000_000, w1=1_000_000),
                               assistant(T0 + 6, "m6", "<synthetic>", inp=5)])
        row = self.rows()["s1"]
        self.assertAlmostEqual(row["cost"], 4 + 0.1 + 0.01 + 0.1 + 2.5 + 4, places=4)
        self.assertEqual(row["models"], "haiku-4-5;haiku-5-5;opus-5-6;sonnet-5-6")
        self.assertEqual(row["unknown_models"], "")

    def test_a_model_with_no_weight_is_named_not_hidden(self):
        self.home.write("s1", [user(T0), assistant(T0 + 1, "m1", "some-new-model", inp=1_000_000)])
        row = self.rows()["s1"]
        self.assertEqual((row["unknown_models"], row["cost"]), ("some-new-model", 2.0))
        (self.home.data / "weights.json").write_text(json.dumps({"models": {"some-new-model": [7, 0, 0, 0, 0]}}))
        self.assertEqual(self.rows()["s1"]["cost"], 7.0)
        self.assertEqual(self.rows()["s1"]["unknown_models"], "")

    def test_old_files_without_the_cache_split(self):
        rec = assistant(T0 + 1, "m1", w5=1_000_000)
        del rec["message"]["usage"]["cache_creation"]
        self.home.write("s1", [user(T0), rec])
        self.assertEqual(self.rows()["s1"]["cost"], 2.5)

    def test_records_that_cannot_be_read_are_counted(self):
        no_time = assistant(T0, "m0", out=100_000)
        del no_time["timestamp"]
        self.home.write("s1", [user(T0), '{"type":"assistant", broken', no_time, '["assistant"]',
                               {"type": "api-request", "note": "not a message"},
                               assistant(T0 + 1, "m1", out=100_000)])
        self.home.write("s2", ['{"type":"user" broken'])
        rows = self.rows()
        self.assertEqual((rows["s1"]["skipped_lines"], rows["s1"]["cost"]), (2, 1.0))
        self.assertNotIn("s2", rows)

    def test_a_row_ends_at_the_first_long_pause(self):
        self.home.write("s1", [user(T0), assistant(T0 + 60, "m1", out=100_000),
                               user(T0 + 11 * HOUR), assistant(T0 + 11 * HOUR + 60, "m2", out=100_000),
                               user(T0 + 24 * HOUR + 60), assistant(T0 + 24 * HOUR + 120, "m3", out=500_000)])
        self.home.write("s1", [assistant(T0 + 25 * HOUR, "a1", out=100_000, isSidechain=True)], agent="late")
        row = self.rows()["s1"]
        self.assertEqual((row["cost"], row["cost_all"], row["later_activity"]), (2.0, 8.0, "yes"))
        self.assertEqual((row["human_turns"], row["subagents"]), (2, 0))
        self.assertEqual(row["ended_ts"], T0 + 11 * HOUR + 60)
        self.assertFalse(tasklog.is_closed(row, T0 + 23 * HOUR))
        self.assertTrue(tasklog.is_closed(row, T0 + 24 * HOUR))

    def test_a_pause_of_exactly_twelve_hours_does_not_end_the_row(self):
        self.assertEqual(tasklog.first_stretch([0, 12, 24]), [0, 12, 24])
        self.assertEqual(tasklog.first_stretch([0, 13]), [0])

    def test_only_session_files_are_read(self):
        self.home.session("s1", T0)
        (self.home.projects / "stray.jsonl").write_text(json.dumps(assistant(T0, "m9", out=9)) + "\n")
        deep = self.home.projects / "-home-private-parent-proj" / "s1" / "tool-results"
        deep.mkdir(parents=True)
        (deep / "x.jsonl").write_text(json.dumps(assistant(T0, "m8", out=9)) + "\n")
        self.home.write("orphan", [assistant(T0, "a1", out=9)], agent="x")
        rows = self.rows()
        self.assertEqual(list(rows), ["s1"])
        self.assertEqual(self.result["on_disk"], 2)

    def test_project_is_a_name_and_a_hash_not_a_path(self):
        self.home.session("s1", T0)
        label = self.rows()["s1"]["project"]
        self.assertRegex(label, r"^proj~[0-9a-f]{6}$")
        self.assertNotEqual(label, tasklog.project_label("/elsewhere/proj"))


class Files(Base):
    def test_only_changed_files_are_read_again(self):
        path = self.home.session("s1", T0)
        self.home.session("s2", T0 + DAY)
        self.rows()
        self.assertEqual(self.result["read"], 2)
        self.rows()
        self.assertEqual(self.result["read"], 0)
        with open(path, "a") as f:
            f.write(json.dumps(assistant(T0 + 120, "more", out=100_000)) + "\n")
        self.assertEqual(self.rows()["s1"]["cost"], 5.0)
        self.assertEqual(self.result["read"], 1)

    def test_a_deleted_session_file_keeps_its_row(self):
        path = self.home.session("s1", T0)
        self.rows()
        path.unlink()
        self.assertEqual(self.rows()["s1"]["cost"], 4.0)

    def test_an_interrupted_import_keeps_what_it_read(self):
        for i in range(7):
            self.home.session(f"s{i}", T0 + i * DAY)
        real, calls = tasklog.parse_file, []

        def stops_at_the_sixth(path, *args):
            calls.append(path)
            if len(calls) == 6:
                raise KeyboardInterrupt
            return real(path, *args)

        with mock.patch.object(tasklog, "CHECKPOINT", 2), mock.patch.object(tasklog, "parse_file", stops_at_the_sixth):
            with self.assertRaises(KeyboardInterrupt):
                tasklog.sync()
        self.assertEqual(len(tasklog.load_state(self.home.data)["files"]), 4)
        self.assertEqual(len(self.rows()), 7)
        self.assertEqual(self.result["read"], 3)

    def test_a_second_process_does_not_write_while_the_first_holds_the_lock(self):
        self.home.session("s1", T0)
        self.home.data.mkdir()
        with open(self.home.data / "lock", "w") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            self.assertIsNone(tasklog.sync())
            self.assertFalse((self.home.data / "sessions.csv").exists())
        self.assertIn("s1", self.rows())

    def test_a_failed_write_leaves_the_old_file(self):
        path = self.home.root / "file.csv"
        path.write_text("old")
        with mock.patch.object(os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                tasklog.write_atomic(path, "new")
        self.assertEqual(path.read_text(), "old")
        self.assertEqual([p.name for p in self.home.root.iterdir() if p.name.startswith("file")], ["file.csv"])

    def test_without_st_birthtime_the_creation_time_comes_from_stat(self):
        st = SimpleNamespace(st_mtime=5.0)

        def born(out="", code=0, error=None):
            done = subprocess.CompletedProcess([], code, out, "")
            with mock.patch.object(tasklog.subprocess, "run", return_value=done, side_effect=error) as run:
                result = tasklog.born_of("/some/file", st)
            self.assertEqual(run.call_args.args[0], ["stat", "-c", "%W", "--", "/some/file"])
            return result

        self.assertEqual(born("1700000000\n"), 1700000000)
        for out in ("0\n", "-\n", "?\n", ""):
            with self.subTest(out=out):
                self.assertEqual(born(out), 5.0)
        self.assertEqual(born("1700000000\n", code=1), 5.0)
        for error in (OSError("no stat"), subprocess.TimeoutExpired("stat", 5)):
            with self.subTest(error=error):
                self.assertEqual(born(error=error), 5.0)

    def test_the_creation_time_is_not_the_change_time(self):
        path = self.home.root / "file"
        path.write_text("x")
        now = time.time()
        os.utime(path, (now + 1000, now + 1000))
        st = os.stat(path)
        if not hasattr(st, "st_birthtime"):
            done = subprocess.run(["stat", "-c", "%W", "--", str(path)], capture_output=True, text=True)
            if done.returncode or not done.stdout.strip().isdigit() or not int(done.stdout):
                self.skipTest("this system does not keep the creation time")
        self.assertAlmostEqual(tasklog.born_of(str(path), st), now, delta=5)

    def test_a_damaged_state_is_not_overwritten(self):
        self.home.session("s1", T0)
        self.home.data.mkdir()
        (self.home.data / "state.json").write_text("{half")
        with self.assertRaises(tasklog.Damaged):
            tasklog.sync()
        self.assertEqual((self.home.data / "state.json").read_text(), "{half")

    def test_no_text_no_paths_no_branch_no_settings_in_the_log(self):
        (self.home.config / "settings.json").write_text('{"env": {"TOKEN": "sk-secret-value"}}')
        self.home.write("s1", [user(T0, "SECRET-TEXT typed by the person"), assistant(T0 + 1, "m1", out=5)])
        tasklog.note_setup(self.home.data, {"transcript_path": "/x/s1.jsonl", "cwd": str(self.home.root)})
        self.rows()
        tasklog.log_error(self.home.data, ValueError("SECRET-TEXT /home/private-parent"))
        names = sorted(p.name for p in self.home.data.rglob("*") if p.is_file())
        self.assertEqual([n for n in names if not n.endswith(".json") or n == "state.json"],
                         ["errors.log", "lock", "sessions.csv", "setups.jsonl", "state.json"])
        everything = "".join(p.read_text() for p in self.home.data.rglob("*") if p.is_file())
        for secret in ("SECRET-TEXT", "private-parent", "secret-branch", "sk-secret-value", str(self.home.root)):
            self.assertNotIn(secret, everything)
        self.assertIn("settings.json", everything)  # the name of a setup file is kept, its content is not

    def test_one_odd_record_is_skipped_not_fatal(self):
        deep = '{"type":"assistant","x":' + "[" * 100_000 + "]" * 100_000 + "}"
        self.home.write("odd", [user(T0 + 1, [{"type": "text", "text": 5}]), assistant(T0 + 2, ["a"], out=100_000),
                                deep, assistant(T0 + 3, "m2", out=float("nan")),
                                assistant(T0 + 4, "m3", out=float("inf"), inp=-5),
                                assistant(T0 + 5, "m4", out=200_000)])
        self.home.session("good", T0)
        rows = self.rows()
        self.assertEqual(rows["good"]["cost"], 4.0)
        self.assertEqual((rows["odd"]["skipped_lines"], rows["odd"]["tokens_out"], rows["odd"]["tokens_in"]),
                         (3, "200000", "0"))

    def test_unpaired_surrogates_are_replaced(self):
        self.home.write("s1", [assistant(T0, "m1", "claude-\ud800", out=100_000, cwd="/x/pro\ud800j",
                                         version="2.\udfff", entrypoint="c\udfff")])
        row = self.rows()["s1"]
        self.assertEqual((row["models"], row["cc_version"], row["entry"]), ("?", "2.?", "c?"))
        self.assertRegex(row["project"], r"^pro\?j~")

    def test_a_file_that_fails_is_left_out_and_counted(self):
        self.home.session("s1", T0)
        bad = self.home.session("s2", T0 + DAY)
        self.rows()
        with open(bad, "a") as f:
            f.write(json.dumps(assistant(T0 + DAY + 120, "more", out=100_000)) + "\n")
        self.home.session("s3", T0 + 2 * DAY)
        real = tasklog.parse_file

        def fails_on_s2(path, *args):
            if Path(path).name == "s2.jsonl":
                raise RuntimeError("boom")
            return real(path, *args)

        with mock.patch.object(tasklog, "parse_file", fails_on_s2):
            rows = self.rows()
        self.assertEqual((self.result["failed"], self.result["read"]), (1, 1))
        self.assertEqual((sorted(rows), rows["s2"]["cost"]), (["s1", "s2", "s3"], 4.0))
        self.assertIn("RuntimeError", (self.home.data / "errors.log").read_text())

    def test_a_renamed_project_folder_is_not_a_second_session(self):
        for name in ("-old", "-new"):
            main = self.home.session("s1", T0, project=name)
            sub = self.home.write("s1", [assistant(T0 + 90, "a1", out=100_000)], project=name, agent="x")
            later = 1_000_000_000 if name == "-old" else 2_000_000_000
            os.utime(main, (later, later))
            os.utime(sub, (later, later))
        with open(self.home.projects / "-new" / "s1.jsonl", "a") as f:
            f.write(json.dumps(assistant(T0 + 120, "more", out=100_000)) + "\n")
        row = self.rows()["s1"]
        self.assertEqual((row["cost"], row["subagents"], self.result["on_disk"]), (6.0, 1, 2))
        (self.home.projects / "-new").rename(self.home.projects / "-newest")
        self.assertEqual((self.rows()["s1"]["cost"], self.result["read"]), (6.0, 0))

    def test_a_record_that_mentions_cost_state_is_a_record(self):
        self.home.write("s1", [user(T0, "cost-state"), assistant(T0 + 1, "m1", out=100_000, note="cost-state")])
        row = self.rows()["s1"]
        self.assertEqual((row["human_turns"], row["cost"]), (1, 1.0))

    def test_an_emptied_file_keeps_its_row(self):
        path = self.home.session("s1", T0)
        self.rows()
        path.write_text("")
        self.assertEqual(self.rows()["s1"]["cost"], 4.0)
        self.assertEqual(self.result["read"], 1)
        self.rows()
        self.assertEqual(self.result["read"], 0)

    def test_the_name_of_a_home_folder_is_not_stored(self):
        for path in ("/Users/someone", "/home/someone/", "/srv/people/someone"):
            with mock.patch.dict(os.environ, {"HOME": "/srv/people/someone"}):
                self.assertRegex(tasklog.project_label(path), r"^home~[0-9a-f]{6}$")
        self.assertRegex(tasklog.project_label("/Users/someone/work"), r"^work~")

    def test_own_weights_must_be_five_numbers(self):
        self.home.session("s1", T0)
        self.home.data.mkdir()
        for bad in ([1, 2, 3, 4], [1, 2, 3, 4, "5"], [1, 2, 3, 4, -1], [1, 2, 3, 4, float("nan")], [True] * 5, 7):
            for own in ({"models": {"some-model": bad}}, {"default": bad}):
                (self.home.data / "weights.json").write_text(json.dumps(own))
                with self.assertRaisesRegex(tasklog.Damaged, "needs five numbers"):
                    tasklog.sync()

    def test_a_byte_order_mark_is_read(self):
        path = self.home.root / "file.csv"
        path.write_text("\ufeffsession,note\ns1,x\n", encoding="utf-8")
        self.assertEqual(tasklog.read_csv(path, ["session"]), [{"session": "s1", "note": "x"}])


class Forks(Base):
    """A forked session starts with records copied from its original: same uuid, message id and time."""

    def setUp(self):
        super().setUp()
        self.born = {}
        patcher = mock.patch.object(tasklog, "born_of", lambda path, st: self.born[Path(path).stem], create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def file(self, name, born, records, sid=None, agent=None):
        self.born[f"agent-{agent}" if agent else name] = born
        return self.home.write(sid or name, records, agent=agent)

    def turn(self, k):
        """A human turn and the answer to it; the answer costs k units."""
        ts = T0 + k * HOUR
        return [user(ts, uuid=f"u{k}"), assistant(ts + 60, f"m{k}", out=k * 100_000, uuid=f"a{k}")]

    def numbers(self, row):
        return row["cost"], row["human_turns"], row["started_ts"]

    def test_copied_records_are_counted_in_the_original_only(self):
        first = self.turn(1) + self.turn(2) + self.turn(3)
        for original, fork in (("a", "b"), ("z", "c")):  # the copy must not depend on the order of the names
            with self.subTest(fork=fork):
                self.setUp()
                self.file(original, 1, first)
                self.file(fork, 2, first + self.turn(4))
                rows = self.rows()
                self.assertEqual(self.numbers(rows[original]), (6.0, 3, T0 + HOUR))
                self.assertEqual(self.numbers(rows[fork]), (4.0, 1, T0 + 4 * HOUR))

    def test_a_copy_from_the_middle_of_the_original(self):
        self.file("a", 1, self.turn(1) + self.turn(2) + self.turn(3))
        # after its first own record the fork copies nothing, even a record the original has
        self.file("b", 2, self.turn(2) + self.turn(3) + self.turn(4) + self.turn(1))
        rows = self.rows()
        self.assertEqual(self.numbers(rows["b"]), (5.0, 2, T0 + HOUR))
        self.assertEqual(rows["a"]["cost"], 6.0)

    def test_a_message_cut_by_the_end_of_the_copy(self):
        parts = [assistant(T0 + HOUR, "m9", out=100_000, uuid="p1"),
                 assistant(T0 + HOUR + 1, "m9", out=200_000, uuid="p2")]
        self.file("a", 1, self.turn(1) + parts)
        self.file("b", 2, self.turn(1) + parts[:1]
                  + [assistant(T0 + 2 * HOUR, "m9", out=200_000, uuid="own")] + self.turn(3))
        rows = self.rows()
        self.assertEqual((rows["a"]["cost"], rows["b"]["cost"], rows["b"]["started_ts"]), (3.0, 3.0, T0 + 2 * HOUR))

    def test_an_original_that_grows_is_read_as_its_own(self):
        path = self.file("a", 1, self.turn(1))
        fork = self.file("b", 2, self.turn(1) + self.turn(2))
        self.rows()
        for target, record in ((path, self.turn(3)[1]), (fork, self.turn(4)[1])):
            with open(target, "a") as f:
                f.write(json.dumps(record) + "\n")
        rows = self.rows()
        self.assertEqual((rows["a"]["cost"], rows["b"]["cost"], self.result["read"]), (4.0, 6.0, 2))

    def test_an_original_written_after_its_fork_is_still_the_original(self):
        path = self.file("a", 1, self.turn(1) + self.turn(3))  # it went on after the fork's last record
        os.utime(self.file("b", 2, self.turn(1) + self.turn(2)), (2000, 2000))
        os.utime(path, (3000, 3000))
        rows = self.rows()
        self.assertEqual(self.numbers(rows["a"]), (4.0, 2, T0 + HOUR))
        self.assertEqual(self.numbers(rows["b"]), (2.0, 1, T0 + 2 * HOUR))

    def test_an_original_read_after_its_fork_is_counted_whole(self):
        self.born["a"] = 1  # the original: not there at the first sync
        self.file("b", 2, self.turn(1) + self.turn(2))
        self.rows()
        self.file("a", 1, self.turn(1))
        self.assertEqual(self.rows()["a"]["cost"], 1.0)

    def test_where_only_the_change_time_is_kept_an_original_that_grows_is_not_its_own_copy(self):
        path = self.file("a", 1, self.turn(1))
        os.utime(path, (1000, 1000))
        os.utime(self.file("b", 2, self.turn(1) + self.turn(2)), (2000, 2000))
        with mock.patch.object(tasklog, "born_of", lambda path, st: st.st_mtime):  # as without st_birthtime
            self.rows()
            with open(path, "a") as f:
                f.write(json.dumps(self.turn(3)[1]) + "\n")
            os.utime(path, (3000, 3000))  # now changed later than the fork
            rows = self.rows()
        self.assertEqual((rows["a"]["cost"], rows["b"]["cost"]), (4.0, 2.0))

    def test_a_deleted_original_is_still_known(self):
        path = self.file("a", 1, self.turn(1))
        self.rows()
        path.unlink()
        self.file("b", 2, self.turn(1) + self.turn(2))
        rows = self.rows()
        self.assertEqual((rows["a"]["cost"], rows["b"]["cost"]), (1.0, 2.0))

    def test_a_fork_of_a_fork(self):
        self.file("c", 1, self.turn(1))
        self.file("b", 2, self.turn(1) + self.turn(2))
        self.file("a", 3, self.turn(1) + self.turn(2) + self.turn(3))
        rows = self.rows()
        self.assertEqual([rows[s]["cost"] for s in "cba"], [1.0, 2.0, 3.0])

    def test_a_file_of_copies_only_has_no_row(self):
        self.file("a", 1, self.turn(1) + self.turn(2))
        self.file("b", 2, self.turn(1) + self.turn(2))
        self.assertEqual(list(self.rows()), ["a"])

    def test_copied_subagent_files(self):
        work = [assistant(T0 + 90, "s1", out=500_000, uuid="s1", isSidechain=True)]
        more = [assistant(T0 + 2 * HOUR + 90, "s2", out=100_000, uuid="s2", isSidechain=True)]
        self.file("a", 1, self.turn(1))
        self.file("x", 1, work, sid="a", agent="x")
        self.file("b", 2, self.turn(1) + self.turn(2))
        self.file("y", 2, work, sid="b", agent="y")
        self.file("z", 2, work + more, sid="b", agent="z")
        rows = self.rows()
        self.assertEqual((rows["a"]["cost"], rows["a"]["subagents"]), (6.0, 1))
        self.assertEqual((rows["b"]["cost"], rows["b"]["subagents"]), (3.0, 1))


class Setup(Base):
    def setUp(self):
        super().setUp()
        self.project = self.home.root / "work"
        (self.project / ".claude" / "agents").mkdir(parents=True)
        (self.project / "CLAUDE.md").write_text("rules")
        (self.config_file("CLAUDE.md")).write_text("mine")
        (self.config_file("skills/a/SKILL.md")).write_text("skill")

    def config_file(self, name):
        path = self.home.config / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def test_the_fingerprint_follows_the_setup_files(self):
        first = tasklog.fingerprint(self.home.data, self.project)
        self.assertEqual(first, tasklog.fingerprint(self.home.data, self.project))
        (self.home.config / "projects" / "x.jsonl").write_text("a session file is not setup")
        self.assertEqual(first, tasklog.fingerprint(self.home.data, self.project))
        for name in ("hooks/guard.log", "hooks/cases/one.jsonl", "skills/a/__pycache__/x.cpython-311.pyc",
                     "skills/a/node_modules/dep/index.js", "skills/.DS_Store"):
            self.config_file(name).write_text("changes by itself")
        self.assertEqual(first, tasklog.fingerprint(self.home.data, self.project))
        self.config_file("skills/a/SKILL.md").write_text("skill, edited")
        second = tasklog.fingerprint(self.home.data, self.project)
        self.assertNotEqual(first[0], second[0])
        self.assertEqual(first[1], second[1])
        self.assertEqual(tasklog.setup_diff(self.home.data, first[0], second[0]), ["skills/a/SKILL.md"])
        (self.project / ".claude" / "agents" / "new.md").write_text("agent")
        third = tasklog.fingerprint(self.home.data, self.project)
        self.assertEqual(tasklog.setup_diff(self.home.data, second[1], third[1]), [".claude/agents/new.md"])

    def test_linked_folders_are_followed_once(self):
        shared = self.home.root / "dotfiles" / "deploy"
        shared.mkdir(parents=True)
        (shared / "SKILL.md").write_text("one")
        (shared / "loop").symlink_to(shared, target_is_directory=True)
        self.config_file("skills/a/SKILL.md")
        (self.home.config / "skills" / "deploy").symlink_to(shared, target_is_directory=True)
        first = tasklog.fingerprint(self.home.data, "")
        (shared / "SKILL.md").write_text("two")
        second = tasklog.fingerprint(self.home.data, "")
        self.assertEqual(tasklog.setup_diff(self.home.data, first[0], second[0]), ["skills/deploy/SKILL.md"])

    def test_plugins_count_by_version_not_by_date(self):
        def plugins(version, date):
            self.config_file("plugins/installed_plugins.json").write_text(json.dumps(
                {"version": 2, "plugins": {"p@m": [{"version": version, "lastUpdated": date, "installPath": "/x"}]}}))
        plugins("1.0", "monday")
        first = tasklog.fingerprint(self.home.data, "")
        plugins("1.0", "tuesday")
        self.assertEqual(first, tasklog.fingerprint(self.home.data, ""))
        plugins("1.1", "tuesday")
        self.assertNotEqual(first, tasklog.fingerprint(self.home.data, ""))
        self.assertEqual(first[1], "")

    def test_a_named_pipe_is_not_read(self):
        os.mkfifo(self.config_file("hooks/pipe"))

        def late(*args):
            self.fail("the fingerprint waits on the pipe")

        old = signal.signal(signal.SIGALRM, late)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        self.addCleanup(signal.alarm, 0)
        signal.alarm(3)
        user_id = tasklog.fingerprint(self.home.data, "")[0]
        self.assertNotIn("hooks/pipe", (self.home.data / "setups" / f"{user_id}.json").read_text())

    def test_a_setup_noted_long_after_the_start_is_not_taken(self):
        for sid, later in (("in-time", 600), ("resumed", 601)):
            self.home.session(sid, T0)
            with clock(T0 + later):
                tasklog.note_setup(self.home.data, {"session_id": sid, "cwd": ""})
        rows = self.rows()
        self.assertEqual((bool(rows["in-time"]["setup_user"]), rows["resumed"]["setup_user"]), (True, ""))

    def test_a_session_gets_the_setup_it_started_with(self):
        self.home.session("s1", T0)
        with clock(T0 + 30):
            tasklog.note_setup(self.home.data, {"session_id": "other", "transcript_path": "/p/s1.jsonl",
                                                "cwd": str(self.project)})
        first = tasklog.fingerprint(self.home.data, self.project)
        self.config_file("CLAUDE.md").write_text("mine, edited")
        tasklog.note_setup(self.home.data, {"session_id": "s1", "cwd": str(self.project)})
        tasklog.note_setup(self.home.data, {})
        with open(self.home.data / "setups.jsonl", "a") as f:
            f.write("not json\n")
        row = self.rows()["s1"]
        self.assertEqual((row["setup_user"], row["setup_project"]), first)
        self.assertEqual(len((self.home.data / "setups.jsonl").read_text().splitlines()), 3)


if __name__ == "__main__":
    unittest.main()
