"""Watch default-branch GitHub Actions runs on active repos and open/close CI failure issues automatically."""
import json
import re
from datetime import datetime

import config
import retry
import writes
from loop import settings, state

FAIL_CONCLUSIONS = {"failure", "timed_out"}
PASS_CONCLUSIONS = {"success", "skipped", "neutral"}


def _store_path():
    return config.runs_dir() / "ci-watch.json"


def _load():
    return settings.read_json(_store_path(), {})


def _save(data, dry=False):
    if dry:
        return
    with state.locked("ci-watch.json.lock"):
        state.write_json(_store_path(), data)


def _latest_workflows(repo, branch):
    """Return {workflowName: run_dict} for the latest completed push run of each workflow on `branch`."""
    try:
        raw = retry.sh([
            "gh", "run", "list", "--repo", repo, "--branch", branch, "--event", "push",
            "--limit", "20", "--json", "databaseId,workflowName,status,conclusion,headSha,url,createdAt",
        ], check=True)
        runs = json.loads(raw or "[]")
    except (RuntimeError, ValueError, OSError):
        return None
    latest = {}
    for run in runs:
        wf = run.get("workflowName") or ""
        if not wf or wf in latest:
            continue
        if run.get("status") != "completed":
            latest[wf] = None      # workflow still running: do not open or close yet
            continue
        latest[wf] = run
    return latest


def _failed_log_tail(repo, run_id, max_chars=3000):
    try:
        raw = retry.sh(["gh", "run", "view", str(run_id), "--repo", repo, "--log-failed"], check=True)
    except (RuntimeError, OSError):
        return ""
    lines = [line for line in raw.splitlines() if line.strip()]
    tail = "\n".join(lines[-55:])
    return tail[-max_chars:]


def _existing_ci_issue(repo, workflow):
    """Return open issue number if a CI failure issue for this workflow already exists."""
    try:
        raw = retry.sh([
            "gh", "issue", "list", "--repo", repo, "--state", "open",
            "--search", f"CI failed {workflow} in:title", "--limit", "10", "--json", "number,title",
        ], check=True)
        for item in json.loads(raw or "[]"):
            title = str(item.get("title") or "").lower()
            if "ci failed" in title and workflow.lower() in title:
                return int(item["number"])
    except (RuntimeError, ValueError, OSError):
        pass
    return None


def _issue_is_open(repo, number):
    try:
        info = json.loads(retry.sh(["gh", "issue", "view", str(number), "--repo", repo, "--json", "state"],
                                   check=True) or "{}")
        return info.get("state") == "OPEN"
    except (RuntimeError, ValueError, OSError):
        return False


def check_repo(repo, cfg, store, say=print, dry=False):
    """Check one repo's default/configured branch workflows. Returns list of action strings."""
    branch = settings.base_branch(repo, cfg) or "main"
    latest = _latest_workflows(repo, branch)
    if not latest:
        return []
    actions = []
    for wf, run in latest.items():
        if run is None:
            continue
        key = f"{repo}::{wf}"
        prev = store.get(key) or {}
        conclusion = str(run.get("conclusion") or "").lower()
        sha = str(run.get("headSha") or "")
        short_sha = sha[:7] or "unknown"
        run_id = run.get("databaseId")
        run_url = run.get("url") or ""

        if conclusion in PASS_CONCLUSIONS:
            prev_num = prev.get("issue")
            if prev_num and _issue_is_open(repo, prev_num):
                if not dry and writes.allowed("close"):
                    try:
                        if writes.allowed("comment"):
                            writes.issue_comment(
                                repo, prev_num,
                                f"CI workflow `{wf}` is back to green on `{branch}` (`{short_sha}`): {run_url}",
                            )
                        writes.issue_close(repo, prev_num, completed=True)
                    except (PermissionError, RuntimeError, OSError):
                        continue
                store.pop(key, None)
                actions.append(f"closed {repo}#{prev_num} ({wf} green)")
            elif prev:
                store.pop(key, None)
            continue

        if conclusion not in FAIL_CONCLUSIONS:
            continue

        # Already tracked for this commit, or an open CI issue already exists for this workflow
        if prev.get("sha") == sha:
            continue
        if prev.get("issue") and _issue_is_open(repo, prev["issue"]):
            store[key] = {**prev, "sha": sha, "run_id": run_id, "at": datetime.now().isoformat(timespec="minutes")}
            continue
        existing = _existing_ci_issue(repo, wf)
        if existing:
            store[key] = {"sha": sha, "workflow": wf, "run_id": run_id, "issue": existing,
                          "at": datetime.now().isoformat(timespec="minutes")}
            continue

        title = f"CI failed on {branch}: {wf} ({short_sha})"
        log_tail = _failed_log_tail(repo, run_id)
        body = (
            f"GitHub Actions workflow **`{wf}`** failed on `{branch}` at commit `{short_sha}`.\n\n"
            f"- Run: {run_url}\n"
            f"- Branch: `{branch}`\n\n"
            + (f"### Failed log excerpt\n```text\n{log_tail}\n```\n\n" if log_tail else "")
            + "### Acceptance criteria\n"
            + f"- Fix the root cause so workflow `{wf}` passes on `{branch}`.\n"
            + "- Keep or add tests covering the failure.\n"
        )
        if dry:
            actions.append(f"would open CI issue on {repo} ({wf} {short_sha})")
            continue
        if not writes.allowed("pr"):
            continue
        try:
            url = writes.issue_create(repo, title, body, labels=("ci", "bug"))
        except (PermissionError, RuntimeError, OSError):
            continue
        m = re.search(r"/issues/(\d+)$", url)
        num = int(m.group(1)) if m else 0
        store[key] = {"sha": sha, "workflow": wf, "run_id": run_id, "issue": num, "url": url,
                      "at": datetime.now().isoformat(timespec="minutes")}
        actions.append(f"opened {repo}#{num} ({wf} {short_sha})")
    return actions


def check_all(repos, say=print, dry=False):
    """Watch CI across all active loop repositories."""
    if not settings.loop().get("ci_watch", True):
        return []
    store = _load()
    before = json.dumps(store, sort_keys=True)
    all_actions = []
    for repo, cfg in repos.items():
        if settings.excluded(repo) is not None or settings.hidden(repo):
            continue
        all_actions.extend(check_repo(repo, cfg, store, say=say, dry=dry))
    if json.dumps(store, sort_keys=True) != before:
        _save(store, dry=dry)
    if all_actions:
        say("- ci watch: " + ", ".join(all_actions))
    return all_actions
