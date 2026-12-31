#!/usr/bin/env python3
"""Grok Build CLI (`grok -p`) as a reviewer or a fix agent, on the CLI's own Grok or X subscription login.

Usage: grok_agent.py review|fix MODEL [EFFORT]   (prompt on stdin, the answer on stdout, exit 1 without one)
It runs inside bubblewrap (credentials hidden) on top of Grok's own `strict` sandbox (current folder only, no network for
the commands it runs). `review` gets reading tools and a read-only folder. Grok would load the owner's Claude
instructions, hooks and MCP servers: they are hidden too. $GROK names another executable.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from loop import sandbox  # noqa: E402

# what a hostile repository could change in Grok's folder to act on the owner's next session
PROTECTED = ("bin", "bundled", "config.toml", "hooks", "hooks-paths", "installed-plugins", "managed_config.toml",
             "requirements.toml", "sandbox.toml")
# not a failed review: the chain goes on with the next model
UNAVAILABLE = re.compile(r"not signed in|not authenticated|unknown model|model.{0,60}not (found|available|supported)"
                         r"|subscription|\b40[13]\b", re.I)

if len(sys.argv) not in (3, 4) or sys.argv[1] not in ("review", "fix"):
    sys.exit(__doc__)

mode, model = sys.argv[1:3]
local = Path.home() / ".local/bin/grok"
program = os.environ.get("GROK") or (str(local) if local.exists() else shutil.which("grok") or "grok")
home = Path(os.environ.get("GROK_HOME") or Path.home() / ".grok")
# an API key in the environment would bill the API instead of using the subscription
env = sandbox.environment(("XAI_API_KEY",))
env.update({f"GROK_{tool}_{part}_ENABLED": "0" for tool in ("CLAUDE", "CURSOR")
            for part in ("SKILLS", "RULES", "AGENTS", "MCPS", "HOOKS")}, GROK_MEMORY="0", GROK_SUBAGENTS="0")
if mode == "review":
    env["GROK_WRITE_FILE"] = "0"
try:
    wrap = sandbox.wrapper("auto", os.getcwd(), [str(home)], mode == "review")
except sandbox.Unavailable as error:
    sys.exit(str(error))
for path in (home / name for name in PROTECTED):
    if path.exists():
        wrap += ["--ro-bind", str(path), str(path)]
if (Path.home() / ".claude").is_dir():
    wrap += ["--tmpfs", str(Path.home() / ".claude")]
if (Path.home() / ".claude.json").is_file():
    wrap += ["--ro-bind", "/dev/null", os.path.realpath(Path.home() / ".claude.json")]
with tempfile.NamedTemporaryFile("w", prefix="grok-prompt-", suffix=".txt") as prompt:   # too long for an argument
    prompt.write(sys.stdin.read())
    prompt.flush()
    command = [program, "--no-auto-update", "--sandbox", "strict", "--disable-web-search", "--no-memory",
               "--no-subagents", "--no-plan", "--output-format", "plain", "-m", model, "--prompt-file", prompt.name]
    command += ["--permission-mode", "dontAsk", "--allow", "Read", "--allow", "Grep"] if mode == "review" \
        else ["--always-approve"]
    if len(sys.argv) == 4:
        command += ["--effort", sys.argv[3]]
    r = subprocess.run([*wrap, "--ro-bind", prompt.name, prompt.name, *command], stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, env=env)
if r.returncode or not r.stdout.strip():
    said = (r.stderr + r.stdout).strip()[-350:] or "no answer"
    print(("model unavailable: " if UNAVAILABLE.search(said) else "") + said, file=sys.stderr)
    sys.exit(1)
print(r.stdout.strip())
