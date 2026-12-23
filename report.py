#!/usr/bin/env python3
"""Review queue: gather the results.jsonl files of one day into a Markdown page for a person to check.

    report.py [YYYY-MM-DD]   -> <runs_dir>/queue-<date>.md
"""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
from triage import CLOSING  # noqa: E402


def score(r):
    return int(r.get("verdict", {}).get("close_score", 0) or 0)


def read_results(runs, day):
    """One entry per issue: the last line written for it wins."""
    rows = []
    for f in sorted(runs.glob(f"{day}-*/results.jsonl")):
        repo = f.parent.name[len(day) + 1:].replace("_", "/", 1)
        seen = {}
        for line in f.read_text().splitlines():
            r = json.loads(line)
            seen[r["n"]] = r
        rows += [{**r, "repo": repo} for r in seen.values()]
    return rows


def render(rows, day):
    def verdict(r):
        return r.get("verdict", {}).get("verdict")

    disputed = [r for r in rows if not r.get("closable") and verdict(r) in CLOSING and score(r) >= 80]
    groups = {
        "To close (both passes agree)": [r for r in rows if r.get("closable")],
        "To decide (the counter-argument says keep)": disputed,
        "Partial": [r for r in rows if verdict(r) == "partial"],
        "Not started": [r for r in rows if verdict(r) == "not_started"],
        "Unclear or low score": [r for r in rows if verdict(r) in ("unclear", *CLOSING) and not r.get("closable")
                                 and r not in disputed],
        "Errors": [r for r in rows if "error" in r],
    }
    out = [f"# Issue triage queue ({day})", "",
           f"{len(rows)} issues triaged, nothing changed on GitHub. " +
           " | ".join(f"{k.split(' (')[0]}: {len(v)}" for k, v in groups.items()), ""]
    for title, items in groups.items():
        if not items:
            continue
        out += [f"## {title} ({len(items)})", ""]
        for r in sorted(items, key=lambda r: (-score(r), r["repo"], r["n"])):
            link = f"[{r['repo']}#{r['n']}](https://github.com/{r['repo']}/issues/{r['n']})"
            if "error" in r:
                out.append(f"- {link}: {r['error']}")
                continue
            v = r["verdict"]
            out.append(f"- {link} **{v.get('verdict')} {score(r)}** {r['title']}  ")
            out.append(f"  {v.get('reason', '')}")
            if v.get("remaining"):
                out.append(f"  Remaining: {v['remaining']}")
            if r.get("counter"):
                side = "keep" if r["counter"].get("keep") else "close"
                out.append(f"  Counter-argument ({side}): {r['counter'].get('reason', '')}")
        out.append("")
    return "\n".join(out)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    day = argv[0] if argv else str(date.today())
    runs = config.runs_dir()
    runs.mkdir(parents=True, exist_ok=True)
    dest = runs / f"queue-{day}.md"
    dest.write_text(render(read_results(runs, day), day))
    print(dest)


if __name__ == "__main__":
    main()
