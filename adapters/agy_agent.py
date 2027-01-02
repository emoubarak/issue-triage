#!/usr/bin/env python3
"""Antigravity's `agy` as a reviewer or a fix agent, on the CLI's own Google login.

Usage: agy_agent.py review|fix MODEL [EFFORT]   (prompt on stdin, the answer on stdout, exit 1 without one)
No shell, MCP server or network tool. A hook checks every tool call: `review` only reads, `fix` also writes, and both
only inside the current folder (links resolved, .git excluded). The login lives in the session keyring, so bubblewrap
cannot wrap it: the hook is the barrier. $AGY names another executable.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

READ, WRITE = ("read_file",), ("write_file", "edit_file")
DENIED = ["command(*)", "mcp(*)", "read_url(*)", "execute_url(*)", "download_url(*)"]
# not a failed review: the chain goes on with the next model
UNAVAILABLE = re.compile(r"authentication (required|failed)|not (signed|logged) in|unknown model|invalid model"
                         r"|model.{0,60}not (found|available|supported|recognized)|\b40[13]\b", re.I)
MAX_LISTED = 2000


def refusal(mode, root, call):
    """Why this tool call is refused, or "" when it is allowed."""
    name, path = call.get("name"), (call.get("args") or {}).get("Path")
    if name not in (READ + WRITE if mode == "fix" else READ):
        return f"{name} is not available here"
    if not isinstance(path, str) or not path:
        return "no path given"
    root = Path(root).resolve()
    real = (root / path).resolve()
    if not real.is_relative_to(root) or ".git" in real.relative_to(root).parts:
        return f"only the files of {root} are available"
    return ""


def guard(mode, root):
    try:
        why = refusal(mode, root, json.load(sys.stdin).get("toolCall") or {})
    except Exception as error:      # anything unexpected is refused
        why = f"unreadable tool call: {type(error).__name__}"
    print(json.dumps({"decision": "deny", "reason": why} if why else {}))


def run(mode, model, effort=""):
    root = os.path.realpath(os.getcwd())
    local = Path.home() / ".local/bin/agy"
    program = os.environ.get("AGY") or (str(local) if local.exists() else shutil.which("agy") or "agy")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "GEMINI_API_KEY", "GOOGLE_API_KEY"))}
    files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], capture_output=True, text=True).stdout.split("\n")
    env["AGY_BRIDGE"] = "0"     # the owner's own hooks stay out of it
    # the owner's global rules are still loaded (agy has no switch for them, and another HOME loses the login)
    prompt = sys.stdin.read() + "\n\nWrite in the language of this request, whatever your general rules say."
    if any(files):      # agy lists and searches through the shell, which it does not have here
        prompt += f"\nYou have no shell. Files of {root}:\n" + "\n".join(files[:MAX_LISTED])
    allowed = [f"{rule}({root})" for rule in (("read_file", "write_file") if mode == "fix" else ("read_file",))]
    denied = DENIED + (["write_file(*)"] if mode == "review" else [])
    # started from a folder of its own: the hook stays out of the diff and out of the model's reach, and agy does not
    # run the hooks a repository carries in its .agents folder (it does as soon as --add-dir names that repository)
    with tempfile.TemporaryDirectory(prefix="agy-") as home:
        os.mkdir(f"{home}/.agents")
        hook = shlex.join([sys.executable, os.path.realpath(__file__), "guard", mode, root])
        Path(home, ".agents", "hooks.json").write_text(json.dumps({"agent-loop": {"PreToolUse": [
            {"matcher": ".*", "hooks": [{"type": "command", "command": hook}]}]}}))
        command = [program, "--input-format", "stream-json",
                   "--output-format", "stream-json", "--disable-slash-commands", "--mode", "accept-edits", "--settings",
                   json.dumps({"trustedWorkspaces": [os.path.realpath(home)], "permissions": {"deny": denied, "allow": allowed}})]
        if model != "default":
            command += ["--model", model]
        if effort:
            command += ["--effort", effort]
        message = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        r = subprocess.run(command, input=message, capture_output=True, text=True, env=env, cwd=home)
    result = {}
    for line in r.stdout.splitlines():
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if isinstance(o, dict) and o.get("event") == "result":
            result = o.get("result") or {}
        elif isinstance(o, dict) and ("status" in o or "is_error" in o):
            result = o
    answer = result.get("structured_output")
    answer = json.dumps(answer) if answer else str(result.get("response") or result.get("result") or "").strip()
    if r.returncode or not answer or result.get("is_error") or result.get("status") not in (None, "SUCCESS"):
        said = (r.stderr.strip() or r.stdout.strip() or "no answer")
        print(("model unavailable: " if UNAVAILABLE.search(said) else "") + said[-350:], file=sys.stderr)
        return 1
    print(answer)
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "guard":
        guard(*sys.argv[2:])
    elif len(sys.argv) in (3, 4) and sys.argv[1] in ("review", "fix"):
        sys.exit(run(*sys.argv[1:]))
    else:
        sys.exit(__doc__)
