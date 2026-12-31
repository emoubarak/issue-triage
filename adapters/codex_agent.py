#!/usr/bin/env python3
"""OpenAI Codex CLI (`codex exec`) as a reviewer or a fix agent, on the CLI's own ChatGPT login.

Usage: codex_agent.py review|fix MODEL [EFFORT]   (prompt on stdin, the last message on stdout, exit 1 without one)
Codex always has a shell, so it runs inside bubblewrap (credentials hidden) on top of its own sandbox: `review` cannot
write, `fix` writes in the current folder only, and neither shell has network. $CODEX names another executable.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from loop import sandbox  # noqa: E402

if len(sys.argv) not in (3, 4) or sys.argv[1] not in ("review", "fix"):
    sys.exit(__doc__)

mode, model = sys.argv[1:3]
local = Path.home() / ".local/bin/codex"
program = os.environ.get("CODEX") or (str(local) if local.exists() else shutil.which("codex") or "codex")
# an API key in the environment would bill the API instead of using the subscription
env = sandbox.environment(("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"))
command = [program, "exec", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
           "--color", "never", "-s", "read-only" if mode == "review" else "workspace-write", "-m", model]
if len(sys.argv) == 4:
    command += ["-c", f'model_reasoning_effort="{sys.argv[3]}"']
try:
    # its folder stays writable: the CLI renews its login there
    wrap = sandbox.wrapper("auto", os.getcwd(), [os.environ.get("CODEX_HOME") or "~/.codex"], mode == "review")
except sandbox.Unavailable as error:
    sys.exit(str(error))
r = subprocess.run([*wrap, *command, "-"], input=sys.stdin.read(), capture_output=True, text=True, env=env)
if r.returncode or not r.stdout.strip():
    if "is not supported when using Codex" in r.stderr:     # not in this ChatGPT plan: like a limit, try the next model
        print("model unavailable on this ChatGPT plan", file=sys.stderr)
        sys.exit(1)
    print((r.stderr + r.stdout).strip()[-400:] or "no answer", file=sys.stderr)
    sys.exit(1)
print(r.stdout.strip())
