"""One record per ticket in <runs_dir>/loop-state.json, and the choice of the next tickets."""
from datetime import datetime
import fcntl
import json
import os
import re
import time

import config
import retry
import writes
from loop import chain, settings

_READY_CACHE = {}  # repo_lower -> (timestamp, set_of_issue_numbers)


def _live_ready_numbers(repo):
    """Open issue numbers carrying the 'ready' label on GitHub (cached 60s; None if gh fails)."""
    key = repo.lower()
    now = time.time()
    cached = _READY_CACHE.get(key)
    if cached and now - cached[0] < 60:
        return cached[1]
    try:
        raw = retry.sh(["gh", "issue", "list", "--repo", repo, "--label", "ready", "--state", "open",
                        "--limit", "200", "--json", "number"], check=True)
        nums = {int(x["number"]) for x in json.loads(raw or "[]") if "number" in x}
        _READY_CACHE[key] = (now, nums)
        return nums
    except (RuntimeError, ValueError, OSError):
        return None

VERSION = 1                 # raise it to give every rejected ticket one more try (new model, new rules)
DONE = {"pr", "merged_doc", "merged", "already_closed", "pr_closed", "needs_go", "closed_triage", "archived_repo"}

CODE = re.compile(r"\.(py|pyw|js|mjs|cjs|ts|tsx|jsx|sh|bash|rb|go|rs|php|java|kt|c|h|cc|cpp|swift|lua|pl|sql|toml|ya?ml"
                  r"|astro|vue|svelte|css|scss)$", re.I)
DOC_TICKET = re.compile(r"\.(md|mdx|markdown|rst|txt)$|(^|/)docs?/|(^|/)(readme|guide|docs?)[^/]*\.html?$"
                        r"|(^|/)(locales?|i18n|lang|langs|translations?|textes?|strings|messages)/[^/]*\.json$"
                        r"|[._-](fr|en|de|es|it|nl|pt)\.json$", re.I)


def path():
    return config.runs_dir() / "loop-state.json"


def load():
    return settings.read_json(path(), {})


def locked(name):
    """An exclusive lock kept while the returned file is open."""
    config.runs_dir().mkdir(parents=True, exist_ok=True)
    f = open(config.runs_dir() / name, "a")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def write_json(target, data):
    """Never a half-written file for another session to read as empty."""
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, target)


def save(key, record, dry=False):
    """Written into the state re-read just before: the review pass or the owner may have changed it meanwhile."""
    if dry:
        return
    with locked("loop-state.json.lock"):
        state = load()
        state[key] = record
        write_json(path(), state)


def estimates():
    """{(repo, n): estimate}: every effort list, the most recent line of each ticket wins."""
    seen = {}
    for f in sorted(config.runs_dir().glob("effort-*.jsonl"), key=lambda f: (f.stat().st_mtime, f.name)):
        for line in f.read_text().splitlines():
            try:
                e = json.loads(line) if line.strip() else None
            except ValueError:      # last line being written
                e = None
            if isinstance(e, dict) and "repo" in e and "n" in e and "agent_ready" in e:
                seen[(e["repo"], e["n"])] = e
    return seen


def last_triages():
    """(repo, n) -> time of the latest archived triage or effort estimate."""
    seen = {}
    for f in config.runs_dir().glob("20??-??-??-*/[0-9]*.json"):
        if not f.stem.isdigit():
            continue
        key = (f.parent.name[11:].replace("_", "/", 1), int(f.stem))
        seen[key] = max(seen.get(key, 0), f.stat().st_mtime)
    for f in config.runs_dir().glob("20??-??-??-*/[0-9]*.effort.json"):
        stem = f.name[:-len(".effort.json")]
        if not stem.isdigit():
            continue
        key = (f.parent.name[11:].replace("_", "/", 1), int(stem))
        seen[key] = max(seen.get(key, 0), f.stat().st_mtime)
    return seen


def too_much_doc(e):
    """A documentation, translation or label ticket estimated above the limit is not for a small model."""
    names = [f for f in (e.get("files") or []) if f]
    try:
        lines = int(e.get("estimated_lines") or 0)
    except (TypeError, ValueError):
        lines = 0
    return (lines > settings.loop()["max_doc_lines"] and bool(names)
            and all(DOC_TICKET.search(f) and not CODE.search(f) for f in names))


def to_rework(prev):
    """The reviewer asked for changes (or the rework was cut on the way) and the second chance is not used yet."""
    return bool(prev) and bool(prev.get("changes")) and not prev.get("chances") and \
        prev.get("status") in ("changes", "error")


def next_retry_at(prev):
    """Timestamp of the next automatic retry for a terminally blocked ticket, or None when not eligible."""
    if not prev or not isinstance(prev, dict):
        return None
    status = prev.get("status")
    cfg = settings.loop()
    max_cycles = int(cfg.get("retry_max_cycles") or 0)
    cooldown_h = float(cfg.get("retry_cooldown_hours") or 0)
    if max_cycles <= 0 or cooldown_h <= 0:
        return None
    is_terminal = (
        status == "rejected"
        or (status == "abandoned" and bool(prev.get("abandon_final")))
        or (status == "error" and int(prev.get("days") or 1) >= int(cfg.get("error_days") or 3))
    )
    if not is_terminal:
        return None
    cycles = int(prev.get("auto_retries") or 0)
    if cycles >= max_cycles or prev.get("escalated"):
        return None
    raw_when = prev.get("when") or prev.get("abandoned_at") or ""
    if not raw_when:
        return None
    try:
        when_ts = datetime.fromisoformat(str(raw_when)).timestamp()
    except ValueError:
        return None
    return when_ts + cooldown_h * 3600 * (2 ** cycles)


def is_auto_retry(prev, now=None):
    """True when a terminally blocked ticket has passed its cooldown and is due for an automatic retry."""
    nxt = next_retry_at(prev)
    return nxt is not None and nxt <= (time.time() if now is None else now)


def to_try(prev):
    """Never tried, an error that is not a verdict (up to error_days days), rejected by an earlier version of the rules,
    changes asked once, a pull request dropped by the reviewer once, or a blocked ticket past its auto-retry cooldown."""
    if not prev:
        return True
    status = prev.get("status")
    if status == "untrusted":   # someone else's issue: look again after the cooldown, the owner may have labelled it
        try:
            seen = datetime.fromisoformat(str(prev.get("when"))).timestamp()
        except ValueError:
            return True
        return seen + float(settings.loop().get("retry_cooldown_hours") or 24) * 3600 <= time.time()
    if status == "ready":       # a diff waiting for the write switches
        return all(writes.allowed(k) for k in ("push", "pr", "label"))
    if status == "changes":
        return not prev.get("chances")
    if status == "abandoned":
        return not prev.get("abandon_final") or is_auto_retry(prev)
    if status == "error":
        if prev.get("days", 1) < settings.loop()["error_days"] and float(prev.get("after") or 0) <= time.time():
            return True
        return is_auto_retry(prev)
    if status == "rejected":
        return prev.get("version", VERSION) < VERSION or is_auto_retry(prev)
    return False


def skip_labeled(e):
    """True when the issue carries a label listed in [loop] skip_labels."""
    skipped = {str(x).lower() for x in (settings.loop().get("skip_labels") or [])}
    if not skipped:
        return False
    labels = {str(x).lower() for x in (e.get("labels") or [])}
    return bool(skipped & labels)


def is_eligible_estimate(e, repo=None):
    """True when an estimate allows the loop to attempt the ticket (ignoring loop-state / repo filters)."""
    if not e or e.get("wrong_repo") or skip_labeled(e):
        return False
    if e.get("agent_ready"):
        return True
    target_repo = e.get("code_repo") or repo or e.get("repo")
    return (
        int(e.get("difficulty") or 9) <= 4
        and not (e.get("blockers") or [])
        and e.get("verdict") in ("not_started", "partial", None)
        and (chain.has_frontier(chain.fix_chain(target_repo)) or chain.has_frontier(chain.fix_chain(target_repo, True)))
    )


def candidates(state, repos, counts=None, names=None):
    """Tickets to try: rejected ones first, repositories with a test command, easiest first. `counts` receives why
    tickets are left out, `names` which ones."""
    counts = counts if counts is not None else {}
    out = []
    for (repo, n), e in estimates().items():
        if e.get("wrong_repo"):
            counts["wrong repository"] = counts.get("wrong repository", 0) + 1
            continue
        if skip_labeled(e):
            counts["skipped label"] = counts.get("skipped label", 0) + 1
            continue
        code_repo = e.get("code_repo") or config.route_target(repo, e.get("labels") or [])
        if not is_eligible_estimate(e, code_repo):
            continue
        prev = state.get(f"{repo}#{n}")
        why = ("hidden" if settings.hidden(repo) or settings.hidden(code_repo) else
               "outside the loop" if settings.excluded(repo) or settings.excluded(code_repo) else
               "repository not listed or not private" if repo not in repos or code_repo not in repos else
               None if to_try(prev) else f"already judged ({prev.get('status')})")
        if not why and settings.ready_only(code_repo, repos.get(code_repo)):
            labels = {str(x).lower() for x in (e.get("labels") or [])}
            live_ready = _live_ready_numbers(repo) if "ready" not in labels else None
            if "ready" not in labels and (live_ready is None or int(n) not in live_ready):
                why = "waiting for label ready (pr-only mode)"
        if not why and too_much_doc(e) and not to_rework(prev):
            why = "documentation or labels estimated too long"
        if why:
            counts[why] = counts.get(why, 0) + 1
            if names is not None:
                names.setdefault(why, []).append(f"{repo}#{n}")
            continue
        item = {**e, "code_repo": code_repo} if code_repo != repo else e
        out.append(item)
    counts["candidates"] = len(out)

    def rank(e):
        prev = state.get(f"{e['repo']}#{e['n']}") or {}
        auto = is_auto_retry(prev)
        target = e.get("code_repo") or e["repo"]
        return (auto, prev.get("status") != "rejected" or auto, not repos[target].get("test"), e.get("difficulty", 9),
                e["repo"], e["n"])
    out.sort(key=rank)
    return out
