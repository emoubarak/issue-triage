#!/usr/bin/env python3
"""Standalone web UI for issue-triage (Agent Loop). Python standard library only.

    issue-triage serve [--host 127.0.0.1] [--port 8560] [--demo]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import config  # noqa: E402
from loop import retry_ticket, settings, status  # noqa: E402

WEB_DIR = ROOT / "web"
DEMO = False
_CACHE = {"data": None, "at": 0.0, "busy": False}
_LOCK = threading.Lock()
TTL = 45


def _demo_data():
    now = time.strftime("%Y-%m-%dT%H:%M")
    return {
        "demo": True,
        "repos": {
            "demo/web-shop": {
                "on": True, "reason": None, "locked": False, "mode": "pr-only", "base_branch": "develop",
                "ready_only": True, "max_open": 2, "test": True, "private": True, "candidates": 2,
                "tools": {"graphify": True, "ui_check": True, "browser_profile": "demo", "staging_url": ""},
            },
            "demo/cli-tools": {
                "on": True, "reason": None, "locked": False, "mode": "auto-merge", "base_branch": "",
                "ready_only": False, "max_open": 3, "test": True, "private": False, "candidates": 3,
                "tools": {"graphify": True, "ui_check": False, "browser_profile": "", "staging_url": ""},
            },
            "demo/mobile-app": {
                "on": True, "reason": None, "locked": False, "mode": "pr-only", "base_branch": "staging",
                "ready_only": True, "max_open": 1, "test": True, "private": True, "candidates": 1,
                "tools": {"graphify": False, "ui_check": True, "browser_profile": "", "staging_url": ""},
            },
            "demo/legacy-site": {
                "on": False, "reason": "off", "locked": False, "mode": "off", "base_branch": "",
                "ready_only": False, "max_open": 1, "test": False, "private": True, "candidates": 0,
                "tools": {"graphify": False, "ui_check": False, "browser_profile": "", "staging_url": ""},
            },
        },
        "prs": [
            {
                "repo": "demo/cli-tools", "n": 42, "title": "Stream child stdout so SIGTERM keeps logs (#41)",
                "url": "https://github.com/demo/cli-tools/pull/42", "fixes": 41, "ci": "ok",
                "model": "opencode-go/deepseek-v4.1-flash", "created": now,
                "review": {"verdict": "merge", "reviewer": "opencode-go/deepseek-v4.1-flash",
                           "summary": "Fixes SIGTERM output loss with bounded tail and overall timeout deadline.",
                           "action": "squash merged"},
            },
            {
                "repo": "demo/web-shop", "n": 108, "title": "Fix 390px horizontal overflow on checkout summary (#104)",
                "url": "https://github.com/demo/web-shop/pull/108", "fixes": 104, "ci": "ok",
                "model": "opencode-go/muse-ember-1.1#high", "created": now,
                "review": {"verdict": "human", "reviewer": "opencode-go/glm-5.4",
                           "summary": "Tests and mobile probe pass; held on pr-only branch develop for manual release.",
                           "action": "waiting for owner release (pr-only)"},
            },
        ],
        "loop": {
            "last_run": {"started": now, "running": True, "ended": None},
            "candidates": 6,
            "candidate_list": [
                "demo/cli-tools#45", "demo/cli-tools#46", "demo/cli-tools#47",
                "demo/web-shop#110", "demo/web-shop#112", "demo/mobile-app#31",
            ],
            "blocked": [
                {"key": "demo/mobile-app#29", "repo": "demo/mobile-app", "n": 29, "status": "rejected",
                 "reason": "proof: new test passes on base commit without the fix", "when": now,
                 "url": "https://github.com/demo/mobile-app/issues/29",
                 "auto_retries": 0, "retry_max": 3, "next_retry": now, "escalated": False},
            ],
            "pr_reviews": {},
            "week": {"rejected": 1, "merged": 4},
            "merged_total": 18,
            "recent_merged": [
                {"key": "demo/cli-tools#40", "repo": "demo/cli-tools", "n": 40, "pr_n": 41,
                 "url": "https://github.com/demo/cli-tools/pull/41",
                 "issue_url": "https://github.com/demo/cli-tools/issues/40",
                 "model": "opencode-go/deepseek-v4.1-flash", "review_model": "opencode-go/glm-5.4", "when": now},
                {"key": "demo/cli-tools#38", "repo": "demo/cli-tools", "n": 38, "pr_n": 39,
                 "url": "https://github.com/demo/cli-tools/pull/39",
                 "issue_url": "https://github.com/demo/cli-tools/issues/38",
                 "model": "local:local-model", "review_model": "opencode-go/deepseek-v4.1-flash", "when": now},
            ],
            "repos": 3,
            "fix_chain": "local:local-model, opencode-go/deepseek-v4.1-flash, opencode-go/muse-ember-1.1#high, openrouter/deepseek-flash-latest, agy:gemini-4-carbon-medium",
            "review_first_chain": "opencode-go/deepseek-v4.1-flash, openrouter/deepseek-flash-latest",
            "review_second_chain": "opencode-go/muse-ember-1.1#high, opencode-go/glm-5.4, agy:gemini-4-carbon-medium",
            "frontier_daily_limit": 0,
            "frontier_used_today": 4,
            "external_pr_review": "private",
            "external_prs": [
                {"repo": "demo/cli-tools", "number": 44, "author": "contributor",
                 "title": "Add --json flag to status subcommand",
                 "url": "https://github.com/demo/cli-tools/pull/44", "verdict": "safe",
                 "summary": "Clean stdlib-only addition with matching unit test; no security risk.",
                 "findings": [], "reviewed_at": now},
            ],
        },
    }


def _current_login():
    """The authenticated GitHub login (follows account renames), or '' when gh cannot tell."""
    try:
        r = subprocess.run(["gh", "api", "user", "-q", ".login"], capture_output=True, text=True, timeout=10)
        login = (r.stdout or "").strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""
    return login if login and re.fullmatch(r"[A-Za-z0-9-]+", login) else ""


CI_PENDING = {"PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED"}
CI_OK = {"SUCCESS", "NEUTRAL", "SKIPPED"}


def ci_state(rollup):
    """GitHub check rollup state: ok, failed, running, none (unknown when unreadable)."""
    if not isinstance(rollup, list):
        return "unknown"
    if not rollup:
        return "none"
    failed = running = False
    for c in rollup:
        if not isinstance(c, dict):
            continue
        status = str(c.get("status") or "").upper()
        conclusion = str(c.get("conclusion") or "").upper()
        state = str(c.get("state") or "").upper()
        if state in CI_PENDING or status in CI_PENDING:
            running = True
        elif conclusion:
            if conclusion not in CI_OK:
                failed = True
        elif state:
            if state not in CI_OK:
                failed = True
        elif status and status != "COMPLETED":
            running = True
    if failed:
        return "failed"
    if running:
        return "running"
    return "ok"


def _pr_ci(url):
    """GitHub CI state of one pull request, read live (not the local test replay)."""
    if not url:
        return "unknown"
    try:
        r = subprocess.run(["gh", "pr", "view", url, "--json", "statusCheckRollup"],
                           capture_output=True, text=True, timeout=15)
        if r.returncode != 0:
            return "unknown"
        data = json.loads(r.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return "unknown"
    return ci_state(data.get("statusCheckRollup") if isinstance(data, dict) else None)


def _fetch_open_prs(pr_reviews):
    """Best-effort list of open pull requests labelled by the loop via `gh search prs`."""
    label = settings.loop().get("label") or "agent-local"
    owners = list(config.load().get("github", {}).get("owners") or [])
    if me := _current_login():
        owners.append(me)
    owners = list(dict.fromkeys(o for o in owners if o))
    if not owners:
        return []
    owner_args = [arg for o in owners for arg in ("--owner", o)]
    try:
        r = subprocess.run(
            ["gh", "search", "prs", "--state=open", f"--label={label}",
             "--json", "repository,number,title,url,createdAt", "--limit", "30", *owner_args],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode != 0:
            return []
        rows = json.loads(r.stdout or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    urls = [row.get("url") or "" for row in rows]
    with ThreadPoolExecutor(max_workers=min(8, len(urls) or 1)) as pool:
        states = list(pool.map(_pr_ci, urls))
    out = []
    for row, ci in zip(rows, states):
        repo = (row.get("repository") or {}).get("nameWithOwner") or ""
        url = row.get("url") or ""
        rev = pr_reviews.get(url) or {}
        out.append({
            "repo": repo, "n": row.get("number"), "title": row.get("title") or "",
            "url": url, "created": row.get("createdAt") or "",
            "ci": ci,
            "model": rev.get("reviewer") or "",
            "review": rev if (rev.get("verdict") or rev.get("reviewer")) else None,
        })
    return out


def _collect_live():
    data = status.collect()
    pr_reviews = (data.get("loop") or {}).get("pr_reviews") or {}
    data["prs"] = _fetch_open_prs(pr_reviews)
    data["demo"] = False
    return data


def _refresh_bg():
    try:
        data = _collect_live()
        with _LOCK:
            _CACHE["data"] = data
            _CACHE["at"] = time.time()
    finally:
        with _LOCK:
            _CACHE["busy"] = False


def get_status(fresh=False):
    if DEMO:
        return _demo_data()
    with _LOCK:
        cached, at, busy = _CACHE["data"], _CACHE["at"], _CACHE["busy"]
    if not fresh and cached is not None:
        if time.time() - at > TTL and not busy:
            with _LOCK:
                _CACHE["busy"] = True
            threading.Thread(target=_refresh_bg, daemon=True).start()
        return cached
    data = _collect_live()
    with _LOCK:
        _CACHE["data"] = data
        _CACHE["at"] = time.time()
    return data


def _choices_path():
    raw = settings.loop().get("choices_file")
    if raw:
        return Path(os.path.expanduser(raw))
    return config.state_dir() / "choices.json"


def _mutate_choices(fn):
    p = _choices_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    ui = doc.setdefault("ui", {})
    loop = ui.setdefault("loop", {})
    fn(loop)
    if isinstance(doc.get("rev"), int) and not isinstance(doc.get("rev"), bool):
        doc["rev"] = doc["rev"] + 1
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(p)
    with _LOCK:
        _CACHE["at"] = 0.0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        raw = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or "0")
        if n <= 0 or n > 100_000:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        path, q = parsed.path, parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            return self._send(200, html, "text/html; charset=utf-8")
        if path in ("/fonts/Geist.woff2", "/fonts/GeistMono.woff2"):
            fp = WEB_DIR / path.lstrip("/")
            if fp.is_file():
                return self._send(200, fp.read_bytes(), "font/woff2")
            return self._json(404, {"error": "not found"})
        if path == "/api/status":
            try:
                return self._json(200, get_status(fresh=q.get("fresh") == ["1"]))
            except Exception as ex:
                return self._json(500, {"error": str(ex)})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        body = self._read_json()
        if DEMO:
            return self._json(200, {"ok": True, "demo": True})
        if path == "/api/repo":
            repo = str(body.get("repo") or "").strip()
            if "/" not in repo:
                return self._json(400, {"error": "invalid repo"})

            def update(loop):
                repos = loop.setdefault("repos", {})
                cur = repos.get(repo) if isinstance(repos.get(repo), dict) else {}
                mode = body.get("mode")
                if mode in ("auto-merge", "pr-only", "off"):
                    cur["mode"] = mode
                    on = [x for x in loop.get("on") or [] if x.lower() != repo.lower()]
                    off = [x for x in loop.get("off") or [] if x.lower() != repo.lower()]
                    if mode == "off":
                        off.append(repo)
                    else:
                        on.append(repo)
                    loop["on"], loop["off"] = on, off
                if "base_branch" in body:
                    cur["base_branch"] = str(body.get("base_branch") or "").strip()
                if "ready_only" in body:
                    cur["ready_only"] = bool(body["ready_only"])
                if "max_open" in body:
                    try:
                        cur["max_open"] = max(1, min(10, int(body["max_open"])))
                    except (TypeError, ValueError):
                        pass
                repos[repo] = cur

            _mutate_choices(update)
            return self._json(200, {"ok": True})

        if path == "/api/chains":
            def update(loop):
                for k in ("fix_chain", "review_first_chain", "review_second_chain",
                          "task_seo_chain", "task_seo_writer_chain", "task_video_chain", "task_backlinks_chain", "task_repair_chain"):
                    if k in body:
                        loop[k] = str(body[k] or "").strip()
                if "frontier_daily_limit" in body:
                    try:
                        loop["frontier_daily_limit"] = max(0, int(body["frontier_daily_limit"]))
                    except (TypeError, ValueError):
                        pass

            _mutate_choices(update)
            return self._json(200, {"ok": True})

        if path == "/api/retry":
            key = str(body.get("key") or "").strip()
            if "#" not in key:
                return self._json(400, {"error": "expected owner/repo#number"})
            removed = retry_ticket.reset_tickets([key])
            with _LOCK:
                _CACHE["at"] = 0.0
            return self._json(200, {"ok": True, "reset": removed})

        if path == "/api/external-review":
            subprocess.Popen(
                [sys.executable, str(ROOT / "loop" / "external.py")],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return self._json(200, {"ok": True, "started": True})

        return self._json(404, {"error": "not found"})


def main(argv=None):
    global DEMO
    ap = argparse.ArgumentParser(description="Standalone web UI for issue-triage")
    ap.add_argument("--host", default=os.environ.get("ISSUE_TRIAGE_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("ISSUE_TRIAGE_PORT", "8560")))
    ap.add_argument("--demo", action="store_true", help="Serve synthetic demo data without touching GitHub or config")
    args = ap.parse_args(argv)
    DEMO = args.demo
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"issue-triage UI on http://{args.host}:{args.port}/{' (demo)' if DEMO else ''}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
