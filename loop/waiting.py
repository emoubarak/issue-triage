#!/usr/bin/env python3
"""Tickets that wait for the owner: the loop will not move them by itself. One Telegram message a day at most, and only
when the list changed.

    waiting.py            print the list
    waiting.py --send     send it if due
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
import retry  # noqa: E402
from loop import external, settings, state  # noqa: E402

LIMIT = 3600      # a Telegram message is cut at 3800 characters


def why_stuck(record, estimate, code_repo):
    """Why no automatic attempt will follow this failed one, or None when the loop will still try the ticket."""
    failure = str((record.get("reasons") or [record.get("detail") or record.get("abandon") or "no detail"])[0])
    failure = " ".join(failure.split())[:140]
    if record.get("escalated"):
        return f"{record.get('auto_retries', 0)} retries failed: {failure}"
    e = estimate or {}
    if e.get("wrong_repo"):
        return "filed in the wrong repository"
    if not state.is_eligible_estimate(estimate, code_repo):
        if e.get("verdict") == "done":
            return "triage says it is already done: close it"
        if e.get("blockers"):
            return "open question: " + " ".join(str(e["blockers"][0]).split())[:140]
        return f"not attempted by the loop (estimate): {failure}"
    if state.too_much_doc(e) and not state.to_rework(record):
        return "documentation change too long for the loop"
    if record.get("status") == "error" and int(record.get("days") or 1) < settings.loop()["error_days"]:
        return None
    if state.to_try(record) or state.next_retry_at(record) is not None:
        return None
    return f"no retry left: {failure}"


def collect(repos):
    """[(key, url, reason)] sorted by ticket. None when GitHub does not answer: an incomplete list is not a change."""
    estimates, out, failed = state.estimates(), [], {}
    for key, record in state.load().items():
        repo, _, number = key.rpartition("#")
        if not isinstance(record, dict) or not number.isdigit() or repo not in repos or settings.hidden(repo):
            continue
        estimate = estimates.get((repo, int(number)))
        code_repo = (estimate or {}).get("code_repo") or record.get("code_repo") or repo
        if settings.excluded(repo) or settings.excluded(code_repo) or settings.hidden(code_repo):
            continue
        url = f"https://github.com/{repo}/issues/{number}"
        if record.get("status") == "needs_go":
            out.append((key, record.get("pr") or url, "pull request reviewed, waits for your go"))
        elif record.get("status") in ("rejected", "abandoned", "error"):
            reason = why_stuck(record, estimate, code_repo)
            if reason:
                failed.setdefault(repo, []).append((key, int(number), url, reason))
    for repo, items in failed.items():
        try:
            raw = retry.sh(["gh", "issue", "list", "--repo", repo, "--state", "open", "--limit", "500",
                            "--json", "number"], check=True)
            opened = {int(x["number"]) for x in json.loads(raw or "[]")}
        except (RuntimeError, ValueError, OSError):
            return None
        out += [(key, url, reason) for key, number, url, reason in items if number in opened]
    return sorted(out)


def message(items, new=()):
    lines = [f"[issue-triage] {len(items)} ticket(s) wait for you"]
    ordered = sorted(items, key=lambda i: i[0] not in new)      # the new ones are never the ones cut off
    for shown, (key, url, reason) in enumerate(ordered):
        line = f"\n{'NEW ' if key in new else ''}{key}: {reason}\n{url}"
        if len("\n".join(lines)) + len(line) > LIMIT:
            lines.append(f"\n+{len(items) - shown} more: issue-triage waiting")
            break
        lines.append(line)
    return "\n".join(lines)


def notify(repos, say=print, dry=False, now=None):
    """Send the list if it changed, once a day at most and not before [loop] waiting_alert_hour (negative: never)."""
    now = now or datetime.now()
    hour = int(settings.loop().get("waiting_alert_hour", -1))
    if dry or hour < 0 or now.hour < hour:
        return False
    today = now.date().isoformat()
    stamp = config.runs_dir() / "waiting.json"
    with state.locked("waiting.json.lock"):
        last = settings.read_json(stamp, {})
        if last.get("day") == today:
            return False
        items = collect(repos)
        if items is None:
            return False
        keys = [key for key, _, _ in items]
        if keys == last.get("keys", []):
            return False
        if items and not external.notify_telegram(message(items, set(keys) - set(last.get("keys", [])))):
            return False
        state.write_json(stamp, {"day": today if items else last.get("day"), "keys": keys})
    if items:
        say(f"- {now:%H:%M} owner told about {len(items)} waiting ticket(s)")
    return bool(items)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    repos = settings.repositories()
    if "--send" in argv:
        notify(repos)
        return 0
    items = collect(repos)
    if items is None:
        sys.exit("GitHub does not answer")
    print(message(items) if items else "no ticket waits for you")
    return 0


if __name__ == "__main__":
    sys.exit(main())
