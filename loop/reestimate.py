#!/usr/bin/env python3
"""Estimate again, with today's engine, the open issues already triaged but not handled, from their latest archived
dossier (no new triage, the repository is not touched). Resumes where it stopped.

    reestimate.py [owner/name#n ...] [--limit N] [--out effort-<day>-again.jsonl]
"""
import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
import estimate  # noqa: E402
import retry  # noqa: E402
from loop import settings, state  # noqa: E402


def latest_dossiers():
    """{repo: {n: (run folder, triage result)}}."""
    found = {}
    for f in sorted(config.runs_dir().glob("20??-??-??-*/*.json"), key=lambda f: (f.stat().st_mtime, f.name)):
        if not f.stem.isdigit() or not (f.parent / f"{f.stem}.dossier.md").exists():
            continue
        result = settings.read_json(f, None)
        if result is not None:
            found.setdefault(f.parent.name[11:].replace("_", "/", 1), {})[int(f.stem)] = (f.parent, result)
    return found


def main(argv=None):
    a = argparse.ArgumentParser(description="Estimate the open issues again with today's engine.")
    a.add_argument("only", nargs="*", help="owner/name#n")
    a.add_argument("--limit", type=int, default=0)
    a.add_argument("--out")
    o = a.parse_args(argv)
    runs = config.runs_dir()
    out_file = runs / (o.out or f"effort-{date.today()}-again-{datetime.now():%H%M%S}.jsonl")
    done = set()
    if out_file.exists():
        for line in out_file.read_text().splitlines():
            try:
                e = json.loads(line)
                if "agent_ready" in e:
                    done.add(f"{e['repo']}#{e['n']}")
            except (ValueError, KeyError):
                pass
    everything, known, dossiers, todo = state.load(), state.estimates(), latest_dossiers(), []
    repos = settings.repositories()
    for repo in repos:
        if settings.outside(repo):
            continue
        try:
            issues = json.loads(retry.sh(["gh", "issue", "list", "--repo", repo, "--state", "open", "--limit", "500",
                                          "--json", "number"], check=True) or "[]")
        except (RuntimeError, ValueError) as ex:
            print(f"issues of {repo} unreadable: {str(ex)[:120]}", file=sys.stderr)
            continue
        for i in issues:
            n, key = i["number"], f"{repo}#{i['number']}"
            status = (everything.get(key) or {}).get("status", "")
            got = dossiers.get(repo, {}).get(n)
            if (o.only and key not in o.only) or key in done or status in state.DONE | {"changes"} \
                    or status.startswith("handled") or not got:
                continue
            if got[1].get("verdict", {}).get("verdict") not in ("partial", "not_started", "unclear"):
                continue
            todo.append((int((known.get((repo, n)) or {}).get("difficulty") or 9), repo, n, got))
    todo.sort()
    todo = todo[:o.limit] if o.limit else todo
    print(f"{len(todo)} issue(s) to estimate again ({len(done)} already in {out_file.name})", flush=True)
    runs.mkdir(parents=True, exist_ok=True)
    failed = []
    with open(out_file, "a") as out:
        for _, repo, n, (run, result) in todo:
            tests, cfg = estimate.repo_tools(settings.clone_of(repo, repos[repo]))
            dossier = (run / f"{n}.dossier.md").read_text()[:35000]      # the issue is first, the diffs last
            estimate.estimate(repo, result, run, estimate.context(dossier, result, tests, cfg), out, failed)


if __name__ == "__main__":
    main()
