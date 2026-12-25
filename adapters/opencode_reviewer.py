#!/usr/bin/env python3
"""A reviewer for [loop.review]: `opencode run` with reading tools only, confined to the current folder.

Usage: opencode_reviewer.py PROVIDER/MODEL   (prompt on stdin, the answer's text on stdout, exit 1 without an answer)
$OPENCODE names another executable; REVIEWER_DEBUG=1 prints the tools it called on stderr.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

if len(sys.argv) != 2 or "/" not in sys.argv[1]:
    sys.exit(__doc__)

PERMISSIONS = [{"action": "*", "resource": "*", "effect": "deny"},
               *({"action": "read", "resource": f"{d}/*", "effect": "allow"} for d in ("pr", "base")),
               *({"action": a, "resource": "*", "effect": "allow"} for a in ("glob", "grep")),
               {"action": "external_directory", "resource": "*", "effect": "deny"},
               {"action": "provider.use", "resource": sys.argv[1].split("/")[0], "effect": "allow"}]
here = Path.cwd()
config = here / "opencode.json"
config.write_text(json.dumps({"$schema": "https://opencode.ai/config.json", "permissions": PERMISSIONS}))
local = Path.home() / ".opencode/bin/opencode"
program = os.environ.get("OPENCODE") or (str(local) if local.exists() else shutil.which("opencode") or "opencode")
# the review must not inherit another agent's provider, terminal or inline configuration
env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_"))
       and k not in ("TMUX", "OPENCODE_CONFIG_CONTENT")}
try:
    r = subprocess.run([program, "run", "--standalone",
                        "--auto", "--format", "json", "--archived", "-m", sys.argv[1], "--title", f"review-{here.name}"],
                       input=sys.stdin.read(), capture_output=True, text=True, env=env)
finally:
    config.unlink(missing_ok=True)
text, errors, tools = [], [], []
for line in r.stdout.splitlines():
    try:
        event = json.loads(line)
    except ValueError:
        continue
    if not isinstance(event, dict):
        continue
    part = event.get("part") or {}
    if event.get("type") == "text":
        text.append(str(part.get("text") or ""))
    elif event.get("type") == "tool_use":
        tools.append(f"{part.get('tool')}:{(part.get('state') or {}).get('status')}")
    elif event.get("type") == "error":
        e = event.get("error")
        errors.append(f"{e.get('type', '')} {e.get('message', '')}".strip() if isinstance(e, dict) else str(e))
if os.environ.get("REVIEWER_DEBUG"):
    print("tools:", *tools, file=sys.stderr)
answer = "".join(text).strip()
if r.returncode or errors or not answer:
    print((" ".join(errors) or r.stderr or "no answer")[-400:], file=sys.stderr)
    sys.exit(1)
print(answer)
