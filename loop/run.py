#!/usr/bin/env python3
"""The fix loop. Entry: new or changed issues of the listed private repositories are triaged and estimated. Then one
ticket at a time: agent, checks, pull request; the review pass and the closing of already-done issues run between
tickets. Without the ISSUE_TRIAGE_ALLOW_* variables nothing is written to GitHub.

    run.py [--until 07:00] [--max 12]              one pass over the candidates, then a second one on transient errors
    run.py --continuous [--duration 6h] [--max-open 10]    for a timer: works until the time is up
"""
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import close  # noqa: E402
import config  # noqa: E402
import retry  # noqa: E402
import writes  # noqa: E402
from loop import chain, ci_watch, external, fix, review, settings, state, waiting  # noqa: E402

PAUSE_AFTER_FAILURE = 6 * 3600
CUTS_MAX = 6           # cuts per ticket and per day that count for nothing; beyond, a transient error
TRIED_AGAIN = ("error", "rejected", "changes", "abandoned", "ready")


class Cut(RuntimeError):
    pass


def command_output(command, timeout=60):
    """(exit code, last lines) of an optional gate command of the owner; 127 if it cannot run."""
    try:
        r = subprocess.run([os.path.expanduser(x) for x in command], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return 127, type(ex).__name__
    return r.returncode, (r.stdout + r.stderr).strip()[-300:]


def paused():
    """[loop] pause_command exits 0 while the owner has paused the loop. A command that cannot run also pauses."""
    command = settings.loop()["pause_command"]
    if not command:
        return ""
    code, out = command_output(command)
    return (out or "paused") if code in (0, 127) else ""


def not_ready():
    """[loop.gate] ready: exits 0 when the machine and the model can take a ticket."""
    command = settings.loop()["gate"]["ready"]
    if not command:
        return ""
    code, out = command_output(command)
    return "" if code == 0 else (out or "not ready")


def cut_reason():
    """[loop.gate] watch: exits non-zero when the running work must stop (the machine is wanted back)."""
    command = settings.loop()["gate"]["watch"]
    if command:
        code, out = command_output(command)
        if code:
            return out or "cut"
    return paused()


def triage_in_cloud():
    """The triage chain starts on a cloud model: triage does not wait for the local GPU."""
    first = chain.triage_chain()[:1]
    return chain.has_frontier(first)


def busy():
    """[loop] busy_lock: a lock file another job holds while the loop must wait."""
    name = settings.loop()["busy_lock"]
    if not name:
        return False
    try:
        with open(config.path(name), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


class Report:
    """One file a day (runs_dir/loop-<date>.md), one section per run, written only when something happens."""

    def __init__(self, title):
        self.title, self.start, self.written, self.lines = title, datetime.now(), set(), []

    def say(self, line):
        config.runs_dir().mkdir(parents=True, exist_ok=True)
        out = config.runs_dir() / f"loop-{date.today()}.md"
        with open(out, "a") as f:
            if out.name not in self.written:
                f.write(("" if out.stat().st_size else f"# Fix loop, {date.today()}\n")
                        + f"\n## Run of {self.start:%d/%m %H:%M} ({self.title})\n\n")
                self.written.add(out.name)
            f.write(line + "\n")
        self.lines.append(line)
        print(line, flush=True)


def entry(repos, everything, say, deadline, gate):
    """Triage and estimate the open issues that are new or changed since their last triage."""
    try:
        if settings.discover(say):
            repos.update(settings.repositories())
    except Exception as ex:      # noqa: BLE001  discovery never stops the known repositories
        say(f"- discovery failed: {type(ex).__name__} {str(ex)[:150]}")
    seen, today = state.last_triages(), date.today().isoformat()

    def settled(record):
        status = (record or {}).get("status", "")
        return status in state.DONE or status in ("changes", "abandoned") or state.to_rework(record) \
            or status.startswith("handled")

    chosen, dirs = {}, {}
    for repo, cfg in repos.items():
        if settings.outside(repo):
            continue
        dirs[repo] = settings.clone_of(repo, cfg)
        try:
            issues = json.loads(retry.sh(["gh", "issue", "list", "--repo", repo, "--state", "open", "--limit", "500",
                                          "--json", "number,updatedAt"], check=True) or "[]")
        except (RuntimeError, ValueError) as ex:
            say(f"- entry: issues of {repo} unreadable ({str(ex)[:150]})")
            continue
        for i in issues:
            if settled(everything.get(f"{repo}#{i['number']}")):
                continue
            if datetime.fromisoformat(i["updatedAt"].replace("Z", "+00:00")).timestamp() > \
                    seen.get((repo, i["number"]), 0) + 5:
                chosen.setdefault(repo, set()).add(i["number"])
    waiting = config.runs_dir() / "entry-waiting.json"      # triaged by an entry that was cut: taken again
    for key in settings.read_json(waiting, []):
        repo, _, n = key.rpartition("#")
        if repo in dirs and not settled(everything.get(key)):
            chosen.setdefault(repo, set()).add(int(n))
    if not chosen:
        print("entry: no new or changed issue", flush=True)
        return
    names = [f"{r}#{n}" for r, ns in chosen.items() for n in sorted(ns)]
    config.runs_dir().mkdir(parents=True, exist_ok=True)
    waiting.write_text(json.dumps(names))
    say(f"- entry: {len(names)} new or changed issue(s) to triage and estimate: {', '.join(names)}")
    env = {**os.environ, "ISSUE_TRIAGE_CLONES": json.dumps(dirs)}

    def launch(args):
        process = subprocess.Popen([sys.executable, *args], env=env, start_new_session=True)
        while process.poll() is None:
            why = gate() or ("time is up" if time.time() > deadline else "")
            if why:
                os.killpg(process.pid, 9)
                process.wait()
                raise Cut(why)
            time.sleep(1)
        return process.returncode

    for repo, ns in chosen.items():
        launch([str(HERE.parent / "triage.py"), "--repo", repo, "--dir", dirs[repo], *map(str, sorted(ns))])
    out = f"effort-{today}-entry-{datetime.now():%H%M%S}.jsonl"
    if launch([str(HERE.parent / "estimate.py"), today, "--only", *names, "--out", out]):
        say("  - estimate failed: these issues are taken again at the next entry")
        return
    done = []
    try:
        done = [json.loads(x) for x in (config.runs_dir() / out).read_text().splitlines() if x.strip()]
    except (OSError, ValueError):
        pass
    read = {f"{e.get('repo')}#{e.get('n')}" for e in done if "agent_ready" in e}
    waiting.write_text(json.dumps([x for x in names if x not in read]))
    ready = [f"{e['repo']}#{e['n']}" for e in done if e.get("agent_ready")]
    say(f"  - {len(done)} estimated, {len(ready)} for the agent{': ' + ', '.join(ready) if ready else ''}")


def close_done(repos, say, dry):
    """Issues whose latest triage says closable, in the loop's repositories (ISSUE_TRIAGE_ALLOW_CLOSE)."""
    if dry or not writes.allowed("close"):
        return []
    everything = state.load()
    skip = {k for k, v in everything.items() if v.get("status") in state.DONE | {"changes"}}
    closed = close.close_all(config.runs_dir(), lambda m: say(f"- {m}"),
                             repos=[r for r in repos if not settings.outside(r)], skip=skip)
    for key in closed:
        state.save(key, {"status": "closed_triage", "closed_at": datetime.now().isoformat(timespec="minutes")})
    return closed


def open_count(repos):
    """Open pull requests of the loop waiting for review (go-labelled and deferred ones aside); None if GitHub does not answer."""
    total = 0
    for repo in repos:
        if settings.hidden(repo) or repo.lower() in settings.never():
            continue
        try:
            total += len(review.waiting_prs(review.open_prs(repo)))
        except (RuntimeError, ValueError):
            return None
    return total


def error_schedule(record, prev, today, continuous):
    """days and, in continuous mode, `after`. Cut (machine taken back, model not ready): nothing counts. Persistent: the
    next day. Transient: one hour, then the next day if it comes back the same day."""
    was_error = bool(prev) and prev.get("status") == "error"
    before = prev.get("days", 1) if was_error else 0
    cuts = (prev or {}).get("cuts") if (prev or {}).get("cuts_on") == today else 0
    if record.get("unavailable") and int(cuts or 0) < CUTS_MAX:
        record.update(days=before, after=0, cuts=int(cuts or 0) + 1, cuts_on=today)
        for k in ("when", "transient_today"):
            if was_error and prev.get(k) is not None:
                record[k] = prev[k]
        return record
    record.pop("unavailable", None)
    same_day = was_error and str(prev.get("when", "")).startswith(today)
    record["days"] = before + (0 if same_day and before else 1)
    if continuous:
        done = int(prev.get("transient_today") or 0) if same_day else 0
        if record.get("transient") and done < 1:
            record["after"], record["transient_today"] = time.time() + 3600, done + 1
        else:
            record["after"] = datetime.combine(date.today() + timedelta(1), datetime.min.time()).timestamp()
    return record


def summary_line(key, title, r):
    line = f"- {key} {title[:70]}: **{'cut' if r.get('unavailable') else r['status']}**"
    if r.get("duration_min") is not None:
        line += f" ({r['duration_min']} min" + (f", agent {r['minutes']} min: {', then '.join(r.get('models') or [])}"
                                               if r.get("minutes") else "") + ")"
    if r.get("unavailable"):
        return line + f": {r['unavailable'][:200]}\n  - taken again when the model is back (nothing counted)"
    if r["status"] == "error":
        left = settings.loop()["error_days"] - r["days"]
        line += (f" ({'transient' if r.get('transient') else 'persistent'}, step {r.get('step', '?')}"
                 f"{', agent diff kept' if r.get('agent') else ''}): {r.get('detail', '')[:200]}"
                 f"\n  - {'tried again later' if left > 0 else 'given up: read it'}")
    line += f" {r.get('pr') or r.get('patch') or ''}" + "".join("\n  - " + x.replace("\n", "\n    ")
                                                            for x in r.get("reasons", []))
    for extra in ("red_base",):
        if r.get(extra):
            line += f"\n  - {r[extra]}"
    if r.get("chances") and r.get("first"):
        line += "\n  - second attempt; refused before: " + "; ".join(r["first"]).replace("\n", " ")[:400]
    return line


def reconcile_blocked(repos, say, dry=False):
    """Automatically retire blocked tickets whose repo is archived/read-only or whose GitHub issue is already closed,
    and update needs_go/pr tickets whose pull request was already merged or closed on GitHub."""
    everything = state.load()
    by_repo = {}
    retired = []
    for key, rec in everything.items():
        if not isinstance(rec, dict) or "#" not in key:
            continue
        st = rec.get("status")
        if st in ("needs_go", "pr") and rec.get("pr"):
            try:
                info = json.loads(retry.sh(["gh", "pr", "view", str(rec["pr"]), "--json", "state"], check=True) or "{}")
            except (RuntimeError, ValueError, OSError):
                continue
            pr_st = str(info.get("state") or "").upper()
            if pr_st == "MERGED":
                state.save(key, {**rec, "status": "merged",
                                 "reconciled_at": datetime.now().isoformat(timespec="minutes")}, dry)
                repo_k, _, num_k = key.rpartition("#")
                if not dry and num_k.isdigit():
                    if settings.loop().get("status_labels", False):
                        try:
                            writes.issue_labels(repo_k, int(num_k), remove=("agent-wip", "agent-blocked"))
                        except Exception:
                            pass
                    if rec.get("code_repo") and rec["code_repo"] != repo_k and writes.allowed("close"):
                        try:
                            writes.issue_close(repo_k, int(num_k), True)
                        except Exception:
                            pass
                retired.append(f"{key} (pr merged)")
            elif pr_st == "CLOSED":
                state.save(key, {**rec, "status": "pr_closed",
                                 "reconciled_at": datetime.now().isoformat(timespec="minutes")}, dry)
                retired.append(f"{key} (pr closed)")
            continue
        if st not in ("rejected", "abandoned", "error"):
            continue
        detail = str(rec.get("detail") or "").lower()
        if st == "error" and "archived" in detail and "read-only" in detail:
            state.save(key, {**rec, "status": "archived_repo",
                             "retired_at": datetime.now().isoformat(timespec="minutes")}, dry)
            retired.append(f"{key} (archived repo)")
            continue
        repo, _, num = key.rpartition("#")
        if repo in repos and num.isdigit():
            by_repo.setdefault(repo, []).append((key, int(num), rec))
    for repo, items in by_repo.items():
        try:
            raw = retry.sh(["gh", "issue", "list", "--repo", repo, "--state", "open",
                            "--limit", "200", "--json", "number,createdAt,title"], check=True)
            open_map = {int(x["number"]): x for x in json.loads(raw or "[]") if "number" in x}
        except (RuntimeError, ValueError, OSError):
            continue
        truncated = len(open_map) >= 200
        for key, num, rec in items:
            info = open_map.get(num)
            if info is None and truncated:
                try:
                    fetched = json.loads(retry.sh(["gh", "issue", "view", str(num), "--repo", repo,
                                                   "--json", "state,createdAt,title"], check=True) or "{}")
                    if fetched.get("state") == "OPEN":
                        info = fetched
                except (RuntimeError, ValueError, OSError):
                    continue
            if info is not None:
                created_at = str(info.get("createdAt") or "")
                recorded_created = str(rec.get("issue_created_at") or "")
                replaced = bool(recorded_created and created_at and recorded_created != created_at)
                if not replaced and created_at and (rec.get("when") or rec.get("abandoned_at")):
                    try:
                        created_ts = datetime.fromisoformat(created_at.replace("Z", "+00:00")).timestamp()
                        when_ts = datetime.fromisoformat(str(rec.get("when") or rec.get("abandoned_at"))).timestamp()
                        replaced = created_ts > when_ts + 60
                    except ValueError:
                        replaced = False
                if replaced:
                    if not dry:
                        with state.locked("loop-state.json.lock"):
                            cur = state.load()
                            cur.pop(key, None)
                            state.write_json(state.path(), cur)
                    retired.append(f"{key} (issue replaced)")
                elif _retries_exhausted(rec) and not dry:
                    _escalate_blocked(repo, num, rec, dry)
                    state.save(key, rec)
                continue
            state.save(key, {**rec, "status": "already_closed",
                             "retired_at": datetime.now().isoformat(timespec="minutes")}, dry)
            if not dry and settings.loop().get("status_labels", False):
                try:
                    writes.issue_labels(repo, num, remove=("agent-blocked", "agent-wip"))
                except Exception:
                    pass
            retired.append(f"{key} (closed)")
    if retired:
        say(f"- blocked reconciled: {', '.join(retired)}")
    return retired


def _retries_exhausted(r):
    """A final failure with no automatic retry left, not handed over yet."""
    max_cycles = int(settings.loop().get("retry_max_cycles") or 0)
    status = r.get("status")
    final = (status == "rejected" or status == "abandoned" and bool(r.get("abandon_final"))
             or status == "error" and int(r.get("days") or 1) >= int(settings.loop().get("error_days") or 3))
    return final and not r.get("escalated") and 0 < max_cycles <= int(r.get("auto_retries") or 0)


def _escalate_blocked(repo, n, r, dry):
    """After exhausting automatic retry cycles, tag needs-human and post one concise handoff comment."""
    r["escalated"] = True
    if dry:
        return
    if settings.loop().get("status_labels", False):
        try:
            writes.issue_labels(repo, n, add=("needs-human", "agent-blocked"), remove=("agent-wip",))
        except Exception:
            pass
    if writes.allowed("comment"):
        reason = str((r.get("reasons") or [r.get("detail") or r.get("abandon") or "no detail"])[0]).strip()[:500]
        body = (f"The automated fix loop exhausted its automatic retries ({r.get('auto_retries', 0)} cycles) "
                f"and is handing this issue over (`needs-human`).\n\nLast failure: {reason}")
        try:
            writes.issue_comment(repo, n, body)
        except Exception:
            pass


def handle(repos, e, o, report, continuous, skip_local=False):
    """One ticket, recorded. Returns (record, previous record)."""
    key = f"{e['repo']}#{e['n']}"
    prev = state.load().get(key)
    was_auto_retry = state.is_auto_retry(prev)
    began, checked, checked_cloud = time.time(), [0.0, ""], [0.0, ""]

    def gate():
        if time.time() - checked[0] > 5:
            checked[:] = [time.time(), cut_reason()]
        return checked[1]

    def cloud_gate():
        if time.time() - checked_cloud[0] > 5:
            checked_cloud[:] = [time.time(), paused()]
        return checked_cloud[1]

    r = fix.ticket(repos, e, o.dry, prev if prev and prev.get("status") in TRIED_AGAIN else None,
                   merge_docs=not continuous, gate=gate, skip_local=skip_local, cloud_gate=cloud_gate)
    r["duration_min"] = round((time.time() - began) / 60, 1)
    r["when"] = datetime.now().isoformat(timespec="minutes")
    r.pop("new_run", None)
    if r["status"] == "error":
        detail_low = str(r.get("detail") or "").lower()
        if "archived" in detail_low and "read-only" in detail_low:
            r["status"] = "archived_repo"
        else:
            error_schedule(r, prev, date.today().isoformat(), continuous)
    # The count outlives the record: a retry that opens a pull request, refused later, must not start again from zero.
    cycles = int((prev or {}).get("auto_retries") or 0) + int(was_auto_retry and not r.get("unavailable"))
    if cycles:
        r["auto_retries"] = cycles
    if (prev or {}).get("escalated"):
        r["escalated"] = True
    if _retries_exhausted(r):
        _escalate_blocked(e["repo"], e["n"], r, o.dry)
    state.save(key, r, o.dry)
    report.say(summary_line(key, e["title"], r))
    return r, prev


def follow_up(r, prev, report, dry):
    """What happens to the open pull request when the asked rework cannot happen. True: review again now."""
    url = (prev or {}).get("pr") or r.get("pr")
    if dry or not state.to_rework(prev) or not url:
        return False
    if r["status"] == "already_closed":
        try:
            review.close_orphan(url, "the issue was closed while changes were awaited")
        except Exception as ex:      # noqa: BLE001
            report.say(f"  - {url}: not closed ({str(ex)[:150]})")
        return False
    if r["status"] == "rejected" or r["status"] == "error" and r.get("days", 1) >= settings.loop()["error_days"]:
        review.escalate(url, f"the agent's second attempt after the first review: {r['status']}, "
                        + "; ".join(r.get("reasons") or [r.get("detail") or ""])[:800])
        report.say(f"  - {url}: to the final review")
        return True
    return False


def write_summary(text):
    name = os.path.expandvars(settings.loop()["summary_file"])
    if name and "$" not in name:
        try:
            config.path(name).write_text(text + "\n")
        except OSError:
            pass


def _alert_and_repair(reason, dry=False):
    """Send a Telegram alert and optionally launch the configured headless repair command on anomaly."""
    if dry:
        return
    report_path = config.runs_dir() / f"loop-{date.today()}.md"
    msg = f"[issue-triage] Loop anomaly: {reason}\nLog: {report_path}"
    try:
        from loop import external
        external.notify_telegram(msg)
    except Exception:
        pass
    cmd = settings.loop().get("repair_command") or []
    if isinstance(cmd, str):
        cmd = [cmd]
    if cmd:
        argv = [os.path.expanduser(str(x)) for x in cmd]
        prompt = (f"The automated issue-triage fix loop stopped due to an anomaly: {reason}.\n"
                  f"Inspect {report_path} and recent attempt reports under {config.runs_dir() / 'attempts'}, "
                  f"fix the root cause in {Path(__file__).resolve().parent.parent}, run unit tests, commit & push, "
                  f"remove {config.runs_dir() / 'loop-stopped.json'} if safe, and restart the loop service.")
        try:
            subprocess.Popen(
                [*argv, str(Path(__file__).resolve().parent.parent), prompt, "Repair: issue-triage loop"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass


def _git_head():
    root = Path(__file__).resolve().parent.parent
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _can_reload():
    root = Path(__file__).resolve().parent.parent
    try:
        r = subprocess.run([sys.executable, "-c", "import loop.run"], cwd=str(root),
                           capture_output=True, text=True, timeout=15)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _reload_argv(argv, remaining_s):
    """Copy argv replacing/appending --duration with the remaining minutes (minimum 5m)."""
    dur = f"{max(5, int(remaining_s // 60))}m"
    out, i, replaced = [], 0, False
    while i < len(argv):
        tok = argv[i]
        if tok == "--duration" and i + 1 < len(argv):
            out.extend(["--duration", dur])
            i += 2
            replaced = True
        elif tok.startswith("--duration="):
            out.append(f"--duration={dur}")
            i += 1
            replaced = True
        else:
            out.append(tok)
            i += 1
    if not replaced:
        out.extend(["--duration", dur])
    return out


def continuous(repos, o, refresh_repos=None):
    """Exit 0: nothing to do, ceiling reached, time up, rejections. 1: real failure (3 persistent errors), then no run
    for six hours. Returns ('reload', remaining_s) when the engine commit changed and can safely re-exec."""
    began, end = time.time(), time.time() + o.duration
    start_head = _git_head()
    stop_file = config.runs_dir() / "loop-stopped.json"
    stopped = settings.read_json(stop_file, {})
    if float(stopped.get("until") or 0) > time.time():
        print(f"Stopped after a failure until {datetime.fromtimestamp(stopped['until']):%H:%M}: "
              f"{stopped.get('reason', '')} (remove {stop_file} to resume now)")
        return 0
    report = Report(f"continuous until {datetime.fromtimestamp(end):%H:%M}, ceiling {o.max_open} open")
    counts = {}
    last_entry, last_review, last_close = 0.0, None, 0.0
    transient_row, persistent, rapid_empty, told_ceiling, code = 0, 0, 0, False, 0

    def left():
        return max(0.0, end - time.time())

    def sleep(seconds):
        until = time.time() + min(seconds, left())
        while time.time() < until and not paused():
            time.sleep(min(60, max(1, until - time.time())))

    def next_entry():
        return max(60, last_entry + o.entry_every * 60 - time.time())

    while left() > 0:
        if why := paused():
            print(f"stop: {why}", flush=True)
            break
        if refresh_repos is not None:
            try:
                fresh = refresh_repos()
                if isinstance(fresh, dict):
                    repos.clear()
                    repos.update(fresh)
            except Exception as ex:      # noqa: BLE001  keep last known repo list on transient error
                print(f"repository refresh failed: {ex!r}", flush=True)
        cur_head = _git_head() if start_head else ""
        if cur_head and cur_head != start_head and left() >= 300:
            if _can_reload():
                report.say(f"- {datetime.now():%H:%M} code updated ({start_head[:7]} -> {cur_head[:7]}): reloading")
                return ("reload", left())
            report.say(f"- {datetime.now():%H:%M} code updated ({start_head[:7]} -> {cur_head[:7]}) but import check failed: staying on running code")
            start_head = cur_head
        if not o.no_entry and time.time() - last_entry >= o.entry_every * 60:
            cloud = triage_in_cloud()
            if why := "" if cloud else ("busy lock held" if busy() else "") or not_ready():
                print(f"entry deferred ({why}); continuing with ready candidates", flush=True)
            else:
                try:
                    entry(repos, state.load(), report.say, end, paused if cloud else cut_reason)
                    last_entry = time.time()
                except Cut as ex:
                    print(f"entry cut: {ex}", flush=True)
                    sleep(o.gap or 60)
                    continue
        if not o.no_review and (last_review is None or time.time() - last_review >= 600):
            try:
                review.review_all(repos, report.say, o.dry, stop=lambda: paused() or ("time is up" if not left() else ""))
            except Exception as ex:      # noqa: BLE001  the review never stops the loop
                print(f"review pass failed: {ex!r}", flush=True)
            try:
                external.review_all(repos, dry=o.dry, say=report.say)
            except Exception as ex:      # noqa: BLE001
                print(f"external PR review pass failed: {ex!r}", flush=True)
            last_review = time.time()
        if time.time() - last_close >= 600:
            try:
                close_done(repos, report.say, o.dry)
            except Exception as ex:      # noqa: BLE001
                print(f"closing pass failed: {ex!r}", flush=True)
            try:
                reconcile_blocked(repos, report.say, o.dry)
            except Exception as ex:      # noqa: BLE001
                print(f"blocked reconciliation failed: {ex!r}", flush=True)
            try:
                waiting.notify(repos, report.say, o.dry)
            except Exception as ex:      # noqa: BLE001
                print(f"waiting tickets alert failed: {ex!r}", flush=True)
            try:
                ci_watch.check_all(repos, report.say, o.dry)
            except Exception as ex:      # noqa: BLE001
                print(f"ci watch pass failed: {ex!r}", flush=True)
            last_close = time.time()
        opened = open_count(repos)
        if opened is None:
            print("GitHub does not answer: open pull requests unknown, waiting", flush=True)
            sleep(600)
            continue
        everything = state.load()
        chosen = state.candidates(everything, repos)

        def rework(e):
            return state.to_rework(everything.get(f"{e['repo']}#{e['n']}"))

        if opened >= o.max_open:
            chosen = [e for e in chosen if rework(e)]       # reworking an open one adds none
            if not chosen:
                if not told_ceiling:
                    report.say(f"- {datetime.now():%H:%M} ceiling: {opened} pull requests of the loop are open "
                               f"(>= {o.max_open}), no new ticket until there are fewer")
                    told_ceiling = True
                sleep(min(600, next_entry()))
                continue
        else:
            told_ceiling = False
        def under_repo_cap(e):
            if rework(e):
                return True
            target = e.get("code_repo") or e["repo"]
            cap = settings.repo_max_open(target, repos.get(target))
            if not cap:
                return True
            try:
                return len(review.waiting_prs(review.open_prs(target), ignore_go=False)) < cap
            except (RuntimeError, ValueError):
                return False

        chosen = [e for e in chosen if under_repo_cap(e)]
        chosen.sort(key=lambda e: (not (everything.get(f"{e['repo']}#{e['n']}") or {}).get("unavailable"), not rework(e)))
        if not chosen:
            wait_s = 60 if busy() else next_entry()
            print(f"{datetime.now():%H:%M} no candidate: next check in {max(1, round(wait_s / 60))} min", flush=True)
            sleep(wait_s)
            continue
        next_entries = chain.select_fix_entries(chosen[0].get("code_repo") or chosen[0]["repo"],
                                                difficulty=chosen[0].get("difficulty", 1))
        local_busy = ("busy lock held" if busy() else "") or not_ready()
        skip_local = False
        if local_busy:
            if chain.has_frontier(next_entries) and chain.frontier_allowed():
                skip_local = True
                print(f"local GPU busy ({local_busy}): falling back to next model in fix_chain", flush=True)
            else:
                print(f"not ready: {local_busy}", flush=True)
                sleep(60)
                continue
        r, prev = (handle(repos, chosen[0], o, report, True, skip_local=True)
                   if skip_local else handle(repos, chosen[0], o, report, True))
        if r["status"] == "pr" or follow_up(r, prev, report, o.dry):
            last_review = None
        kind = "cut" if r.get("unavailable") else r["status"]
        counts[kind] = counts.get(kind, 0) + 1
        if o.dry:
            break           # nothing is recorded in a dry run: the same ticket would come back
        if r.get("unavailable"):
            sleep(max(o.gap, 60))
            continue
        if r["status"] == "rejected" and (r.get("reasons") == ["no change"]) and float(r.get("duration_min") or 99) < 2.0:
            rapid_empty += 1
            if rapid_empty >= 3:
                reason = "3 consecutive rapid no-change rejections (< 2 min)"
                report.say(f"- {datetime.now():%H:%M} stopped: {reason}, alerting & auto-repairing")
                stop_file.write_text(json.dumps({"until": time.time() + PAUSE_AFTER_FAILURE, "reason": reason}))
                _alert_and_repair(reason, dry=o.dry)
                code = 1
                break
        else:
            rapid_empty = 0
        if r["status"] == "error" and r.get("transient"):
            transient_row += 1
            if transient_row >= 3 and not retry.services_ready(min(600, left())):
                report.say(f"- {datetime.now():%H:%M} {transient_row} transient errors in a row and a silent service: "
                           "30 min pause")
                sleep(1800)
                transient_row = 0
        else:
            transient_row = 0
            if r["status"] == "error":
                persistent += 1
                if persistent >= 3:
                    reason = "3 persistent errors in one run"
                    report.say(f"- {datetime.now():%H:%M} stopped: 3 persistent errors, to be read")
                    stop_file.write_text(json.dumps({"until": time.time() + PAUSE_AFTER_FAILURE,
                                                     "reason": reason}))
                    _alert_and_repair(reason, dry=o.dry)
                    code = 1
                    break
        sleep(o.gap)
    done = ", ".join(f"{v} {k}" for k, v in counts.items()) or "nothing to do"
    if report.lines:
        report.say(f"- end at {datetime.now():%H:%M} ({round((time.time() - began) / 60)} min): {done}")
    text = f"{done} in {round((time.time() - began) / 60)} min. Report: {config.runs_dir() / f'loop-{date.today()}.md'}"
    if code:
        text = "Stopped: 3 persistent errors in one run, no run for 6 h. " + text
    write_summary(text)
    print(text, flush=True)
    return code


def one_pass(repos, o):
    """One pass until --until or --max pull requests, then a second pass on transient errors."""
    end = datetime.combine(date.today(), datetime.strptime(o.until, "%H:%M").time())
    if end < datetime.now():
        end += timedelta(1)
    report = Report(f"--max {o.max}, until {o.until}{', dry run' if o.dry else ''}")
    began, opened, errors, row, persistent = time.time(), 0, [], 0, 0

    def more():
        return opened < o.max and datetime.now() < end

    def ready():
        """Waits for the gate until the end of the pass."""
        while why := not_ready() or ("busy lock held" if busy() else ""):
            if datetime.now() >= end:
                report.say(f"- stopped: not ready until {o.until} ({why})")
                return False
            time.sleep(60)
        return not paused()

    cloud = not o.no_entry and triage_in_cloud()
    if not o.no_entry and (cloud or ready()):
        try:
            entry(repos, state.load(), report.say, end.timestamp(), paused if cloud else cut_reason)
        except Cut as ex:
            report.say(f"- entry cut: {ex}")
    counts = {}
    chosen = state.candidates(state.load(), repos, counts)
    report.say(f"- {counts.pop('candidates', len(chosen))} candidate(s)"
               + ("; left out: " + ", ".join(f"{v} {k}" for k, v in counts.items()) if counts else ""))
    for e in chosen:
        if not more() or not ready():
            break
        r, prev = handle(repos, e, o, report, False)
        follow_up(r, prev, report, o.dry)
        opened += r["status"] in ("pr", "merged_doc")
        if r["status"] == "error" and r.get("transient"):
            errors.append(e)
            row += 1
            if row >= 3 or not retry.services_ready(600):
                report.say(f"- pass stopped: {row} transient error(s) in a row or a silent service")
                break
        else:
            row = 0
            if r["status"] == "error":
                persistent += 1
                if persistent >= 3:
                    report.say("- stopped: 3 persistent errors, read them before the next run")
                    errors = []
                    break
    if errors and not o.dry and more():
        time.sleep(max(0, min(900, (end - datetime.now()).total_seconds() - 1800)))
        if more() and retry.services_ready(900):
            report.say(f"\n### Second pass ({len(errors)} transient error(s))\n")
            for e in errors:
                if not more() or not ready():
                    break
                r, _ = handle(repos, e, o, report, False)
                opened += r["status"] in ("pr", "merged_doc")
    close_done(repos, report.say, o.dry)
    report.say(f"- end at {datetime.now():%H:%M} ({round((time.time() - began) / 60)} min): {opened} pull request(s)")
    write_summary(f"{opened} pull request(s)")
    return 0


def duration(text):
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m?)?", text.strip())
    if not m or not any(m.groups()):
        raise argparse.ArgumentTypeError(f"unreadable duration: {text} (e.g. 7h30, 90m)")
    return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60


def main(argv=None):
    a = argparse.ArgumentParser(description="Fix the issues within the agent's reach, one pull request each.")
    a.add_argument("--continuous", action="store_true")
    a.add_argument("--duration", type=duration, default=duration("6h"))
    a.add_argument("--max-open", type=int, default=10, help="continuous: open pull requests above which it waits")
    a.add_argument("--entry-every", type=int, default=60, help="continuous: minutes between two entries")
    a.add_argument("--gap", type=int, default=45, help="continuous: seconds between two tickets")
    a.add_argument("--max", type=int, default=12, help="one pass: pull requests opened at most")
    a.add_argument("--until", default="07:00", help="one pass: stop at this time")
    a.add_argument("--dry", action="store_true", help="no push, no pull request, state not written")
    a.add_argument("--no-entry", action="store_true", help="do not triage new or changed issues first")
    a.add_argument("--no-review", action="store_true")
    o = a.parse_args(argv)
    config.runs_dir().mkdir(parents=True, exist_ok=True)
    reload_left = None
    with open(config.runs_dir() / "loop.lock", "a") as lock:      # also what the state migration checks
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another run of the loop is in progress")
            return 0
        repos = settings.repositories()
        if not repos and not o.continuous:
            print(f"no private repository listed in {settings.files()[0]}")
            return 0
        if not o.continuous:
            return one_pass(repos, o)
        try:
            res = continuous(repos, o, refresh_repos=settings.repositories)
        except Exception as ex:
            (config.runs_dir() / "loop-stopped.json").write_text(
                json.dumps({"until": time.time() + PAUSE_AFTER_FAILURE, "reason": f"crash: {ex!r}"[:300]}))
            raise
        if isinstance(res, tuple) and res[0] == "reload":
            reload_left = res[1]
        else:
            return res
    if reload_left is not None:
        new_argv = _reload_argv(sys.argv[1:] if argv is None else list(argv), reload_left)
        os.execv(sys.executable, [sys.executable, sys.argv[0], *new_argv])


if __name__ == "__main__":
    sys.exit(main() or 0)
