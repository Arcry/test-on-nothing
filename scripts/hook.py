"""SessionStart hook: note the setup version and bring the task log up to date. Prints nothing and never fails.

This file must stay readable by old Python 3 versions: it checks the version before it imports the rest.
"""
import os
import sys


def main(version=None, stdin=None):
    version = version or sys.version_info
    if tuple(version[:2]) < (3, 10):
        return 0
    try:
        import json
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import tasklog
        folder = tasklog.data_dir()
        if (folder / "off").exists():
            return 0
        try:
            text = stdin.read() if stdin else sys.stdin.buffer.read().decode("utf-8")
            event = json.loads(text or "{}")
        except ValueError:
            event = {}
        if not isinstance(event, dict):
            event = {}
        for step in (lambda: tasklog.note_setup(folder, event), lambda: tasklog.sync(folder)):
            try:
                step()
            except Exception as error:
                tasklog.log_error(folder, error)
    except BaseException:
        pass
    return 0


if __name__ == "__main__":
    try:
        quiet = os.open(os.devnull, os.O_WRONLY)
        os.dup2(quiet, 1)
        os.dup2(quiet, 2)
    except OSError:
        pass
    sys.exit(main())
