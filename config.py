"""Configuration: built-in defaults, overridden by config.toml (or the file named by ISSUE_TRIAGE_CONFIG)."""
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
    "output": {"runs_dir": "runs", "index_db": "~/.local/share/issue-triage/similar.sqlite"},
}


@cache
def load():
    named = os.environ.get("ISSUE_TRIAGE_CONFIG")
    path = Path(named) if named else HERE / "config.toml"
    if named and not path.exists():
        raise SystemExit(f"configuration file not found: {path}")
    data = tomllib.loads(path.read_text()) if path.exists() else {}
    return {section: {**values, **data.get(section, {})} for section, values in DEFAULTS.items()}


def runs_dir():
    """Where dossiers and verdicts are written. A relative path is relative to the project folder."""
    return HERE / Path(load()["output"]["runs_dir"]).expanduser()


def clone_path(repo):
    """Local clone of "owner/name"."""
    clones = load()["clones"]
    path = clones["paths"].get(repo) or os.path.join(clones["root"], *repo.split("/"))
    return os.path.expanduser(path)


def headers(section):
    """HTTP headers for the [model] or [embeddings] endpoint."""
    out = {"Content-Type": "application/json"}
    var = load()[section]["api_key_env"]
    if var and os.environ.get(var):
        out["Authorization"] = f"Bearer {os.environ[var]}"
    return out
