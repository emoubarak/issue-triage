#!/usr/bin/env python3
"""Reset one or more blocked/rejected tickets in loop-state.json so the fix loop tries them again.

    retry_ticket.py owner/repo#12 [owner/repo#34 ...]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import writes  # noqa: E402
from loop import state  # noqa: E402


def reset_tickets(keys):
    removed = []
    with state.locked("loop-state.json.lock"):
        data = state.load()
        for k in keys:
            if k in data:
                data.pop(k, None)
                removed.append(k)
        state.write_json(state.path(), data)
    for k in keys:
        if "#" in k:
            repo, _, n = k.rpartition("#")
            if n.isdigit():
                try:
                    writes.issue_labels(repo, int(n), remove=("agent-blocked", "needs-human"))
                except Exception:
                    pass
    return removed


def main(argv=None):
    keys = [a.strip() for a in (argv if argv is not None else sys.argv[1:]) if "#" in a]
    if not keys:
        sys.exit("usage: issue-triage retry owner/repo#n [...]")
    done = reset_tickets(keys)
    print(f"reset {len(done)} ticket(s): {', '.join(done) if done else 'none (not in loop-state)'}")


if __name__ == "__main__":
    main()
