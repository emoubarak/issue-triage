#!/usr/bin/env python3
"""Optional: close the issues that the latest triage marks closable.

    close.py            # dry run: print what would be closed
    ISSUE_TRIAGE_ALLOW_CLOSE=1 ISSUE_TRIAGE_ALLOW_COMMENT=1 close.py

Only repositories listed in [close] repos are touched. An issue there is closed only if its latest triage says closable (both passes agree), it is still open, it was not updated
since that triage, and it is not in <runs_dir>/closed.json: what this tool closed, so reopening an issue is final.
Add keys there for issues it must never close. Without ISSUE_TRIAGE_ALLOW_CLOSE nothing is written.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import retry  # noqa: E402
import writes  # noqa: E402


def latest_closable(runs):
    """{(repo, n): (result, time of the triage)} for issues whose most recent triage says closable."""
    found = {}
    for f in sorted(runs.glob("20??-??-??-*/*.json"), key=lambda f: (f.stat().st_mtime, f.name)):
        if not f.stem.isdigit():
            continue
        key = (f.parent.name[11:].replace("_", "/", 1), int(f.stem))
        try:
            result = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if result.get("closable") is True:
            found[key] = (result, f.stat().st_mtime)
        else:
            found.pop(key, None)     # a newer triage that no longer says closable cancels the older one
    return found


def comment_body(result):
    verdict = result.get("verdict", {})
    evidence = [str(x)[:300] for x in (verdict.get("evidence") or [])[:6]]
    return (f"Closed by issue-triage: the triage and its counter-argument pass conclude **{verdict.get('verdict')}** "
            f"(close score {int(verdict.get('close_score') or 0)}).\n\n{str(verdict.get('reason') or '')[:1000]}\n" +
            ("\nEvidence:\n" + "\n".join(f"- {e}" for e in evidence) + "\n" if evidence else "") +
            f"\nReopen it if this is wrong. Model: `{result.get('model', '?')}`.")


def close_all(runs, say=print, repos=None, skip=()):
    """Return the keys ("owner/name#n") that were closed. `repos` replaces the [close] list (the fix loop passes its
    private repositories); `skip` holds keys another part of the loop owns."""
    ledger_file = runs / "closed.json"
    ledger = json.loads(ledger_file.read_text()) if ledger_file.exists() else {}
    listed = {r.lower() for r in (config.load()["close"]["repos"] if repos is None else repos)}
    live = writes.allowed("close")
    closed = []
    for (repo, n), (result, triaged) in sorted(latest_closable(runs).items()):
        key = f"{repo}#{n}"
        if repo.lower() not in listed or key in ledger or key in skip:
            continue
        try:
            issue = json.loads(retry.sh(["gh", "issue", "view", str(n), "--repo", repo, "--json",
                                         "state,updatedAt,title"], check=True) or "{}")
        except (RuntimeError, ValueError) as ex:
            say(f"{key}: cannot read ({str(ex)[:120]})")
            continue
        if issue.get("state") != "OPEN":
            continue
        try:
            updated = datetime.fromisoformat(str(issue.get("updatedAt", "")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            updated = 0
        if updated > triaged + 5:    # changed since the triage: the verdict may be stale
            continue
        verdict = result.get("verdict", {})
        if not live:
            say(f"would close {key} ({verdict.get('verdict')} {verdict.get('close_score')}): "
                f"{issue.get('title', '')[:80]}")
            continue
        try:
            if writes.allowed("comment"):
                (writes.comment if repos is None else writes.issue_comment)(repo, n, comment_body(result))
            (writes.close if repos is None else writes.issue_close)(repo, n, verdict.get("verdict") == "done")
        except (RuntimeError, PermissionError) as ex:
            say(f"{key}: close failed ({str(ex)[:150]})")
            continue
        ledger[key] = datetime.now().isoformat(timespec="minutes")
        ledger_file.write_text(json.dumps(ledger, indent=1))
        say(f"closed {key} ({verdict.get('verdict')}): {issue.get('title', '')[:80]}")
        closed.append(key)
    return closed


if __name__ == "__main__":
    close_all(config.runs_dir())
