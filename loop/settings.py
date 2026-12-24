"""Which repositories the loop works on. Private or internal ones only: anyone can open an issue on a public repository,
and the loop would fix and merge whatever it asks for. An unknown visibility skips the repository."""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import config
import retry
import writes

ENGINE_REPO = "emoubarak/issue-triage"


def loop():
    return config.load()["loop"]


def workdir():
    """Where throwaway clones are made: outside /tmp, which the sandbox replaces."""
    d = config.path(loop()["workdir"]) if loop()["workdir"] else config.state_dir() / "work"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def never():
    """Listed by the owner, plus this engine itself: the loop must not merge changes to its own safeguards."""
    out = {r.lower() for r in loop()["never"]} | {ENGINE_REPO}
    remote = retry.sh(["git", "-C", str(config.HERE), "remote", "get-url", "origin"])
    m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?\s*$", remote)
    return out | ({m.group(1).lower()} if m else set())


def _choices():
    """The optional choices file: {"hide": {"repos": [], "owners": []}, "loop": {"on": [], "off": []}}, possibly under
    "ui". Re-read every time so a switch flipped elsewhere applies at once."""
    name = loop()["choices_file"]
    if not name:
        return {}
    try:
        data = json.loads(config.path(name).read_text())
        return data.get("ui", data)
    except (OSError, ValueError, AttributeError):
        return {}


def _pair(section, a, b):
    part = _choices().get(section) or {}
    return ({x.lower() for x in part.get(a) or []}, {x.lower() for x in part.get(b) or []})


def hidden(repo):
    repos, owners = _pair("hide", "repos", "owners")
    r = repo.lower()
    return r in repos or r.split("/")[0] in owners


def excluded(repo):
    """Why the loop leaves a repository alone, or None. "never" beats every switch."""
    r = repo.lower()
    on, off = _pair("loop", "on", "off")
    if r in never():
        return "never"
    if r in off:
        return "switched off"
    if r in on:
        return None
    if r in {x.lower() for x in loop()["exclude_repos"]}:
        return "excluded"
    if r.split("/")[0] in {x.lower() for x in loop()["exclude_orgs"]}:
        return "excluded organisation"
    return None


def outside(repo):
    return hidden(repo) or excluded(repo) is not None


def files():
    """(hand-written list, list written by discovery)."""
    return config.path(loop()["repos_file"]), config.state_dir() / "repos-discovered.json"


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def repositories():
    """{"owner/name": {dir, test, tests, manual_merge}}, hand-written entries first, private repositories only."""
    hand, auto = files()
    out = read_json(hand, {})
    known = {k.lower() for k in out}
    out.update({k: v for k, v in read_json(auto, {}).items() if k.lower() not in known})
    with ThreadPoolExecutor(8) as pool:          # one GitHub question per repository
        private = list(pool.map(writes.is_private, out))
    return {k: v for (k, v), yes in zip(out.items(), private) if yes}


def clone_of(repo, cfg):
    return os.path.expanduser(cfg.get("dir") or config.clone_path(repo))


TEST = re.compile(r"(^|/)(tests?/|test_[^/]*$|conftest\.py$|[^/]*_test\.\w+$|[^/]*\.test\.\w+$|selftest[^/]*$)")
DEPLOYS = re.compile(r"deploy|pages|ftp|rsync|scp\b|ssh|wrangler|vercel|netlify|publish|release|upload", re.I)


def guess_test(d):
    """pytest through uv if the tests are written for it, else "" (the built-in runner of checks.py)."""
    names = retry.sh(["git", "-C", d, "ls-files"]).splitlines()
    for f in [f for f in names if f.endswith(".py") and TEST.search(f) and "/node_modules/" not in f][:40]:
        try:
            text = (Path(d) / f).read_text(errors="replace")
        except OSError:
            continue
        if "pytest" in text or (re.search(r"(?m)^def test_", text) and "unittest" not in text):
            target = " tests" if any(n.startswith("tests/") for n in names) else ""
            if "pyproject.toml" in names:
                return "uv run --quiet --with pytest pytest -q" + target
            return "uv run --quiet --no-project --with pytest python -m pytest -q" + target
    return ""


def deploys_on_push(d):
    """A workflow that runs on push and puts something online: merging there is a release."""
    for f in retry.sh(["git", "-C", d, "ls-files", ".github/workflows"]).splitlines():
        try:
            text = (Path(d) / f).read_text(errors="replace")
        except OSError:
            continue
        if re.search(r"(?m)^\s*(on:\s*\[?.*\bpush\b|push:)", text) and DEPLOYS.search(text):
            return True
    return False


def discover(say):
    """Add the private repositories of the owner and his organisations that are not listed yet (off unless
    [loop] discover = true). Public, forked, empty, hidden and excluded repositories are left out."""
    if not loop()["discover"]:
        return []
    hand, auto_file = files()
    auto = read_json(auto_file, {})
    known = {k.lower() for k in (*read_json(hand, {}), *auto)}
    try:
        me = retry.sh(["gh", "api", "user", "-q", ".login"], check=True).strip()
        owners = [me] + retry.sh(["gh", "api", "user/orgs", "-q", ".[].login"], check=True).split()
    except RuntimeError as ex:
        say(f"- discovery: accounts unreadable ({str(ex)[:150]})")
        return []
    added = []
    for owner in owners:
        try:
            listed = json.loads(retry.sh(["gh", "repo", "list", owner, "--no-archived", "--limit", "500", "--json",
                                          "nameWithOwner,isFork,isEmpty,visibility"], check=True) or "[]")
        except (RuntimeError, ValueError) as ex:
            say(f"- discovery: repositories of {owner} unreadable ({str(ex)[:150]})")
            continue
        for r in listed:
            full = r.get("nameWithOwner", "")
            if (full.count("/") != 1 or full.lower() in known or outside(full) or r.get("isFork") or r.get("isEmpty")
                    or r.get("visibility") not in ("PRIVATE", "INTERNAL")):
                continue
            proprietor, name = full.split("/", 1)
            root = loop()["clone_root"] or config.load()["clones"]["root"]
            rel = f"{root}/{proprietor.lower()}/{name}"
            d = os.path.expanduser(rel)
            if not os.path.isdir(os.path.join(d, ".git")):
                if os.path.exists(d):
                    say(f"- discovery: {full} skipped, {rel} exists and is not a git repository")
                    continue
                try:
                    retry.sh(["gh", "repo", "clone", full, d, "--", "-q"], check=True)
                except RuntimeError as ex:
                    say(f"- discovery: {full} not cloned ({str(ex)[:150]})")
                    continue
            entry = {"dir": rel, "test": guess_test(d), "added": date.today().isoformat()}
            if deploys_on_push(d):
                entry["manual_merge"] = True
            auto[full] = entry
            known.add(full.lower())
            added.append(full)
    if added:
        auto_file.parent.mkdir(parents=True, exist_ok=True)
        auto_file.write_text(json.dumps(auto, indent=2) + "\n")
        say(f"- discovery: {len(added)} repository(ies) added: {', '.join(added)}")
    return added
