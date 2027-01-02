"""Checks of an agent's diff that need no model: guardrails, generated files, and the test proof (the new test must fail
without the fix). Tests are replayed in a throwaway clone, inside the sandbox."""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

import config
from loop import sandbox, settings
from loop.settings import TEST

DOCS = re.compile(r"(\.md$|^docs/)")
DATA = re.compile(r"(\.(json|jsonl|tsv|csv|txt)$|(^|/)data/)")
# header of a file written by a generator: a fix there would be overwritten. First 5 lines only.
GENERATED = re.compile(r"(?-i:\bGENERATED\b)|@generated|auto-?generated|do not edit|ne pas (modifier|éditer)", re.I)
# Runs every Python and JavaScript test file under a folder; {empty} is the exit code when there is none.
RUNNER = ("python3 -I -c \"import glob,subprocess,sys; p='{p}'; t=lambda ms: sorted({{f for m in ms for f in "
          "glob.glob(p+'**/'+m,recursive=True) if not any(x in '/'+f for x in ('/node_modules/','/.venv/',"
          "'/site-packages/'))}}); fs=t(('test_*.py','*_test.py','*.test.py','selftest*.py')); "
          "js=t(('*.test.js','*.test.mjs')); print(len(fs)+len(js),'test file(s)'); "
          "sys.exit(max([subprocess.call([sys.executable,'-I',f]) for f in fs]"
          "+[subprocess.call(['node','--test',f]) for f in js] or [{empty}]))\"")
NO_TESTS = re.compile(r"(^|\n)0 test file\(s\)")
# failing tests named in an output: unittest, pytest short summary, node --test
FAILURES = re.compile(r"^(?:(?:FAIL|ERROR): (?P<u>.+?)\s*$|(?:FAILED|ERROR) (?P<p>\S+::\S+|\S+\.py)\b"
                      r"|\s*not ok \d+ - (?P<n>.+?)(?:\s+#.*)?\s*$|\s*\u2716 (?P<s>.+?) \(\d[\d.]*ms\)\s*$)", re.M)
# an npm package that is not installed (not a file of the repository, which a fix may add)
MISSING = re.compile(r"Cannot find (?:module|package) '([^'./][^']*)'")
STEP = "__agent_loop_step__"


def test_command(cfg, files):
    """(command, scope). In a repository with several projects, the command of the folder holding the ticket's files
    (`tests`: {prefix: command}), else `test`. Scope: the folder the command tests, None for the whole repository."""
    per = cfg.get("tests") or {}
    files = [f.lstrip("./") for f in files]
    best = max(per, key=lambda p: sum(f.startswith(p) for f in files), default=None)
    if best and any(f.startswith(best) for f in files):
        return per[best], best
    heads = [f.split("/")[0] + "/" for f in files if "/" in f and not f.startswith("~")]
    if per and heads:            # a project without its own command: its own tests, not another project's
        p = max(set(heads), key=heads.count)
        if re.fullmatch(r"[\w .-]+/", p):
            return RUNNER.format(p=p, empty=1), p
    test = cfg.get("test")
    if not test:                 # never "true": the proof would measure nothing
        return RUNNER.format(p="", empty=0), None
    m = re.match(r"cd (\S+) &&", test)
    return test, (m.group(1).rstrip("/") + "/" if m else None)


def blocks(diff):
    """[(path, block)] of a git diff."""
    out = []
    for block in re.split(r"(?=^diff --git )", diff, flags=re.M):
        m = re.match(r"diff --git a/(.+?) b/(.+)", block)
        if m:
            out.append((m.group(2).strip(), block))
    return out


def code_lines(diff):
    """Added or removed lines outside tests, docs, data and binaries."""
    return sum(1 for c, b in blocks(diff) if not (TEST.search(c) or DOCS.search(c) or DATA.search(c))
               and "GIT binary patch" not in b
               for line in b.splitlines() if line[:1] in "+-" and not line.startswith(("+++", "---")))


def guards(diff, ticket_files, scope=None, project=None):
    """(reasons to refuse, touched files): weakened existing test, new test the command does not run, file outside the
    tested project, diff too long."""
    reasons, touched = [], []
    for path, block in blocks(diff):
        touched.append(path)
        if scope and re.search(r"^new file mode", block, re.M) and TEST.search(path) and not path.startswith(scope):
            reasons.append(f"new test that the test command does not run ({scope}): {path}")
        old = re.match(r"diff --git a/(.+?) b/", block).group(1)
        if TEST.search(path) or TEST.search(old):
            removed = [x for x in block.splitlines() if x.startswith("-") and not x.startswith("---")
                       and x[1:].strip() and not x[1:].strip().startswith(("#", "//"))]
            if removed or re.search(r"^deleted file mode", block, re.M) or (TEST.search(old) and not TEST.search(path)):
                reasons.append(f"existing test weakened ({len(removed)} line(s) removed): {old}")
    if project:
        planned = {x.lstrip("./") for x in ticket_files}
        away = [f for f in touched if not f.startswith(project) and not DOCS.search(f) and f not in planned]
        if away:
            reasons.append(f"file(s) outside the tested project ({project}): " + ", ".join(away))
    limit = settings.loop()["max_code_lines"]
    if (count := code_lines(diff)) > limit:
        reasons.append(f"diff of {count} lines of code (> {limit}, tests, docs and data not counted)")
    return reasons, touched


def beyond(touched, ticket_files):
    """Touched files the estimate did not expect (tests and docs aside): the reviewer has to justify them."""
    allowed = {f.lstrip("./") for f in ticket_files}
    if not allowed:
        return []
    return [f for f in touched if not (DOCS.search(f) or TEST.search(f)
                                       or any(f.endswith(p) or p.endswith(f) for p in allowed))]


def generated(d, rev, paths):
    """[(file, header line)] of generated files among `paths` at revision `rev`."""
    tree = subprocess.run(["git", "-C", d, "ls-tree", "-r", "--name-only", rev], capture_output=True,
                          text=True).stdout.splitlines()
    out = []
    for c in dict.fromkeys(x.lstrip("./") for x in paths if x):
        for f in [f for f in tree if f == c or f.endswith("/" + c)][:3]:
            head = subprocess.run(["git", "-C", d, "show", f"{rev}:{f}"], capture_output=True).stdout[:3000]
            line = next((x for x in head.decode(errors="replace").splitlines()[:5] if GENERATED.search(x)), None)
            if line and (f, line.strip()[:200]) not in out:
                out.append((f, line.strip()[:200]))
    return out


def generated_reason(found):
    return "generated file(s), to be fixed at their source: " + "; ".join(
        f"{f} ({line.lstrip('#/ *').strip()})" for f, line in found)


def clone_at(d, rev, patch=""):
    """A throwaway clone of `d` at `rev` with `patch` applied: (folder, error of git apply or "")."""
    tmp = tempfile.mkdtemp(prefix="check-", dir=settings.workdir())
    for command in (["git", "clone", "-q", "--shared", "--no-checkout", d, tmp],
                    ["git", "-C", tmp, "checkout", "-q", "--detach", rev]):
        r = subprocess.run(command, capture_output=True, text=True)
        if r.returncode:
            shutil.rmtree(tmp, ignore_errors=True)
            raise RuntimeError(f"{' '.join(command[:3])}: {r.stderr.strip()[-200:]}")
    if patch:
        p = Path(tmp) / ".check.patch"
        p.write_text(patch)
        r = subprocess.run(["git", "-C", tmp, "apply", "--binary", str(p)], capture_output=True, text=True)
        p.unlink()
        if r.returncode:
            return tmp, r.stderr.strip()[-300:]
    return tmp, ""


def link_node_modules(d, work):
    """Give a clone of `d` the npm packages installed there, next to each package.json. Kept out of the clone's diff."""
    listed = subprocess.run(["git", "-C", work, "ls-files", "--", "package.json", "*/package.json"],
                            capture_output=True, text=True).stdout.splitlines()
    for folder in {os.path.dirname(f) for f in listed}:
        source, link = Path(d, folder, "node_modules").absolute(), Path(work, folder, "node_modules")
        if source.is_dir() and not os.path.lexists(link):
            link.symlink_to(source)
            Path(work, ".git", "info").mkdir(exist_ok=True)
            with open(Path(work, ".git", "info", "exclude"), "a") as f:
                f.write(f"/{os.path.join(folder, 'node_modules')}\n")


def run_shell(command, work, limit):
    """(exit code or "timeout", output) of a test command inside the sandbox; whatever it leaves running is killed."""
    fix = settings.loop()["fix"]
    wrap = sandbox.wrapper(fix["sandbox"], work, fix["writable"])
    process = subprocess.Popen([*wrap, "bash", "-c", command], cwd=work, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, errors="replace", env=sandbox.environment(),
                               start_new_session=True)

    def kill():
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        out, _ = process.communicate(timeout=limit)
        kill()
        return process.returncode, out
    except subprocess.TimeoutExpired:
        kill()
        try:
            out, _ = process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            out = ""
        return "timeout", (out or "")[-1000:] + f"\n(stopped after {limit} s)"


def replay(d, rev, patch, test, limit=900, full=False):
    """(code, output) of the test command in a fresh clone at `rev` with `patch`. None: the patch does not apply."""
    tmp, error = clone_at(d, rev, patch)
    try:
        if error:
            return None, error
        link_node_modules(d, tmp)
        code, out = run_shell(re.sub(re.escape(d) + r"(?!/node_modules\b)", lambda _: tmp, test) if d else test,
                              tmp, limit)
        return code, out if full else out[-2000:]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def base_is_green(repo, d, rev, test):
    """Does the command pass on the base alone? Only green results are cached."""
    f = config.runs_dir() / "proof-bases.json"
    cache = settings.read_json(f, {})
    key = f"{repo}@{rev}|{test}"
    if key in cache:
        return True
    code, out = replay(d, rev, "", test)
    green = code == 0 or bool(NO_TESTS.search(out or ""))
    if green:
        cache[key] = {"code": code, "tail": (out or "")[-300:]}
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(cache, indent=1))
    return green


def failures(output):
    return {next(g for g in m.groups() if g) for m in FAILURES.finditer(output or "")}


def sequence(test):
    """The command with every `&&` step run even if the previous one fails, and pytest without -x, so that a red base
    can be compared test by test."""
    t = re.sub(r"(pytest\b[^;&|]*?)\s(-x|--exitfirst)\b", r"\1", test)
    return "r=0 ; " + " ; ".join(f"echo {STEP} {i} ; {x} || {{ r=1 ; echo {STEP} {i} red ; }}"
                                 for i, x in enumerate(t.split(" && "))) + " ; exit $r"


def steps(output):
    """{step: (red, failing names)} of the output of a `sequence` command."""
    out, text = {}, {}
    parts = re.split(rf"^{STEP} (\d+)( red)?[ \t]*$", output or "", flags=re.M)
    for i in range(1, len(parts), 3):
        k = int(parts[i])
        out[k] = out.get(k, False) or bool(parts[i + 1])
        text[k] = text.get(k, "") + parts[i + 2]
    return {k: (red, failures(text[k])) for k, red in out.items()}


def compare_base(d, rev, diff, test):
    """The suite is already red on the base: accept only if the base fails on named tests and the fix adds none."""
    seq = sequence(test)
    code, out = replay(d, rev, diff, seq, full=True)
    if code is None:
        return {"ok": False, "detail": f"the diff does not apply on {rev[:8]} ({out[-150:]})"}
    if code == "timeout":
        return {"ok": False, "detail": "the suite with the fix times out: nothing to compare"}
    if code == 0:
        return {"ok": False, "detail": f"the suite passes in a fresh clone ({rev[:8]}): unstable failure"}
    base_code, base_out = replay(d, rev, "", seq, full=True)
    if base_code in (0, "timeout", None):
        return {"ok": False, "detail": f"the base {rev[:8]} passes (or could not be replayed): the fix breaks it"}
    if missing := MISSING.search(base_out):      # the file never ran: its failure says nothing about the fix
        return {"ok": False, "not_runnable": True, "detail": f"the suite cannot run here: npm package "
                f"{missing.group(1)} is not installed in {d} (npm ci there)"}
    with_fix, base = steps(out), steps(base_out)
    for k, (red, names) in with_fix.items():
        if red and not base.get(k, (False, set()))[0]:
            return {"ok": False, "detail": f"step {k + 1} passes on the base and fails with the fix"}
        if red and not names:
            return {"ok": False, "detail": f"step {k + 1} fails without naming a test: nothing to compare"}
    a, b = failures(out), failures(base_out)
    if not a or not b:
        return {"ok": False, "detail": "no failing test is named in the output: nothing to compare"}
    if new := sorted(a - b):
        return {"ok": False, "base": sorted(b), "new": new,
                "detail": f"{len(new)} failure(s) the base does not have: " + ", ".join(new)[:400]}
    return {"ok": True, "base": sorted(b), "new": [],
            "detail": f"suite already red on the base ({rev[:8]}): {len(b)} identical failure(s) with and without the "
                      f"fix, none new (" + ", ".join(sorted(b))[:300] + ")"}


def proof(repo, d, rev, diff, test):
    """The diff's test files alone, on the base: the command must fail there. {"ok", "measured", "detail"}, and
    "failing": the names of the tests that fail there, so that ran."""
    parts = blocks(diff)
    tests = "".join(b for c, b in parts if TEST.search(c))
    others = [c for c, _ in parts if not TEST.search(c)]
    if not tests:
        if all(DOCS.search(c) for c in others):
            return {"ok": True, "measured": False, "detail": "documentation only, no test: nothing to prove"}
        return {"ok": False, "detail": "no test added or changed: nothing checks the fix"}
    if not others:
        return {"ok": True, "measured": False, "detail": "tests only: nothing to prove"}
    code, out = replay(d, rev, tests, test, full=True)
    if code is None:
        return {"ok": True, "measured": False, "detail": f"tests cannot be replayed alone on the base ({out[-150:]})"}
    if code == 0:
        return {"ok": False, "output": out[-800:], "detail": f"the test also passes without the fix (base {rev[:8]}, "
                "code restored, tests kept): it proves nothing"}
    if not base_is_green(repo, d, rev, test):
        seq = sequence(test)
        _, with_tests = replay(d, rev, tests, seq, full=True)
        _, alone = replay(d, rev, "", seq, full=True)
        a, b = failures(with_tests), failures(alone)
        if a and b:
            if new := sorted(a - b):
                return {"ok": True, "measured": True, "output": out[-800:], "failing": new,
                        "detail": "the test fails without the fix "
                        f"on an already red base: {len(new)} more failure(s), " + ", ".join(new)[:300]}
            return {"ok": False, "output": out[-800:], "detail": f"the test also passes without the fix (base "
                    f"{rev[:8]} already red: same {len(b)} failure(s) with and without the new tests)"}
        return {"ok": True, "measured": False, "output": out[-800:],
                "detail": "the base already fails without the new tests: the failure cannot be attributed to them"}
    return {"ok": True, "measured": True, "output": out[-800:], "failing": sorted(failures(out)),
            "detail": f"the test fails without the fix (code {code} on base {rev[:8]}) and passes with it"}


def ordered(diff):
    """Code first, then tests, docs and data: reviewers cut long diffs."""
    def rank(path):
        return 2 if DOCS.search(path) or DATA.search(path) else 1 if TEST.search(path) else 0
    return "".join(b for c, b in sorted(blocks(diff), key=lambda x: rank(x[0])))
