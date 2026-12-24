"""Synthetic Claude Code session files for the tests. Nothing here comes from a real session."""
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()
HOUR, DAY = 3600, 86400


def stamp(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def user(ts, text="please do it", origin="human", **extra):
    rec = {"type": "user", "timestamp": stamp(ts), "cwd": "/home/private-parent/proj", "version": "2.1.300",
           "entrypoint": "cli", "gitBranch": "secret-branch", "isSidechain": False,
           "message": {"role": "user", "content": text}}
    if origin is not None:
        rec["turnOrigin"] = origin
    rec.update(extra)
    return rec


def assistant(ts, mid, model="claude-sonnet-5-6", inp=0, out=0, cr=0, w5=0, w1=0, **extra):
    rec = {"type": "assistant", "timestamp": stamp(ts), "cwd": "/home/private-parent/proj", "version": "2.1.300",
           "entrypoint": "cli", "gitBranch": "secret-branch", "isSidechain": False,
           "message": {"id": mid, "role": "assistant", "model": model,
                       "content": [{"type": "text", "text": "SECRET-TEXT in an answer"}],
                       "usage": {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": cr,
                                 "cache_creation_input_tokens": w5 + w1,
                                 "cache_creation": {"ephemeral_5m_input_tokens": w5,
                                                    "ephemeral_1h_input_tokens": w1}}}}
    rec.update(extra)
    return rec


def clock(ts):
    """The clock stands at ts: for the hook's notes about the setup."""
    return mock.patch("time.time", return_value=ts)


class Home:
    """A made-up config folder and a made-up folder for the log, wired in through the environment."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config, self.data = self.root / "claude", self.root / "log"
        self.projects = self.config / "projects"
        self.projects.mkdir(parents=True)
        self._old = {k: os.environ.get(k) for k in ("CLAUDE_CONFIG_DIR", "TEST_ON_NOTHING_HOME", "CLAUDE_PROJECT_DIR")}
        os.environ["CLAUDE_CONFIG_DIR"], os.environ["TEST_ON_NOTHING_HOME"] = str(self.config), str(self.data)
        os.environ.pop("CLAUDE_PROJECT_DIR", None)

    def close(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def write(self, sid, records, project="-home-private-parent-proj", agent=None):
        """Write one session file; with `agent`, a subagent file of that session."""
        folder = self.projects / project / sid / "subagents" if agent else self.projects / project
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (f"agent-{agent}.jsonl" if agent else f"{sid}.jsonl")
        path.write_text("".join((r if isinstance(r, str) else json.dumps(r, separators=(",", ":"))) + "\n"
                                for r in records))
        return path

    def session(self, sid, ts, cost=4.0, turns=1, cwd="/home/private-parent/proj", **kw):
        """One short session of the given cost in units: sonnet-5-6 output tokens at weight 10."""
        recs = [user(ts + i, cwd=cwd) for i in range(turns)]
        recs.append(assistant(ts + 60, f"msg_{sid}", out=round(cost * 100_000), cwd=cwd))
        return self.write(sid, recs, **kw)
