"""The SessionStart hook: silent, harmless, and safe when several sessions start at once."""
import ast
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import hook  # noqa: E402
import tasklog  # noqa: E402
from fake_logs import DAY, T0, Home  # noqa: E402

HOOK = str(ROOT / "scripts" / "hook.py")


class Hook(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.home.session("s1", T0)
        self.event = json.dumps({"session_id": "s1", "transcript_path": "/p/s1.jsonl", "cwd": str(self.home.root),
                                 "hook_event_name": "SessionStart", "source": "startup"})

    def run_hook(self, stdin=None, **env):
        done = subprocess.run([sys.executable, HOOK], input=self.event if stdin is None else stdin,
                              capture_output=True, text=True, env=dict(os.environ, **env), timeout=60)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def log_files(self):
        return sorted(p.name for p in self.home.data.iterdir()) if self.home.data.exists() else []

    def test_it_writes_the_log_and_prints_nothing(self):
        self.home.session("s1", time.time())  # a session that starts now: the hook notes its setup
        self.run_hook()
        rows = tasklog.read_journal(self.home.data)
        self.assertEqual([r["session"] for r in rows], ["s1"])
        self.assertTrue(rows[0]["setup_user"])
        self.assertNotIn("errors.log", self.log_files())

    def test_input_that_is_not_an_event(self):
        for stdin in ("", "not json", "[1, 2]", '{"cwd": 5}'):
            self.run_hook(stdin)
        self.assertEqual(len(tasklog.read_journal(self.home.data)), 1)
        self.assertNotIn("setups.jsonl", self.log_files())

    def test_no_session_files_and_no_config_folder(self):
        self.run_hook(CLAUDE_CONFIG_DIR=str(self.home.root / "nowhere"))
        self.assertEqual(tasklog.read_journal(self.home.data), [])

    def test_a_folder_that_cannot_be_written(self):
        blocker = self.home.root / "a-file"
        blocker.write_text("x")
        self.run_hook(TEST_ON_NOTHING_HOME=str(blocker / "log"))
        self.assertEqual(blocker.read_text(), "x")

    def test_an_error_is_logged_not_shown(self):
        self.home.data.mkdir()
        (self.home.data / "state.json").write_text("{half")
        self.run_hook()
        self.assertEqual((self.home.data / "state.json").read_text(), "{half")
        line = (self.home.data / "errors.log").read_text().splitlines()[-1]
        self.assertRegex(line, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ Damaged tasklog\.py:\d+$")

    def test_switched_off_by_a_file(self):
        self.home.data.mkdir()
        (self.home.data / "off").write_text("")
        self.run_hook()
        self.assertEqual(self.log_files(), ["off"])

    def test_it_does_not_wait_for_a_taken_lock(self):
        self.home.data.mkdir()
        with open(self.home.data / "lock", "w") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            done = subprocess.run([sys.executable, HOOK], input=self.event, capture_output=True, text=True, timeout=20)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertIn("setups.jsonl", self.log_files())
        self.assertNotIn("sessions.csv", self.log_files())

    def test_old_python_does_nothing(self):
        self.assertEqual(hook.main(version=(3, 9, 6), stdin=io.StringIO(self.event)), 0)
        self.assertEqual(self.log_files(), [])
        ast.parse(Path(HOOK).read_text(), feature_version=(3, 6))  # the file itself must load on an old Python

    def test_several_sessions_starting_at_once(self):
        for i in range(30):
            self.home.session(f"p{i}", T0 + i * DAY)
        running = [subprocess.Popen([sys.executable, HOOK], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True) for _ in range(6)]
        for i, p in enumerate(running):
            out, err = p.communicate(self.event.replace("s1.jsonl", f"p{i}.jsonl"), timeout=60)
            self.assertEqual((p.returncode, out, err), (0, "", ""))
        setups = [json.loads(line) for line in (self.home.data / "setups.jsonl").read_text().splitlines()]
        self.assertEqual(sorted(s["session"] for s in setups), [f"p{i}" for i in range(6)])
        self.assertIsNotNone(tasklog.sync())
        self.assertEqual(len(tasklog.read_journal(self.home.data)), 31)
        self.assertEqual([n for n in self.log_files() if n.endswith(".tmp")], [])
        self.assertNotIn("errors.log", self.log_files())

    def test_the_hook_file_of_the_plugin(self):
        config = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        self.assertEqual(list(config), ["SessionStart"])
        (group,) = config["SessionStart"]
        (entry,) = group["hooks"]
        self.assertEqual(group["matcher"], "startup|resume|clear|fork")
        self.assertEqual((entry["type"], entry["async"]), ("command", True))
        self.assertEqual(set(entry), {"type", "command", "async"})
        command = entry["command"]
        self.assertTrue(command.endswith(">/dev/null 2>&1 || true"))
        (script,) = re.findall(r'"\$\{CLAUDE_PLUGIN_ROOT\}/([^"]+)"', command)
        self.assertTrue((ROOT / script).is_file(), script)
        for path in ("/usr/bin:/bin", str(self.home.root / "no-python-here")):  # with python3, and without it
            done = subprocess.run(["/bin/sh", "-c", command], input=self.event, capture_output=True, text=True,
                                  env={"PATH": path, "CLAUDE_PLUGIN_ROOT": str(ROOT), "HOME": str(self.home.root),
                                       "CLAUDE_CONFIG_DIR": str(self.home.config),
                                       "TEST_ON_NOTHING_HOME": str(self.home.data)}, timeout=60)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
