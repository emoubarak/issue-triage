"""Run the coding agent in an isolated copy and collect its diff. The agent writes nothing to GitHub: it gets no
credentials, and the loop itself does every write.

[loop.fix] type = "command": any command line agent ({prompt} or stdin), run by the loop in a sandboxed clone.
[loop.fix] type = "runner": an executable that makes its own isolation (your own script), called as
    <command> --repo-dir D --base REF --test CMD --time-limit S --out DIR [--patch F]     (task on stdin)
writing DIR/diff.patch and DIR/report.json {base, test_ok, test_tail, status, outside, error, model}. Exit code 3: no
model available, nothing ran.
"""
import json
import os
import shutil
import subprocess
import time
import uuid

import config
import engine
from loop import chain, checks, sandbox, settings


class Unavailable(RuntimeError):
    """No model or agent right now: neither a rejection nor an error."""


def attempts_dir():
    return config.runs_dir() / "attempts"


def report(ident):
    d = attempts_dir() / str(ident)
    rep = settings.read_json(d / "report.json", {})
    patch = d / "diff.patch"
    return rep, patch.read_text() if ident and patch.exists() else ""


def patch_path(ident):
    return attempts_dir() / str(ident) / "diff.patch"


def run(d, test, prompt, start=None, gate=None, repo=None, difficulty=1, skip_local=False, base_ref="origin/HEAD",
        dry=False, cloud_gate=None, after=None):
    """One attempt: (identifier, model name). `start`: diff of an earlier attempt, applied first and part of the new
    diff. `gate` stops local attempts (GPU/model busy or paused); `cloud_gate` stops cloud fallbacks (paused only).
    Tries entries in the configured fix chain in order, falling back automatically on usage limits or unavailability."""
    fix = settings.loop()["fix"]
    entries = chain.select_fix_entries(repo, difficulty=difficulty, skip_local=skip_local, after=after)
    if not entries:
        raise Unavailable("daily frontier limit reached (and no local entry eligible)")
    last_err = None
    for entry in entries:
        ident = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        out = attempts_dir() / ident
        out.mkdir(parents=True)
        began = time.time()
        try:
            if entry["kind"] == "local":
                if fix["type"] not in ("command", "runner") or not fix["command"]:
                    raise Unavailable('no fix agent configured: set [loop.fix] type = "command" or "runner"')
                if fix["type"] == "runner":
                    _runner(fix, d, test, prompt, start, out, gate, base_ref=base_ref)
                else:
                    _command(fix, d, test, prompt, start, out, gate, base_ref=base_ref)
            else:
                _command_entry(fix, entry, d, test, prompt, start, out, cloud_gate, base_ref=base_ref)
                chain.record_frontier(dry=dry)
        except Unavailable as ex:
            shutil.rmtree(out, ignore_errors=True)
            last_err = ex
            continue
        rep = settings.read_json(out / "report.json", None)
        if rep is None:
            raise RuntimeError("the fix agent wrote no report")
        rep["began"] = began
        (out / "report.json").write_text(json.dumps(rep, indent=1))
        return ident, rep.get("model") or "?"
    raise last_err or Unavailable("no model available in fix chain")


def _runner(fix, d, test, prompt, start, out, gate, base_ref="origin/HEAD"):
    argv = [os.path.expanduser(x) for x in fix["command"]]
    argv += ["--repo-dir", d, "--base", base_ref, "--test", test, "--time-limit", str(fix["time_limit"]),
             "--out", str(out)] + (["--patch", str(start)] if start else [])
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env=sandbox.environment(), start_new_session=True)
        stdout, stderr = engine.communicate(process, prompt, fix["time_limit"] + 900, gate)
    except (OSError, engine.EngineError) as ex:
        raise Unavailable(f"fix runner: {str(ex)[:150]}") from ex
    r = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    if r.returncode == 3:
        raise Unavailable("no model available: " + (r.stdout[-200:] + r.stderr[-200:]).strip())
    if r.returncode:
        raise RuntimeError(f"the fix runner failed (code {r.returncode}): " + (r.stdout + r.stderr)[-400:].strip())


def _command_entry(fix, entry, d, test, prompt, start, out, gate, base_ref="origin/HEAD"):
    """Run a non-local chain entry (opencode / agy) inside an isolated copy."""
    base = subprocess.run(["git", "-C", d, "rev-parse", base_ref], capture_output=True, text=True,
                          check=True).stdout.strip()
    applied = start.read_text() if start else ""
    work, error = checks.clone_at(d, base, applied)
    try:
        if error:
            raise RuntimeError(f"the earlier diff does not apply: {error}")
        checks.link_node_modules(d, work)
        subprocess.run(["git", "-C", work, "remote", "remove", "origin"], check=True, capture_output=True)
        spec = chain.fix_command_spec(entry, work)
        if not spec:
            raise Unavailable(f"unsupported fix chain entry: {entry.get('raw')}")
        wrap = sandbox.wrapper(fix["sandbox"], work, fix["writable"])
        error = ""
        try:
            engine.ask(spec, prompt, fix["time_limit"], cwd=work, env=sandbox.environment(), wrap=wrap, stop=gate)
        except engine.EngineError as ex:
            if ex.limit:
                raise Unavailable(f"{spec['name']}: {ex}") from ex
            error = str(ex)

        def git(*args):
            return subprocess.run([*wrap, "git", "-C", work, "-c", "core.hooksPath=/dev/null", "-c",
                                   "core.fsmonitor=false", *args], capture_output=True, check=True,
                                  env=sandbox.environment()).stdout

        git("add", "-A")
        diff = git("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", base).decode(
            errors="surrogateescape")
        if error and not diff.strip():
            raise Unavailable(f"{spec['name']}: {error}")
        (out / "diff.patch").write_text(diff, errors="surrogateescape")
        ok, tail = False, ""
        if diff.strip():
            code, tail = checks.replay(d, base, diff, test)
            ok = code == 0
        (out / "report.json").write_text(json.dumps(
            {"base": base, "test_ok": ok, "test_tail": tail, "status": "done", "outside": [], "error": error,
             "model": spec["name"]}, indent=1))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _command(fix, d, test, prompt, start, out, gate, base_ref="origin/HEAD"):
    base = subprocess.run(["git", "-C", d, "rev-parse", base_ref], capture_output=True, text=True,
                          check=True).stdout.strip()
    applied = start.read_text() if start else ""
    work, error = checks.clone_at(d, base, applied)
    try:
        if error:
            raise RuntimeError(f"the earlier diff does not apply: {error}")
        checks.link_node_modules(d, work)
        # no remote: nothing to push to even if credentials were reachable
        subprocess.run(["git", "-C", work, "remote", "remove", "origin"], check=True, capture_output=True)
        wrap = sandbox.wrapper(fix["sandbox"], work, fix["writable"])
        error = ""
        try:
            engine.ask(fix, prompt, fix["time_limit"], cwd=work, env=sandbox.environment(), wrap=wrap, stop=gate)
        except engine.EngineError as ex:
            if ex.limit:
                raise Unavailable(str(ex)) from ex
            error = str(ex)
        # the diff is read inside the sandbox too: the agent may have written hooks or filters in the copy
        def git(*args):
            return subprocess.run([*wrap, "git", "-C", work, "-c", "core.hooksPath=/dev/null", "-c",
                                   "core.fsmonitor=false", *args], capture_output=True, check=True,
                                  env=sandbox.environment()).stdout

        git("add", "-A")
        diff = git("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", base).decode(
            errors="surrogateescape")
        if error and not diff.strip():
            raise Unavailable(f"{engine.name(fix)}: {error}")
        (out / "diff.patch").write_text(diff, errors="surrogateescape")
        ok, tail = False, ""
        if diff.strip():
            code, tail = checks.replay(d, base, diff, test)
            ok = code == 0
        (out / "report.json").write_text(json.dumps(
            {"base": base, "test_ok": ok, "test_tail": tail, "status": "done", "outside": [], "error": error,
             "model": engine.name(fix)}, indent=1))
    finally:
        shutil.rmtree(work, ignore_errors=True)
