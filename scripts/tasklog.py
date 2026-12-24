"""The task log: one row per Claude Code session, built from the session files. Numbers only, no message text."""
import csv
import hashlib
import io
import json
import math
import os
import re
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

HOUR = 3600
PAUSE_HOURS = 12      # a row covers a session up to its first pause longer than this
BIG_PROMPT = 100_000  # some models cost more per token above this prompt size
STATE_VERSION = 1
SETUP_GRACE = 600     # a setup noted later than this after a session's start is not that session's
CHECKPOINT = 200      # files read between two saves of the state during a long import
MAX_SETUP_FILES = 5000
# order of the token counts everywhere: input, output, cache read, cache write 5 min, cache write 1 h
COLUMNS = ["session", "started", "ended", "project", "human_turns", "turns_by", "cost", "cost_all", "later_activity",
           "tokens_in", "tokens_out", "cache_read", "cache_write", "subagents", "models", "unknown_models",
           "cc_version", "entry", "setup_user", "setup_project", "skipped_lines"]
CS_KEYS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")  # in a cost-state record
MARK_COLUMNS = ["session", "fix_rounds", "questions", "incident", "incident_from_change", "note"]
USER_PARTS = ("CLAUDE.md", "settings.json", "settings.local.json", "agents", "skills", "commands", "hooks", "rules",
              "output-styles")
PROJECT_PARTS = ("CLAUDE.md", "CLAUDE.local.md", ".mcp.json", ".claude/CLAUDE.md", ".claude/settings.json",
                 ".claude/settings.local.json", ".claude/agents", ".claude/skills", ".claude/commands",
                 ".claude/hooks", ".claude/rules")
NOT_SETUP = {"suffixes": (".log", ".jsonl", ".pyc", ".tmp", ".lock", ".bak", ".swp"),  # files that change by themselves
             "folders": {"__pycache__", "node_modules", ".git"}, "names": {".DS_Store"}}


class Damaged(Exception):
    """A file of the log cannot be read. Nothing is overwritten."""


def config_dir():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def data_dir():
    return Path(os.environ.get("TEST_ON_NOTHING_HOME") or config_dir() / "test-on-nothing")


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def project_label(path):
    """Folder name and a short hash of the full path. The full path is not stored."""
    if not path:
        return ""
    p = Path(path)
    home = p == Path.home() or (len(p.parts) == 3 and p.parts[1] in ("Users", "home"))  # its name is the user's name
    return f"{'home' if home else p.name or 'root'}~{hashlib.sha256(str(path).encode()).hexdigest()[:6]}"


# --- files of the log -------------------------------------------------------------------------------------------

@contextmanager
def locked(folder, wait=0.0):
    """Yields True when this process holds the log's lock, False when another one kept it for `wait` seconds."""
    import fcntl
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "lock", "w", encoding="utf-8") as f:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.1)
        yield True


def write_atomic(path, text):
    """Readers see the old file or the new one, never a half-written one."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def csv_text(columns, rows):
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


def read_csv(path, columns):
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in columns if c not in (reader.fieldnames or [])]
        if missing:
            raise Damaged(f"{path.name}: missing columns: {', '.join(missing)}")
        return [{k: (v or "").strip() for k, v in row.items() if k} for row in reader]


def load_state(folder):
    path = folder / "state.json"
    if not path.exists():
        return {"version": STATE_VERSION, "files": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["version"] != STATE_VERSION or not isinstance(state["files"], dict):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise Damaged("state.json cannot be read. Move it aside to rebuild the log from the session files "
                      "that are still on disk; rows of deleted sessions will be lost.")
    return state


def log_error(folder, error):
    """One line per failure: time, error type, where. No message text: it may hold paths."""
    try:
        tb = error.__traceback__
        while tb and tb.tb_next:
            tb = tb.tb_next
        where = f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}" if tb else "?"
        path = folder / "errors.log"
        old = path.read_text(encoding="utf-8").splitlines()[-199:] if path.exists() else []
        write_atomic(path, "\n".join(old + [f"{iso(time.time())} {type(error).__name__} {where}"]) + "\n")
    except Exception:
        pass


# --- reading one session file -----------------------------------------------------------------------------------

def is_count(value):
    """A finite number that is not negative."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def num(value):
    return value if is_count(value) else 0


def clean(value):
    """A string from a session file, safe to write: unpaired surrogates are replaced."""
    return str(value).encode("utf-8", "replace").decode("utf-8")


def user_text(content):
    """The text of a user record. None for a tool result, which no person typed."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        blocks = [b for b in content if isinstance(b, dict)]
        if any(b.get("type") == "tool_result" for b in blocks):
            return None
        return next((b.get("text") or "" for b in blocks if b.get("type") == "text"), "")
    return None


def record_id(uuid):
    return hashlib.sha256(str(uuid).encode()).hexdigest()[:8]


def read_record(o, n):
    """What one user or assistant record holds. None without a time or a message; bad data raises."""
    t = parse_ts(o.get("timestamp"))
    msg = o.get("message")
    if t is None or not isinstance(msg, dict):
        return None
    rec = {"t": t, "user": o["type"] == "user", "field": "turnOrigin" in o, "turn": False, "typed": False,
           "cwd": clean(o["cwd"]) if isinstance(o.get("cwd"), str) else "", "ver": clean(o.get("version") or ""),
           "entry": clean(o.get("entrypoint") or ""), "rid": record_id(o["uuid"]) if o.get("uuid") else "",
           "key": msg.get("id") or o.get("uuid") or f"line {n}", "model": "", "counts": None}
    hash(rec["key"])  # an id that cannot be a key is bad data
    if rec["user"]:
        text = user_text(msg.get("content"))
        if text is None or o.get("isCompactSummary") or o.get("isSidechain"):
            return rec
        rec["turn"] = o.get("turnOrigin") == "human"
        typed = text.strip() and text.lstrip()[0] not in "<["
        rec["typed"] = bool(typed and not o.get("isMeta") and "toolUseResult" not in o)
        return rec
    model, usage = msg.get("model"), msg.get("usage")
    if not isinstance(model, str) or model.startswith("<") or not isinstance(usage, dict):
        return rec
    split = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    if "ephemeral_5m_input_tokens" in split or "ephemeral_1h_input_tokens" in split:
        w5, w1 = num(split.get("ephemeral_5m_input_tokens")), num(split.get("ephemeral_1h_input_tokens"))
    else:
        w5, w1 = num(usage.get("cache_creation_input_tokens")), 0
    counts = [num(usage.get("input_tokens")), num(usage.get("output_tokens")),
              num(usage.get("cache_read_input_tokens")), w5, w1]
    long = counts[0] + counts[2] + counts[3] + counts[4] > BIG_PROMPT
    rec["model"], rec["counts"] = clean(model) + ("|long" if long else ""), counts
    return rec


def parse_file(path, copied=lambda rid: False):
    """Counts from one session file, by clock hour. A message written in several records is counted once.

    A forked session starts with records copied from its original: copied(record id) tells them, and they add nothing.
    """
    hours = {}     # hour -> {"t": human turns by the field, "x": by the text, "e": last record, "m": {model: counts}}
    messages = {}  # message id -> (hour, model, token counts)
    info = {"cwd": "", "ver": "", "entry": "", "start": None, "skipped": 0, "field": False, "naive": 0, "cs": 0}
    ids, taken, copying = [], set(), True  # own record ids; message ids of the copy; still in the copied beginning
    with open(path, "rb") as f:
        for n, raw in enumerate(f):
            if b'"assistant"' not in raw and b'"user"' not in raw and b'"cost-state"' not in raw:
                continue
            try:
                o = json.loads(raw)
                if not isinstance(o, dict):
                    continue
                if o.get("type") == "cost-state":
                    usage = o.get("modelUsage") or {}
                    info["cs"] = sum(num(m.get(k)) for m in usage.values() if isinstance(m, dict) for k in CS_KEYS)
                    continue
                if o.get("type") not in ("assistant", "user"):
                    continue
                r = read_record(o, n)
            except (TypeError, ValueError, AttributeError, KeyError, OverflowError, RecursionError):
                info["skipped"] += 1
                continue
            if r is None:
                info["skipped"] += 1
                continue
            if copying and r["rid"] and copied(r["rid"]):
                taken.add(r["key"])
                continue
            copying = False  # the first own record ends the copy for good
            if r["rid"]:
                ids.append(r["rid"])
            t = r["t"]
            if info["start"] is None or t < info["start"]:
                info["start"] = t
            if not info["cwd"] and r["cwd"]:
                info["cwd"] = project_label(r["cwd"])
            info["ver"] = r["ver"] or info["ver"]
            info["entry"] = info["entry"] or r["entry"]
            h = int(t // HOUR)
            bucket = hours.setdefault(h, {"t": 0, "x": 0, "e": t, "m": {}})
            bucket["e"] = max(bucket["e"], t)
            if r["user"]:
                info["field"] = info["field"] or r["field"]
                bucket["t"] += r["turn"]
                bucket["x"] += r["typed"]
                continue
            key, counts = r["key"], r["counts"]
            if counts is None or key in taken:
                continue
            info["naive"] += sum(counts)
            if key not in messages:
                messages[key] = (h, r["model"], counts)
            elif counts[1] >= messages[key][2][1]:  # the last record of a message has its full output count
                messages[key] = (messages[key][0], r["model"], counts)
    for h, model, counts in messages.values():
        m = hours[h]["m"].setdefault(model, [0, 0, 0, 0, 0, 0])
        for i in range(5):
            m[i] += counts[i]
        m[5] += 1
    info["h"] = {str(h): b for h, b in hours.items()}
    info["ids"] = "".join(ids)
    return info


def born_of(path, st):
    """When the file was created: st_birthtime; without it (Linux), what `stat -c %W` says; failing both, st_mtime."""
    born = getattr(st, "st_birthtime", None)
    if born is not None:
        return born
    try:
        done = subprocess.run(["stat", "-c", "%W", "--", path], capture_output=True, encoding="utf-8", timeout=5)
        born = float(done.stdout) if done.returncode == 0 else 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        born = 0
    return born if born > 0 else st.st_mtime


def session_files(projects):
    """{key: (path, session id, is a subagent file, stat)} for the session files under projects/.

    The key hides the path and leaves out the project folder, so a renamed folder is not a second session.
    Of two files with one key the one changed last is taken.
    """
    projects = str(projects)
    found = {}
    for folder, _, names in os.walk(projects):
        rel = os.path.relpath(folder, projects).split(os.sep)
        sub = len(rel) == 3 and rel[2] == "subagents"
        if not sub and (len(rel) != 1 or rel[0] == "."):
            continue
        for name in sorted(names):
            if not name.endswith(".jsonl"):
                continue
            path = os.path.join(folder, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            key = hashlib.sha256("/".join(rel[1:] + [name]).encode()).hexdigest()[:16]
            if key not in found or st.st_mtime_ns > found[key][3].st_mtime_ns:
                found[key] = (path, rel[1] if sub else name[:-6], sub, st)
    return found


def record_owners(state):
    """{record id: (born, key) of the earliest file that has it as its own}."""
    owners = {}
    for key, rec in state["files"].items():
        add_owner(owners, rec["ids"], (rec["born"], key))
    return owners


def add_owner(owners, ids, file):
    for i in range(0, len(ids), 8):
        rid = ids[i:i + 8]
        owners[rid] = min(owners.get(rid, file), file)


# --- cost -------------------------------------------------------------------------------------------------------

def load_weights(folder=None):
    """The bundled weights; a weights.json in the log's folder replaces single entries."""
    weights = json.loads((Path(__file__).resolve().parent / "weights.json").read_text(encoding="utf-8"))
    own = (folder / "weights.json") if folder else None
    if own and own.exists():
        try:
            extra = json.loads(own.read_text(encoding="utf-8"))
            models = extra.get("models") or {}
            entries = list(models.items()) + ([("default", extra["default"])] if "default" in extra else [])
            for name, value in entries:
                if not (isinstance(value, list) and len(value) == 5 and all(map(is_count, value))):
                    raise Damaged(f'weights.json in the log\'s folder: "{name}" needs five numbers: input, output, '
                                  f'cache read, 5-minute cache write, 1-hour cache write (units per million tokens)')
            weights["models"].update(models)
            weights["default"] = extra.get("default", weights["default"])
            weights["as_of"] = f"{weights['as_of']}, with your weights.json"
        except (ValueError, AttributeError, TypeError, OverflowError):
            raise Damaged("weights.json in the log's folder cannot be read")
    return weights


def model_name(model):
    """claude-haiku-4-5-20251001[1m]|long -> haiku-4-5"""
    name = model.split("|")[0].split("[")[0]
    name = re.sub(r"-\d{8}$", "", name)
    return name[7:] if name.startswith("claude-") else name


def weight_of(model, weights):
    """Weights of a model, and whether the table knows it."""
    name = model_name(model)
    table = weights["models"]
    if model.endswith("|long") and name + "|long" in table:
        return table[name + "|long"], True
    if name in table:
        return table[name], True
    return weights["default"], False


# --- from files to rows -----------------------------------------------------------------------------------------

def first_stretch(hours):
    """The hours of a session up to its first pause longer than PAUSE_HOURS."""
    out = hours[:1]
    for h in hours[1:]:
        if h - out[-1] > PAUSE_HOURS:
            break
        out.append(h)
    return out


def render(state, setups, weights):
    """One row per session that has its main file in the state."""
    groups = {}
    for rec in state["files"].values():
        groups.setdefault(rec["sid"], []).append(rec)
    rows = []
    for sid, recs in groups.items():
        main = next((r for r in recs if not r["sub"]), None)
        hours = sorted({int(h) for r in recs for h in r["h"]})
        if main is None or main["start"] is None or not hours:
            continue
        keep = {str(h) for h in first_stretch(hours)}
        tokens, cost, cost_all, models, unknown, subagents = [0, 0, 0, 0, 0], 0.0, 0.0, set(), set(), 0
        for r in recs:
            used = False
            for h, bucket in r["h"].items():
                for model, c in bucket["m"].items():
                    w, known = weight_of(model, weights)
                    part = sum(c[i] * w[i] for i in range(5)) / 1e6
                    cost_all += part
                    if h in keep:
                        cost += part
                        used = True
                        models.add(model_name(model))
                        if not known:
                            unknown.add(model_name(model))
                        for i in range(5):
                            tokens[i] += c[i]
            subagents += r["sub"] and used
        turns = "t" if main["field"] else "x"
        setup = setups.get(sid, {})
        noted = parse_ts(setup.get("t"))
        if noted is None or noted - main["start"] > SETUP_GRACE:  # noted when an old session was resumed
            setup = {}
        rows.append({
            "session": sid, "started": iso(main["start"]),
            "ended": iso(max(b["e"] for r in recs for h, b in r["h"].items() if h in keep)),
            "project": main["cwd"], "human_turns": sum(b[turns] for h, b in main["h"].items() if h in keep),
            "turns_by": "field" if main["field"] else "text", "cost": f"{cost:.4f}", "cost_all": f"{cost_all:.4f}",
            "later_activity": "yes" if len(keep) < len(hours) else "no",
            "tokens_in": tokens[0], "tokens_out": tokens[1], "cache_read": tokens[2],
            "cache_write": tokens[3] + tokens[4], "subagents": subagents, "models": ";".join(sorted(models)),
            "unknown_models": ";".join(sorted(unknown)), "cc_version": main["ver"], "entry": main["entry"],
            "setup_user": setup.get("user", ""), "setup_project": setup.get("project", ""),
            "skipped_lines": sum(r["skipped"] for r in recs)})
    return sorted(rows, key=lambda r: (r["started"], r["session"]))


def sync(folder=None, projects=None, wait=0.0):
    """Read the session files that changed, rewrite sessions.csv. None when another process holds the lock."""
    folder = folder or data_dir()
    projects = projects or config_dir() / "projects"
    with locked(folder, wait) as mine:
        if not mine:
            return None
        state = load_state(folder)
        found = session_files(projects) if projects.is_dir() else {}
        todo = []  # (born, key) of the files that changed; read oldest first, so an original comes before its forks
        for key, (path, sid, sub, st) in found.items():
            old = state["files"].get(key)
            if old is None or old["k"] != [st.st_size, st.st_mtime_ns]:
                todo.append((old["born"] if old else born_of(path, st), key))
        owners = record_owners(state) if todo else {}
        changed = failed = 0
        for born, key in sorted(todo):
            path, sid, sub, st = found[key]
            try:
                rec = parse_file(path, lambda rid: rid in owners and owners[rid] < (born, key))
            except Exception as error:  # one bad file does not stop the log; what was read before stays
                log_error(folder, error)
                failed += 1
                continue
            stamp = [st.st_size, st.st_mtime_ns]
            old = state["files"].get(key)
            if old and old["start"] is not None and rec["start"] is None:  # the file was emptied
                old["k"] = stamp
            else:
                rec.update(k=stamp, sid=sid, sub=sub, born=born)
                state["files"][key] = rec
                add_owner(owners, rec["ids"], (born, key))
            changed += 1
            if changed % CHECKPOINT == 0:  # an interrupted import keeps what it has read
                write_atomic(folder / "state.json", json.dumps(state))
        write_atomic(folder / "state.json", json.dumps(state))
        rows = render(state, load_setups(folder), load_weights(folder))
        write_atomic(folder / "sessions.csv", csv_text(COLUMNS, rows))
        return {"on_disk": len(found), "read": changed, "failed": failed, "known": len(state["files"]),
                "rows": len(rows)}


def read_journal(folder):
    """The rows of sessions.csv with numbers as numbers and times as seconds."""
    rows = read_csv(folder / "sessions.csv", COLUMNS)
    try:
        for r in rows:
            r["started_ts"], r["ended_ts"] = parse_ts(r["started"]), parse_ts(r["ended"])
            for c in ("cost", "cost_all"):
                r[c] = float(r[c])
            for c in ("human_turns", "subagents", "skipped_lines"):
                r[c] = int(r[c])
            if r["started_ts"] is None or r["ended_ts"] is None:
                raise ValueError
    except ValueError:
        raise Damaged("sessions.csv has a cell that is not a number or a time. Delete it; the next sync rebuilds it.")
    return rows


def read_marks(folder):
    return {r["session"]: r for r in read_csv(folder / "marks.csv", MARK_COLUMNS)}


def is_closed(row, now):
    """Quiet for longer than PAUSE_HOURS: the row will not change any more."""
    return int(now // HOUR) - int(row["ended_ts"] // HOUR) > PAUSE_HOURS


# --- the setup's fingerprint ------------------------------------------------------------------------------------

def setup_files(top):
    """Files under a setup folder. Linked folders are followed, each real folder once."""
    seen = set()
    for folder, dirs, names in os.walk(top, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:
            dirs[:] = []
            continue
        seen.add(real)
        dirs[:] = sorted(d for d in dirs if d not in NOT_SETUP["folders"])
        for name in sorted(names):
            if name not in NOT_SETUP["names"] and not name.endswith(NOT_SETUP["suffixes"]):
                yield Path(folder) / name


def manifest(root, parts):
    """{relative path: short sha256} for the setup files under root. Contents are not kept."""
    out = {}
    for part in parts:
        top = root / part
        for path in [top] if top.is_file() else setup_files(top):
            if not path.is_file():  # a named pipe would block the read
                continue
            if len(out) >= MAX_SETUP_FILES:
                out["(more files, not hashed)"] = ""
                return out
            try:
                out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            except OSError:
                continue
    return out


def plugin_versions(config):
    """Installed plugins as 'id@version' lines; the file itself also holds dates and paths, which are left out."""
    try:
        plugins = json.loads((config / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))["plugins"]
        return sorted(f"{name}@{e.get('version', '')}" for name, entries in plugins.items() for e in entries)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def save_manifest(folder, files):
    setup_id = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:12]
    path = folder / "setups" / f"{setup_id}.json"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps(files, sort_keys=True, indent=0))
    return setup_id


def fingerprint(folder, project_root):
    """Ids of the user setup and of the project setup as they are now."""
    config = config_dir()
    user = manifest(config, USER_PARTS)
    plugins = plugin_versions(config)
    if plugins:
        user["(plugins)"] = hashlib.sha256("\n".join(plugins).encode()).hexdigest()[:16]
    project = manifest(Path(project_root), PROJECT_PARTS) if project_root else {}
    return save_manifest(folder, user), save_manifest(folder, project) if project else ""


def note_setup(folder, event):
    """Called at session start: which setup this session starts with. One appended line."""
    stem = Path(str(event.get("transcript_path") or "")).stem
    session = stem or str(event.get("session_id") or "")
    if not session:
        return
    folder.mkdir(parents=True, exist_ok=True)
    user, project = fingerprint(folder, os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or "")
    line = json.dumps({"t": iso(time.time()), "session": session, "user": user, "project": project}) + "\n"
    fd = os.open(folder / "setups.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line.encode())  # one short append: lines of two sessions do not mix
    finally:
        os.close(fd)


def load_setups(folder):
    """{session: its first recorded setup}. Lines that cannot be read are skipped."""
    out = {}
    path = folder / "setups.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
                out.setdefault(rec["session"], rec)
            except (ValueError, KeyError, TypeError):
                continue
    return out


def setup_diff(folder, a, b):
    """Names of the setup files that differ between two setup ids."""
    try:
        x, y = (json.loads((folder / "setups" / f"{i}.json").read_text(encoding="utf-8")) for i in (a, b))
    except (OSError, ValueError):
        return []
    return sorted(k for k in set(x) | set(y) if x.get(k) != y.get(k))
