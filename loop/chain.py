"""Ordered model chains (primary + fallbacks) for the fix loop and pull request reviews.

Entry syntax (comma-separated, same convention as agentdesk's DASH_AGENT_CHAIN, plus `local`):
    local[:<model>]                      configured local runner ([loop.fix])
    agy[:<model>[:<thinking>]]           Antigravity CLI (`agy`)
    claude:<model>[:<effort>]            Claude Code CLI (`claude -p`), file tools only
    codex:<model>[:<effort>]             OpenAI Codex CLI (`codex exec`), ChatGPT login, sandboxed shell
    grok:<model>[:<effort>]              Grok Build CLI (`grok -p`), Grok or X login, sandboxed
    opencode[:<provider/model[#think]>]  OpenCode CLI (`opencode run --standalone`)
    <provider/model[#think]>             shorthand for OpenCode (e.g. opencode-go/muse-ember-1.1#high)

Chains are read live from the choices file (`ui.loop`) when present, falling back to `[loop]` in config.toml.
"""
import json
import os
import re
import shutil
from datetime import date
from pathlib import Path

import config
from loop import settings, state

HERE = Path(__file__).resolve().parent.parent
ENTRY_RX = re.compile(
    r"^(local(:[\w.\-]+)?|agy(:[\w.\-]+(:[\w\-]+)?)?|(?:claude|codex|grok):[\w.\-]+(:[\w\-]+)?|opencode(:[\w.\-/:~#]+)?|[\w.\-]+/[\w.\-/:~#]+)$"
)


def parse(text):
    """Comma-separated chain string -> list of dicts {kind, model, thinking, raw}."""
    out = []
    if not text:
        return out
    items = text if isinstance(text, (list, tuple)) else str(text).split(",")
    for raw in items:
        e = str(raw).strip()
        if not e:
            continue
        if e == "local" or e.startswith("local:"):
            out.append({"kind": "local", "model": e[6:] if e.startswith("local:") else "", "thinking": "", "raw": e})
        elif e == "agy" or e.startswith("agy:"):
            rest = e[4:] if e.startswith("agy:") else ""
            model, _, thinking = rest.partition(":")
            out.append({"kind": "agy", "model": model, "thinking": thinking, "raw": e})
        elif e.startswith(("claude:", "codex:", "grok:")):
            kind, _, rest = e.partition(":")
            model, _, thinking = rest.partition(":")
            out.append({"kind": kind, "model": model, "thinking": thinking, "raw": e})
        elif e == "opencode" or e.startswith("opencode:"):
            body = e[9:] if e.startswith("opencode:") else ""
            model, _, thinking = body.partition("#")
            out.append({"kind": "opencode", "model": body or model, "thinking": thinking, "raw": e})
        elif "/" in e:
            model, _, thinking = e.partition("#")
            out.append({"kind": "opencode", "model": e, "thinking": thinking, "raw": e})
    return out


def is_frontier(entry):
    return bool(entry) and entry.get("kind") != "local"


def has_frontier(entries):
    return any(is_frontier(e) for e in (entries or ()))


def _loop_ui():
    return settings._choices().get("loop") or {}


def _repo_ui(repo):
    repos = _loop_ui().get("repos") or {}
    if not repo or not isinstance(repos, dict):
        return {}
    low = repo.lower()
    for k, v in repos.items():
        if k.lower() == low and isinstance(v, dict):
            return v
    return {}


def fix_chain(repo=None, hard=False):
    """Effective fix chain for `repo`: per-repo UI override -> global UI -> config.toml [loop] fix_chain.
    `hard` (difficulty 3 and more): fix_hard_chain when one is set and the repository has no chain of its own."""
    own = _repo_ui(repo).get("fix_chain")
    raw = own or (hard and (_loop_ui().get("fix_hard_chain") or settings.loop().get("fix_hard_chain"))) or (
        _loop_ui().get("fix_chain") or settings.loop().get("fix_chain") or "")
    return parse(raw)


def triage_chain():
    return parse(_loop_ui().get("triage_chain") or settings.loop().get("triage_chain") or "")


def entry_name(entry):
    """The model name an attempt records for this entry (see fix_command_spec)."""
    kind, model = entry.get("kind"), entry.get("model") or ""
    return model if kind == "opencode" else f"{kind}:{model}" if kind in ("claude", "codex", "grok", "agy") else ""


def author_last(entries, model):
    """A model reviews its own fix only when no other model of the chain answers: its entries go last."""
    author = str(model or "").partition("#")[0]
    return sorted(entries, key=lambda e: bool(author) and entry_name(e).partition("#")[0] == author)


def review_chains(repo=None):
    """(first_entries, second_entries) from UI override or config.toml."""
    ru, lu, cfg = _repo_ui(repo), _loop_ui(), settings.loop()
    first = ru.get("review_first_chain") or lu.get("review_first_chain") or cfg.get("review_first_chain") or ""
    second = ru.get("review_second_chain") or lu.get("review_second_chain") or cfg.get("review_second_chain") or ""
    return parse(first), parse(second)


def frontier_daily_limit():
    """Max non-local fix attempts per day (0 = unlimited). Default 5."""
    val = _loop_ui().get("frontier_daily_limit")
    if val is None or val == "":
        val = settings.loop().get("frontier_daily_limit", 5)
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 5


def _usage_file():
    return config.runs_dir() / "frontier-usage.json"


def frontier_used_today():
    data = settings.read_json(_usage_file(), {})
    return int(data.get(date.today().isoformat(), 0))


def frontier_allowed():
    """True if another non-local fix attempt is within today's daily budget."""
    limit = frontier_daily_limit()
    return limit == 0 or frontier_used_today() < limit


def record_frontier(dry=False):
    if dry:
        return
    today = date.today().isoformat()
    with state.locked("frontier-usage.json.lock"):
        data = settings.read_json(_usage_file(), {})
        # keep last 14 days
        recent = {k: v for k, v in sorted(data.items())[-14:]}
        recent[today] = int(recent.get(today, 0)) + 1
        state.write_json(_usage_file(), recent)


def select_fix_entries(repo, difficulty=1, skip_local=False, after=None):
    """Ordered fix entries to try for a ticket. Difficulty 1-2 takes the easy chain, 3 and more the hard one; without
    a hard chain it takes the cloud entries of the easy one. `skip_local` drops local entries. `after`: the model
    whose attempt failed, so the next one starts one step further (past the easy chain, on the hard one; past the
    last entry, the last one again). Respects the daily frontier budget."""
    hard = difficulty is not None and int(difficulty) >= 3
    entries = fix_chain(repo, hard)
    if not entries:
        return [{"kind": "local", "model": "", "thinking": "", "raw": "local"}]
    own_hard = hard and entries != fix_chain(repo)

    def usable(items):
        if skip_local or (hard and not own_hard):
            return [e for e in items if is_frontier(e)] or items
        return list(items)

    ordered = usable(entries)
    if after:
        # the ladder a failed ticket climbs: its chain, then for an easy one what the hard chain adds
        ladder = list(ordered)
        if not hard:
            known = {entry_name(e) for e in entries}
            up = [e for e in fix_chain(repo, True) if is_frontier(e) and entry_name(e) not in known]
            ladder = [e for e in ladder if is_frontier(e)] + up or ordered
        names = [entry_name(e) for e in ladder]
        ordered = (ladder[names.index(after) + 1:] or ladder[-1:]) if after in names else ladder
    if not frontier_allowed():
        ordered = [e for e in ordered if not is_frontier(e)]
    return ordered


def _opencode_bin():
    local = Path.home() / ".opencode/bin/opencode"
    return os.environ.get("OPENCODE") or (str(local) if local.exists() else shutil.which("opencode") or "opencode")


def _agy_bin():
    local = Path.home() / ".local/bin/agy"
    return os.environ.get("AGY") or (str(local) if local.exists() else shutil.which("agy") or "agy")


def _claude_bin():
    local = Path.home() / ".local/bin/claude"
    return os.environ.get("CLAUDE") or (str(local) if local.exists() else shutil.which("claude") or "claude")


def _agent_spec(mode, entry):
    """Codex and Grok: one adapter each, for both roles, that brings its own sandbox."""
    command = [str(HERE / "adapters" / f"{entry['kind']}_agent.py"), mode, entry["model"]]
    return {"type": "command", "command": command + ([entry["thinking"]] if entry.get("thinking") else []),
            "name": f"{entry['kind']}:{entry['model']}"}


def reviewer_spec(entry):
    """Turn one chain entry into an engine dict accepted by loop/review.py (read-only adapter)."""
    kind = entry.get("kind")
    model = entry.get("model") or ""
    if kind == "opencode" and "/" in model:
        adapter = str(HERE / "adapters" / "opencode_reviewer.py")
        return {
            "type": "command",
            "command": ["env", "OPENCODE_BRIDGE=0", "OPENCODE_CONTEXTE_REEL=0", adapter, model],
            "name": model,
        }
    if kind == "claude" and model:
        thinking = entry.get("thinking")
        return {
            "type": "command",
            "command": [str(HERE / "adapters" / "claude_reviewer.py"), model, *([thinking] if thinking else [])],
            "name": f"claude:{model}",
        }
    if kind in ("codex", "grok") and model:
        return _agent_spec("review", entry)
    if kind == "agy" and model:
        adapter = str(HERE / "adapters" / "agy_reviewer.py")
        full = f"{model}-{entry['thinking']}" if entry.get("thinking") and not model.endswith(f"-{entry['thinking']}") else model
        return {
            "type": "command",
            "command": [adapter, full],
            "name": f"agy:{full}",
        }
    return None


def chain_to_reviewer(entries):
    """Build a nested {..., fallback: {...}} reviewer spec from a list of chain entries."""
    specs = [s for e in (entries or ()) if (s := reviewer_spec(e))]
    if not specs:
        return {}
    head = specs[-1]
    for prev in reversed(specs[:-1]):
        head = {**prev, "fallback": head}
    return head


def fix_command_spec(entry, workdir):
    """Turn a non-local chain entry into an engine dict for `loop/agent.py` (coding inside `workdir`)."""
    kind = entry.get("kind")
    model = entry.get("model") or ""
    if kind == "opencode" and "/" in model:
        return {
            "type": "command",
            "command": ["env", "OPENCODE_BRIDGE=0", "OPENCODE_CONTEXTE_REEL=0",
                        _opencode_bin(), "run", "--standalone", "--auto", "--format", "json", "--archived",
                        "-m", model, "{prompt}"],
            "name": model,
        }
    if kind == "claude" and model:
        # No shell: these attempts may run without bubblewrap, and the loop replays the tests itself.
        cmd = ["env", "-u", "ANTHROPIC_API_KEY", "-u", "ANTHROPIC_AUTH_TOKEN", "-u", "ANTHROPIC_BASE_URL",
               _claude_bin(), "-p", "--model", model, "--output-format", "text", "--restricted", "--safe-mode",
               "--strict-mcp-config", "--tools", "Read,Edit,Write,Glob,Grep", "--permission-mode", "acceptEdits",
               "--permission-prompts", "none", "--no-session-persistence"]
        if entry.get("thinking"):
            cmd += ["--effort", entry["thinking"]]
        return {"type": "command", "command": cmd, "name": f"claude:{model}"}
    if kind in ("codex", "grok") and model:
        return _agent_spec("fix", entry)
    if kind == "agy":
        cmd = [_agy_bin(), "-p", "{prompt}", "--output-format", "text",
               "--dangerously-skip-permissions", "--disable-slash-commands",
               "--settings", json.dumps({"trustedWorkspaces": [os.path.realpath(workdir)]})]
        if model:
            cmd += ["--model", model]
        if entry.get("thinking"):
            cmd += ["--effort", entry["thinking"]]
        return {
            "type": "command",
            "command": cmd,
            "name": f"agy:{model or 'default'}",
        }
    return None
