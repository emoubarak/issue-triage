#!/usr/bin/env python3
"""A reviewer for [loop.review]: Antigravity's `agy` with every tool but reading denied.

Usage: agy_reviewer.py MODEL   (prompt on stdin, the answer's text on stdout, exit 1 without an answer)
$AGY names another executable. Experimental: not yet tried on a real pull request.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

if len(sys.argv) != 2:
    sys.exit(__doc__)

here = Path.cwd()
(here / ".agents").mkdir(exist_ok=True)
hook = ("python3 -c 'import json,sys; d=json.load(sys.stdin); n=(d.get(\"toolCall\") or {}).get(\"name\",\"\"); "
        "print(json.dumps({} if n==\"read_file\" else {\"decision\":\"deny\",\"reason\":\"read-only review\"}))'")
(here / ".agents" / "hooks.json").write_text(json.dumps(
    {"ro-review": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": hook}]}]}}))
settings = json.dumps({"trustedWorkspaces": [os.path.realpath(here)], "permissions": {"deny": [
    "command(*)", "write_file(*)", "mcp(*)", "read_url(*)", "execute_url(*)", "download_url(*)"]}})
env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
local = Path.home() / ".local/bin/agy"
program = os.environ.get("AGY") or (str(local) if local.exists() else shutil.which("agy") or "agy")
message = json.dumps({"event": "user", "message": {"content": sys.stdin.read()}}, ensure_ascii=False) + "\n"
r = subprocess.run([program, "--model", sys.argv[1], "--input-format", "stream-json",
                    "--output-format", "stream-json", "--disable-slash-commands", "--mode", "auto", "--settings",
                    settings], input=message, capture_output=True, text=True, env=env)
result = None
for line in r.stdout.splitlines():
    try:
        o = json.loads(line)
    except ValueError:
        continue
    if o.get("event") == "result":
        result = o["result"]
    elif "status" in o or "is_error" in o:
        result = o
if r.returncode or not result or result.get("is_error") or result.get("status") not in (None, "SUCCESS"):
    print((r.stderr or r.stdout)[-400:], file=sys.stderr)
    sys.exit(1)
answer = result.get("structured_output")
print(json.dumps(answer) if answer else result.get("response") or result.get("result") or "")
