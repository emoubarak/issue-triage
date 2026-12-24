"""Configuration: built-in defaults, overridden by config.toml (or the file named by ISSUE_TRIAGE_CONFIG)."""
import json
import os
import tomllib
from functools import cache
from pathlib import Path

HERE = Path(__file__).resolve().parent

DEFAULTS = {
    "github": {"owners": [], "skip": [], "closed_days": 90},
    "clones": {"root": "~/src", "paths": {}},
    "model": {"url": "http://127.0.0.1:8080/v1", "name": "local-model", "api_key_env": "",
              "extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
    "embeddings": {"url": "", "name": "embeddinggemma", "api_key_env": "",
                   "prefix": "task: sentence similarity | query: ", "duplicate_threshold": 0.92},
    "close": {"repos": []},
    # triage and estimates: [model] above, or any command line agent here ({type = "command", command = [...]})
    "engine": {},
    "loop": {
        "repos_file": "repos.json", "never": [], "exclude_orgs": [], "exclude_repos": [], "choices_file": "",
        "discover": False, "clone_root": "", "label": "agent-local", "go_label": "needs-go", "legacy_review_label": "",
        "signature": "Written by issue-triage", "legacy_signatures": [], "legacy_markers": [],
        "max_code_lines": 400, "max_doc_lines": 100, "max_merge_lines": 200, "error_days": 3,
        "sensitive": r"(^|/)\.github/workflows/|(^|/)\.claude/|(^|/)(CLAUDE|AGENTS)\.md$|(^|/)systemd/|\.(timer|service)$|cron",
        "real_send": r"publi(er|cation|sh)|poster|telegram|smtp|mail|payment|paiement|stripe|billing|invoice|send",
        "pause_command": [], "busy_lock": "", "summary_file": "", "workdir": "",
        # fix: {type = "command", command = [...]} run in an isolated copy, or {type = "runner", command = [...]}
        "fix": {"type": "", "command": [], "time_limit": 1500, "sandbox": "auto", "writable": []},
        "review": {"first": {}, "second": {}, "sandbox": "auto", "writable": [], "timeout": 1200},
        "gate": {"ready": [], "watch": []},
    },
    "output": {"runs_dir": "runs", "index_db": "~/.local/share/issue-triage/similar.sqlite"},
}


def config_path():
    """ISSUE_TRIAGE_CONFIG, else config.toml in ISSUE_TRIAGE_HOME, else in the clone (first layout) if it is there,
    else in ~/.config/issue-triage."""
    named = os.environ.get("ISSUE_TRIAGE_CONFIG")
    if named:
        return Path(named)
    home = os.environ.get("ISSUE_TRIAGE_HOME")
    if home:
        return Path(home).expanduser() / "config.toml"
    if (HERE / "config.toml").exists():
        return HERE / "config.toml"
    return Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "issue-triage" / "config.toml"


def base_dir():
    """Where relative paths of the configuration start: the instance folder."""
    return config_path().parent


def path(value):
    """A path written in the configuration."""
    return base_dir() / Path(value).expanduser()


def state_dir():
    """Where runs are kept when runs_dir is relative."""
    home = os.environ.get("ISSUE_TRIAGE_HOME")
    if home:
        return Path(home).expanduser()
    if config_path().parent == HERE:
        return HERE
    return Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "issue-triage"


@cache
def load():
    named = os.environ.get("ISSUE_TRIAGE_CONFIG")
    path = config_path()
    if named and not path.exists():
        raise SystemExit(f"configuration file not found: {path}")
    data = tomllib.loads(path.read_text()) if path.exists() else {}
    return {section: _merge(values, data.get(section, {})) for section, values in DEFAULTS.items()}


def _merge(defaults, given):
    """One level of nested tables (loop.fix, loop.review, loop.gate) keeps its defaults."""
    out = {**defaults, **given}
    for key, value in defaults.items():
        if isinstance(value, dict) and isinstance(given.get(key), dict):
            out[key] = {**value, **given[key]}
    return out


def runs_dir():
    """Where dossiers and verdicts are written. A relative path is relative to the instance folder."""
    return state_dir() / Path(load()["output"]["runs_dir"]).expanduser()


def clone_path(repo):
    """Local clone of "owner/name"."""
    clones = load()["clones"]
    given = json.loads(os.environ.get("ISSUE_TRIAGE_CLONES") or "{}")   # set by the loop for its own list
    path = given.get(repo) or clones["paths"].get(repo) or os.path.join(clones["root"], *repo.split("/"))
    return os.path.expanduser(path)


def headers(section):
    """HTTP headers for the [model] or [embeddings] endpoint."""
    out = {"Content-Type": "application/json"}
    var = load()[section]["api_key_env"]
    if var and os.environ.get(var):
        out["Authorization"] = f"Bearer {os.environ[var]}"
    return out
