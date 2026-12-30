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
    "model": {"url": "", "name": "", "api_key_env": "",
              "extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
    "embeddings": {"url": "", "name": "", "api_key_env": "",
                   "prefix": "task: sentence similarity | query: ", "duplicate_threshold": 0.92},
    "close": {"repos": []},
    # Optional hub-to-target routing: {"hub-owner/hub-repo": {"label": "owner/target-repo"}}
    "routes": {},
    # triage and estimates: [model] above, or any command line agent here ({type = "command", command = [...]})
    "engine": {},
    "loop": {
        "repos_file": "repos.json", "never": [], "exclude_orgs": [], "exclude_repos": [], "skip_labels": [], "choices_file": "",
        "discover": False, "clone_root": "", "label": "agent-local", "go_label": "needs-go", "legacy_review_label": "",
        "signature": "Written by issue-triage", "legacy_signatures": [], "legacy_markers": [],
        "max_code_lines": 400, "max_doc_lines": 100, "max_merge_lines": 200, "error_days": 3,
        "retry_cooldown_hours": 24, "retry_max_cycles": 3, "ci_watch": True,
        "waiting_alert_hour": 9,
        "sensitive": r"(^|/)\.github/workflows/|(^|/)\.claude/|(^|/)(CLAUDE|AGENTS)\.md$|(^|/)systemd/|\.(timer|service)$|cron",
        "real_send": r"envoi|factur|publi(er|cation|sh)|poster|telegram|smtp|mail|payment|paiement|stripe|billing|invoice|send",
        "pause_command": [], "busy_lock": "", "summary_file": "", "workdir": "",
        "fix_chain": "", "review_first_chain": "", "review_second_chain": "",
        "frontier_daily_limit": 5, "allow_public_opted_in": False, "external_pr_review": "private",
        # fix: {type = "command", command = [...]} run in an isolated copy, or {type = "runner", command = [...]}
        "fix": {"type": "", "command": [], "time_limit": 1500, "sandbox": "auto", "writable": []},
        "review": {"first": {}, "second": {}, "sandbox": "auto", "writable": [], "timeout": 1200},
        "gate": {"ready": [], "watch": []},
        "browser": {"admin_cmd": ""},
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
    out = {section: _merge(values, data.get(section, {})) for section, values in DEFAULTS.items()}
    chosen = out["engine"]
    if chosen.get("type") == "openai":
        out["model"] = {"url": chosen.get("base_url", ""), "name": chosen.get("model", ""),
                        "api_key_env": chosen.get("api_key_env", ""), "extra_body": chosen.get("extra_body", {})}
    _secrets()
    return out


def _secrets():
    """secrets.env next to the configuration (KEY=value lines). Project-scoped API keys override the generic shell env."""
    try:
        lines = (base_dir() / "secrets.env").read_text().splitlines()
    except OSError:
        return
    for line in lines:
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        if sep and key and not key.startswith(("#", "ISSUE_TRIAGE_ALLOW_")):
            k, v = key.strip(), value.strip().strip("\"'")
            if k.endswith("_API_KEY"):
                os.environ[k] = v
            else:
                os.environ.setdefault(k, v)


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
    expanded = os.path.expanduser(path)
    if not os.path.exists(expanded) and "/" in repo:
        owner, name = repo.split("/", 1)
        lower = os.path.expanduser(os.path.join(clones["root"], owner.lower(), name))
        if os.path.exists(lower):
            return lower
        # The clone can sit under a folder named after an older owner (a renamed GitHub account
        # keeps its local folder): accept it only when a single clone carries this repository name.
        found = [p for p in Path(os.path.expanduser(clones["root"])).glob(f"*/{name}") if p.is_dir()]
        if len(found) == 1:
            return str(found[0])
    return expanded


def route_target(repo, labels):
    """Target repository ("owner/name") when `repo` maps one of `labels` in [routes], else `repo`."""
    routes = load().get("routes") or {}
    table = routes.get(repo) or next((v for k, v in routes.items() if k.lower() == repo.lower()), None)
    if not isinstance(table, dict) or not labels:
        return repo
    lower_table = {str(k).lower(): str(v).strip() for k, v in table.items() if str(v).strip()}
    for label in labels:
        name = label.get("name") if isinstance(label, dict) else label
        if name and str(name).lower() in lower_table:
            return lower_table[str(name).lower()]
    return repo


def headers(section):
    """HTTP headers for the [model] or [embeddings] endpoint."""
    out = {"Content-Type": "application/json"}
    var = load()[section]["api_key_env"]
    if var and os.environ.get(var):
        out["Authorization"] = f"Bearer {os.environ[var]}"
    return out
