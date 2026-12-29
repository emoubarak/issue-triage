#!/usr/bin/env python3
"""[loop] pause_command: exits 0 while a task of github.com/mahdidaemon/routines is paused, 1 otherwise.

Usage: routines_paused.py TASK   ($ROUTINES_STATE names another state file; an unreadable one is an error, exit 2)
"""
import json
import os
import sys
from pathlib import Path


def paused(task, state):
    data = json.loads(Path(state).read_text(encoding="utf-8"))
    return task in data.get("pauses", {})


def main(argv):
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    state = os.environ.get("ROUTINES_STATE") or Path.home() / ".local/share/routines/state.json"
    try:
        if not paused(argv[0], state):
            return 1
    except (OSError, ValueError) as error:
        print(f"{state}: {error}", file=sys.stderr)
        return 2
    print(f"routine {argv[0]} paused")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
