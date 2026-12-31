#!/usr/bin/env python3
"""A reviewer for [loop.review]: `claude -p` with reading tools only, confined to the current folder.

Usage: claude_reviewer.py MODEL [EFFORT]   (prompt on stdin, the answer's text on stdout, exit 1 without an answer)
$CLAUDE names another executable. It uses the CLI's own login: ANTHROPIC_* variables are dropped.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

if len(sys.argv) not in (2, 3):
    sys.exit(__doc__)

local = Path.home() / ".local/bin/claude"
program = os.environ.get("CLAUDE") or (str(local) if local.exists() else shutil.which("claude") or "claude")
env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDECODE"))}
command = [program, "-p", "--model", sys.argv[1], "--output-format", "text", "--restricted", "--safe-mode",
           "--strict-mcp-config", "--tools", "Read,Glob,Grep", "--permission-prompts", "none",
           "--no-session-persistence"]
if len(sys.argv) == 3:
    command += ["--effort", sys.argv[2]]
r = subprocess.run(command, input=sys.stdin.read(), capture_output=True, text=True, env=env)
if r.returncode or not r.stdout.strip():
    # claude prints usage limits on stdout
    print((r.stderr + r.stdout).strip()[-400:] or "no answer", file=sys.stderr)
    sys.exit(1)
print(r.stdout.strip())
