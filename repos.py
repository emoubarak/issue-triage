#!/usr/bin/env python3
"""Print "owner/name path" for every repository of the configured owners that has open issues and a local clone."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import retry  # noqa: E402


def main():
    github = config.load()["github"]
    if not github["owners"]:
        sys.exit("no owners configured: copy config.example.toml to config.toml")
    repos = set()
    for owner in github["owners"]:
        out = retry.sh(["gh", "search", "issues", "--owner", owner, "--state", "open", "--limit", "1000", "--json",
                        "repository"], check=True)
        repos |= {i["repository"]["nameWithOwner"] for i in json.loads(out or "[]")}
    skip = {r.lower() for r in github["skip"]}
    for repo in sorted(repos):
        if repo.lower() in skip:
            print(f"# {repo}: skipped by configuration")
            continue
        path = config.clone_path(repo)
        print(f"{repo} {path}" if os.path.isdir(path) else f"# {repo}: no local clone at {path}")


if __name__ == "__main__":
    main()
