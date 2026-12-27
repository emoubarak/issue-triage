#!/usr/bin/env python3
"""Run the whole pipeline offline on a synthetic repository and print the review queue.

    python3 tests/demo.py
GitHub is a fake `gh` on PATH and the model is a small local HTTP server with canned answers. git, the dossiers, the
HTTP calls and the reports are real. The verdicts show the output format, not what a model would say.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "acme/shop"
ISSUES = {
    1: ("Add `format_price` helper", "Prices need two decimals. Add `format_price` in `shop.py`."),
    2: ("Export orders to CSV", "Add `export_orders` writing one line per order, with a header."),
    3: ("Validate the `quantity` field", "Reject a negative `quantity`, and add a test."),
}

FAKE_GH = '''#!/usr/bin/env python3
import json, sys
ISSUES = json.loads(%r)
args = sys.argv[1:]
def issue(n):
    title, body = ISSUES[n]
    return {"number": int(n), "title": title, "body": body, "comments": [], "labels": [], "state": "OPEN",
            "createdAt": "2020-01-01T00:00:00Z", "updatedAt": "2020-01-01T00:00:00Z"}
if args[:2] == ["issue", "view"]:
    print(json.dumps(issue(args[2])))
elif args[:2] == ["issue", "list"]:
    print(json.dumps([{"number": int(n), "updatedAt": "2020-01-01T00:00:00Z"} for n in ISSUES]))
elif args[:2] == ["pr", "list"]:
    print("[]")
elif args[:2] == ["search", "issues"]:
    closed = "--state" in args and args[args.index("--state") + 1] == "closed"
    print(json.dumps([] if closed else [
        {**issue(n), "state": "open", "closedAt": "0001-01-01T00:00:00Z", "repository": {"nameWithOwner": "acme/shop"},
         "url": "https://github.com/acme/shop/issues/" + n} for n in ISSUES]))
elif args[:2] != ["api", "rate_limit"]:
    sys.exit("unexpected gh call: " + " ".join(args))
'''


def answer(system, user):
    """Canned model: issue 1 is closed by both passes, issue 3 is disputed, issue 2 is not started."""
    title = user.split("\n", 1)[0]
    if system.startswith("A first auditor"):
        keep = "quantity" in title
        return {"keep": keep, "reason": "No test covers the negative case." if keep else "Nothing is missing."}
    if system.startswith("You estimate"):
        return {"difficulty": 2, "estimated_lines": 15, "files": ["shop.py"], "test": "", "test_to_write": True,
                "blockers": [], "agent_ready": True, "instructions": "Write export_orders with a test."}
    if "#1:" in title:
        return {"verdict": "done", "close_score": 95, "reason": "format_price exists in shop.py.",
                "evidence": ["shop.py:1"], "remaining": ""}
    if "#3:" in title:
        return {"verdict": "done", "close_score": 85, "reason": "Negative quantities are rejected.",
                "evidence": ["shop.py:5"], "remaining": ""}
    return {"verdict": "not_started", "close_score": 0, "reason": "No export code.", "evidence": [],
            "remaining": "The export and its header."}


class Model(BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        system, user = (m["content"] for m in body["messages"])
        Model.seen.append((system, user))
        data = json.dumps({"model": "canned", "usage": {},
                           "choices": [{"finish_reason": "stop",
                                        "message": {"content": json.dumps(answer(system, user))}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=demo", "-c", "user.email=demo@example.com", "-c", "commit.gpgsign=false",
                    "-C", str(cwd), *args], check=True, capture_output=True)


def setup(tmp):
    """Synthetic repository with a clone, fake gh and configuration. Returns (environment, model server)."""
    origin, clone, bin_dir = tmp / "origin", tmp / "src" / "acme" / "shop", tmp / "bin"
    origin.mkdir()
    bin_dir.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "shop.py").write_text('def format_price(x):\n    return f"{x:.2f}"\n')
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "Add price formatting (#1)")
    (origin / "shop.py").write_text((origin / "shop.py").read_text() +
                                    "\ndef check(quantity):\n    if quantity < 0:\n        raise ValueError\n")
    git(origin, "commit", "-q", "-am", "Reject a negative quantity (#3)")
    clone.parent.mkdir(parents=True)
    git(tmp, "clone", "-q", str(origin), str(clone))
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH % json.dumps(ISSUES))
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp / "config.toml").write_text(
        f'[github]\nowners = ["acme"]\n[clones]\nroot = "{tmp / "src"}"\n'
        f'[model]\nurl = "http://127.0.0.1:{server.server_port}/v1"\nname = "test-model"\n[output]\nruns_dir = "{tmp / "runs"}"\n')
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
           "ISSUE_TRIAGE_CONFIG": str(tmp / "config.toml"), "no_proxy": "127.0.0.1"}
    return env, server


def run(tmp):
    """Full pass with run.sh. Returns (console output, review queue)."""
    env, server = setup(tmp)
    try:
        out = subprocess.run(["bash", str(ROOT / "run.sh")], env=env, check=True, capture_output=True, text=True,
                             timeout=120).stdout
    finally:
        server.shutdown()
        server.server_close()
    return out, (tmp / "runs" / f"queue-{date.today()}.md").read_text()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        console, queue = run(Path(folder))
        sys.stdout.write(console.replace(folder, "/tmp/demo") + "\n" + queue + "\n")
