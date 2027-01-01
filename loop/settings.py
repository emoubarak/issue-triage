"""Which repositories the loop works on. Private or internal ones only: anyone can open an issue on a public repository,
and the loop would fix and merge whatever it asks for. An unknown visibility skips the repository."""
import json
import os
import re
import shlex
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import config
import retry
import writes

# every name this repository has had: a clone or a repository list may still use an old one
ENGINE_REPOS = {"mahdidaemon/agent-loop", "mahdidaemon/issue-triage", "emoubarak/issue-triage"}


def loop():
    return config.load()["loop"]


def workdir():
    """Where throwaway clones are made: outside /tmp, which the sandbox replaces."""
    d = config.path(loop()["workdir"]) if loop()["workdir"] else config.state_dir() / "work"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def never():
    """Listed by the owner, plus this engine itself: the loop must not merge changes to its own safeguards."""
    out = {r.lower() for r in loop()["never"]} | ENGINE_REPOS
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


def _repo_overrides():
    repos = (_choices().get("loop") or {}).get("repos") or {}
    return {k.lower(): v for k, v in repos.items() if isinstance(v, dict)}


def repo_override(repo):
    return _repo_overrides().get(repo.lower(), {})


def repo_mode(repo, cfg=None):
    """'auto-merge' | 'pr-only' | 'off'. Explicit UI/config mode wins, else auto-merge."""
    ov = repo_override(repo)
    if ov.get("mode") in ("auto-merge", "pr-only", "off"):
        return ov["mode"]
    if excluded(repo) is not None or hidden(repo):
        return "off"
    if (cfg or {}).get("mode") in ("auto-merge", "pr-only", "off"):
        return cfg["mode"]
    return "auto-merge"


def base_branch(repo, cfg=None):
    """Target base branch for a repository (empty string means origin/HEAD)."""
    return (repo_override(repo).get("base_branch") or (cfg or {}).get("base_branch") or "").strip()


def ready_only(repo, cfg=None):
    """True when only issues labelled 'ready' may enter the loop (default True in pr-only mode)."""
    ov = repo_override(repo)
    if "ready_only" in ov and ov["ready_only"] is not None:
        return bool(ov["ready_only"])
    if (cfg or {}).get("ready_only") is not None:
        return bool(cfg["ready_only"])
    return repo_mode(repo, cfg) == "pr-only"


def repo_max_open(repo, cfg=None):
    """Optional per-repo open PR cap (0 = use global ceiling only)."""
    ov = repo_override(repo)
    val = ov.get("max_open") if ov.get("max_open") not in (None, "") else (cfg or {}).get("max_open")
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


def is_public_opted_in(repo):
    """True only when a public repository was explicitly enabled by the owner in choices_file and public opt-in is on."""
    if not (loop().get("allow_public_opted_in") or writes.allowed("public")):
        return False
    r = repo.lower()
    if r in never() or hidden(repo):
        return False
    on, off = _pair("loop", "on", "off")
    if r in off:
        return False
    ov = repo_override(repo)
    if ov.get("mode") == "off":
        return False
    return r in on or ov.get("mode") in ("auto-merge", "pr-only")


def repo_owner(repo):
    """The GitHub login that owns the repository today (follows renames); the configured prefix if GitHub is silent."""
    try:
        login = (retry.sh(["gh", "repo", "view", repo, "--json", "owner", "--jq", ".owner.login"], check=True) or "")
        if login.strip():
            return login.strip().lower()
    except (RuntimeError, OSError):
        pass
    return repo.split("/")[0].lower()


def public_issue_trusted(repo, number):
    """On a public repository, only issues authored by the repo owner or labelled ready/agent-ok by the repo owner
    are trusted (prevents untrusted prompt injection)."""
    owner = repo_owner(repo)
    try:
        info = json.loads(retry.sh(["gh", "issue", "view", str(number), "--repo", repo,
                                    "--json", "author,labels"], check=True) or "{}")
    except (RuntimeError, ValueError):
        return False
    author = ((info.get("author") or {}).get("login") or "").lower()
    if author == owner:
        return True
    try:
        events = json.loads(retry.sh(["gh", "api", f"repos/{repo}/issues/{number}/events", "--paginate"], check=True)
                            or "[]")
    except (RuntimeError, ValueError):
        return False
    trusted_labels = {"ready", "agent-ok"}
    return any(
        ev.get("event") == "labeled"
        and ((ev.get("actor") or {}).get("login") or "").lower() == owner
        and ((ev.get("label") or {}).get("name") or "").lower() in trusted_labels
        for ev in events if isinstance(ev, dict)
    )


def excluded(repo):
    """Why the loop leaves a repository alone, or None. "never" beats every switch."""
    r = repo.lower()
    on, off = _pair("loop", "on", "off")
    ov = repo_override(repo)
    if r in never():
        return "never"
    if r in off or ov.get("mode") == "off":
        return "switched off"
    if r in on or ov.get("mode") in ("auto-merge", "pr-only"):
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


def _is_archived(repo):
    """True only if GitHub explicitly reports the repository as archived."""
    try:
        out = retry.sh(["gh", "repo", "view", repo, "--json", "isArchived", "--jq", ".isArchived"], check=True)
    except (RuntimeError, OSError):
        return False
    return out.strip().lower() == "true"


def _repo_meta(repo):
    """Return (is_private, is_archived) from GitHub, reusing writes.is_private so visibility guards stay shared."""
    return writes.is_private(repo), _is_archived(repo)


def _visibility_cached(repos):
    """Map repo -> (is_private, is_archived) using a 24h state cache (read-only status/listing; writes.py always re-checks live)."""
    cache_file = config.state_dir() / "visibility-cache.json"
    now = __import__("time").time()
    cached = read_json(cache_file, {})
    result, missing = {}, []
    for r in repos:
        entry = cached.get(r.lower())
        if isinstance(entry, dict) and now - float(entry.get("at") or 0) < 86400 and "private" in entry and "archived" in entry:
            result[r] = (bool(entry["private"]), bool(entry["archived"]))
        else:
            missing.append(r)
    if missing:
        with ThreadPoolExecutor(8) as pool:
            fetched = list(pool.map(_repo_meta, missing))
        for r, (is_priv, is_arch) in zip(missing, fetched):
            result[r] = (bool(is_priv), bool(is_arch))
            cached[r.lower()] = {"private": bool(is_priv), "archived": bool(is_arch), "at": now}
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(cached, indent=1))
            os.replace(tmp, cache_file)
        except OSError:
            pass
    return [result[r] for r in repos]


def repositories(include_public=False, include_archived=False):
    """{"owner/name": {dir, test, tests, manual_merge, private}}, hand-written entries first. Private repositories
    plus public repositories explicitly opted in by the owner (or all discovered public repos when include_public=True).
    Archived repositories are skipped unless include_archived=True."""
    hand, auto = files()
    out = read_json(hand, {})
    known = {k.lower() for k in out}
    out.update({k: v for k, v in read_json(auto, {}).items() if k.lower() not in known})
    # Also include any repository explicitly opted in via choices_file (e.g. public tools or work repos)
    on, _ = _pair("loop", "on", "off")
    opted = set(on) | {k for k, v in _repo_overrides().items() if v.get("mode") in ("auto-merge", "pr-only")}
    for full in sorted(opted):
        if full not in known:
            orig = next((x for x in ((_choices().get("loop") or {}).get("on") or []) if x.lower() == full), None)
            if not orig:
                orig = next((k for k in ((_choices().get("loop") or {}).get("repos") or {}) if k.lower() == full), full)
            d = config.clone_path(orig)
            if os.path.isdir(os.path.join(d, ".git")):
                out[orig] = {"dir": d, "test": guess_test(d)}
                known.add(full)
    meta = _visibility_cached(list(out.keys()))
    kept = {}
    for (k, v), (is_priv, is_arch) in zip(out.items(), meta):
        if is_arch and not include_archived:
            continue
        if is_priv or include_public or is_public_opted_in(k):
            kept[k] = {**v, "private": is_priv}
    return kept


def clone_of(repo, cfg):
    return os.path.expanduser(cfg.get("dir") or config.clone_path(repo))


TEST = re.compile(r"(^|/)(tests?/|test_[^/]*$|conftest\.py$|[^/]*_test\.\w+$|[^/]*\.test\.\w+$|selftest[^/]*$)")
DEPLOYS = re.compile(r"deploy|pages|ftp|rsync|scp\b|ssh|wrangler|vercel|netlify|publish|release|upload", re.I)


def guess_test(d):
    """Detect pytest (via uv) or vitest (via local node_modules symlink), else "" (built-in runner of checks.py)."""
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
    pkg = Path(d) / "package.json"
    vitest_mjs = Path(d) / "node_modules" / "vitest" / "vitest.mjs"
    if "package.json" in names and pkg.is_file() and vitest_mjs.is_file():
        try:
            script = str((json.loads(pkg.read_text()).get("scripts") or {}).get("test") or "").strip()
        except (OSError, ValueError):
            script = ""
        m = re.fullmatch(r"vitest(?:\s+run)?(?:\s+(.+))?", script)
        if m:
            extra = f" {m.group(1).strip()}" if m.group(1) and m.group(1).strip() else ""
            nm = shlex.quote(str(Path(d) / "node_modules"))
            return f"[ -e node_modules ] || ln -s {nm} node_modules && node node_modules/vitest/vitest.mjs run{extra}"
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
