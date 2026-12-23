#!/usr/bin/env python3
"""Closest issues by embedding: find duplicates before filing an issue, and during triage (triage.py).

    similar.py "title" ["body"] [--repo owner/name] [-k 5] [--json] [--no-update]
    similar.py --update [--full]       # refresh the index only

Index: open issues plus those closed in the last closed_days days, for the configured owners, title and start of the
body, stored in SQLite. Updates are incremental (number and updatedAt: only changed text is embedded again). The index
is refreshed by this command and by triage.py when it is more than 10 minutes old.
If the embedding endpoint or GitHub is down, the existing index is used as it is; with no index, exit code 2, so that a
caller can fall back to `gh issue list --search`.
"""
import argparse
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
from array import array
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import retry  # noqa: E402

MAX_BODY = 1500        # characters of the body that are embedded (about 500 tokens)
NO_BODY_MARGIN = 0.02  # scores are lower for a title alone, so the threshold is lowered by this much
FRESH_S = 600          # seconds before the index is refreshed again
BATCH = 16


class Unavailable(RuntimeError):
    """Embedding endpoint or GitHub unreachable."""


def settings():
    return config.load()["embeddings"]


def open_db():
    path = Path(config.load()["output"]["index_db"]).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.executescript("""
        create table if not exists issues(repo text, number integer, title text, body text, state text, url text,
            updated_at text, closed_at text, text_hash text, vec blob, primary key(repo, number));
        create table if not exists meta(k text primary key, v text);""")
    return db


def issue_text(title, body):
    """Title and start of the body. Template headings and checkboxes are shared noise."""
    body = re.sub(r"(?m)^#{1,6} .*$|^- \[[ x]\] ", "", body or "")
    body = re.sub(r"```.*?```", " ", body, flags=re.S)
    body = re.sub(r"\s+", " ", body).strip()
    return f"{title.strip()}. {body[:MAX_BODY]}"


def embed(texts):
    """Normalised vectors (array('f')). Raises Unavailable if the endpoint does not answer."""
    cfg, out = settings(), []
    for i in range(0, len(texts), BATCH):
        batch = [cfg["prefix"] + t for t in texts[i:i + BATCH]]
        try:
            data = retry.post_json(cfg["url"].rstrip("/") + "/embeddings", {"model": cfg["name"], "input": batch},
                                   config.headers("embeddings"), 120)["data"]
            for d in sorted(data, key=lambda d: d["index"]):
                v = d["embedding"]
                norm = math.sqrt(sum(x * x for x in v)) or 1.0
                out.append(array("f", (x / norm for x in v)))
        except Exception as ex:
            raise Unavailable(f"embedding unavailable ({str(ex)[:150]})") from ex
    return out


def gh_search(owner, extra):
    cmd = ["gh", "search", "issues", "--owner", owner, "--limit", "1000", "--json",
           "number,title,body,state,updatedAt,closedAt,repository,url"] + extra
    try:
        found = json.loads(retry.sh(cmd, check=True) or "[]")
    except (RuntimeError, ValueError) as ex:
        raise Unavailable(f"gh search issues {owner}: {str(ex)[:150]}") from ex
    if len(found) >= 1000:
        print(f"WARNING {owner}: 1000 results, the list may be truncated", file=sys.stderr)
    return found


def update(full=False, db=None, source=None):
    """Refresh the index; returns (added or changed, removed). `source(owner, extra)` can be injected by tests."""
    source = source or gh_search
    db = db or open_db()
    cfg, github = settings(), config.load()["github"]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=github["closed_days"])).strftime("%Y-%m-%d")
    last = db.execute("select v from meta where k='last_update'").fetchone()
    start = time.time()
    if full or not last:
        queries = [["--state", "open"], ["--state", "closed", "--closed", f">={cutoff}"]]
    else:   # one day of margin, for a close or an edit made just before the previous update
        since = (datetime.fromisoformat(last[0]) - timedelta(days=1)).strftime("%Y-%m-%d")
        queries = [["--updated", f">={since}"]]
    received = {}
    for owner in github["owners"]:
        for extra in queries:
            for t in source(owner, extra):
                received[(t["repository"]["nameWithOwner"], t["number"])] = t
    known = {(r, n): (u, h) for r, n, u, h in db.execute("select repo, number, updated_at, text_hash from issues")}
    todo = []
    for (repo, n), t in received.items():
        if t["state"] == "closed" and (t["closedAt"] or "")[:10] < cutoff:
            continue
        text = issue_text(t["title"], t["body"])
        h = hashlib.sha1((cfg["name"] + cfg["prefix"] + text).encode()).hexdigest()
        if known.get((repo, n)) != (t["updatedAt"], h):
            todo.append((repo, n, t, text, h))
    # an issue whose text did not change keeps its vector (label, comment, transfer)
    vectors = {h: v for h, v in db.execute("select text_hash, vec from issues")}
    for i in range(0, len(todo), 64):
        chunk = todo[i:i + 64]
        needed = [x for x in chunk if x[4] not in vectors]
        for x, v in zip(needed, embed([x[3] for x in needed])):
            vectors[x[4]] = v.tobytes()
        for repo, n, t, text, h in chunk:
            db.execute("insert or replace into issues values(?,?,?,?,?,?,?,?,?,?)",
                       (repo, n, t["title"], (t["body"] or "")[:MAX_BODY], t["state"], t["url"], t["updatedAt"],
                        t["closedAt"] if t["state"] == "closed" else None, h, vectors[h]))
        db.commit()
    removed = db.execute("delete from issues where state='closed' and substr(closed_at,1,10) < ?", (cutoff,)).rowcount
    if full or not last:   # full list of open issues received: a missing open issue was deleted or transferred
        still_open = {k for k, t in received.items() if t["state"] == "open"}
        for repo, n in db.execute("select repo, number from issues where state='open'").fetchall():
            if (repo, n) not in still_open:
                db.execute("delete from issues where repo=? and number=?", (repo, n))
                removed += 1
    db.execute("insert or replace into meta values('last_update', ?)",
               (datetime.fromtimestamp(start, timezone.utc).isoformat(),))
    db.commit()
    return len(todo), removed


def refresh(db=None):
    """Update the index if it is stale. Never raises: returns a warning, or ''."""
    if not settings()["url"]:
        return ""
    try:
        db = db or open_db()
        last = db.execute("select v from meta where k='last_update'").fetchone()
        if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last[0])).total_seconds() < FRESH_S:
            return ""
        update(False, db)
        return ""
    except Exception as ex:   # locked or unreadable database, endpoint down: triage goes on without
        return f"similar-issues index not updated: {str(ex)[:150]}"


def closest(vec, db=None, k=5, repo=None, exclude=None):
    """The k issues closest to `vec` (normalised): [(score, repo, number, title, state, url, body)]."""
    db = db or open_db()
    res = []
    for r, n, title, body, state, url, blob in db.execute(
            "select repo, number, title, body, state, url, vec from issues"):
        if (repo and r.lower() != repo.lower()) or (exclude and (r, n) == exclude):
            continue
        v = array("f")
        v.frombytes(blob)
        res.append((sum(a * b for a, b in zip(vec, v)), r, n, title, state, url, body))
    return sorted(res, key=lambda x: -x[0])[:k]


def dossier_section(repo, n, title, body, k=5):
    """Text added to a dossier: the k neighbours of the issue, all repositories. '' when unavailable."""
    if not settings()["url"]:
        return ""
    try:
        db = open_db()
        if not db.execute("select 1 from issues limit 1").fetchone():
            return ""
        (vec,) = embed([issue_text(title, body)])
        found = closest(vec, db, k, exclude=(repo, n))
    except Exception:
        return ""
    lines = []
    for s, r, number, other, state, url, text in found:
        elsewhere = "" if r.lower() == repo.lower() else f" [other repository: {r}]"
        excerpt = re.sub(r"[ \n]+", " ", re.sub(r"(?m)^#{1,6} ", "", text))[:240]
        lines.append(f"- {s:.2f} {state.upper()} #{number}{elsewhere} {other}\n    {url}\n    {excerpt}")
    return ("## Closest issues by meaning (embeddings, score 0-1)\n"
            f"Probable duplicate: score >= {settings()['duplicate_threshold']:.2f} IN THE SAME REPOSITORY, to be "
            "checked in the text. A high score in another repository is usually a twin issue (same template, another "
            "target), not a duplicate; so are two automatic alerts of the same shape about different targets. Only an "
            "issue of this list may be cited as a duplicate, with its number.\n") + "\n".join(lines)


def main(argv=None):
    a = argparse.ArgumentParser(description="Closest GitHub issues by meaning.")
    a.add_argument("title", nargs="?")
    a.add_argument("body", nargs="?", default="")
    a.add_argument("--repo", help="search this repository only")
    a.add_argument("-k", type=int, default=5, help="number of results")
    a.add_argument("--json", action="store_true")
    a.add_argument("--no-update", action="store_true", help="leave the index as it is")
    a.add_argument("--update", action="store_true", help="refresh the index and stop")
    a.add_argument("--full", action="store_true", help="with --update: read everything, not only the changes")
    o = a.parse_args(argv)
    if not settings()["url"]:
        print("ERROR no embedding endpoint: set [embeddings] url in config.toml", file=sys.stderr)
        return 2
    db = open_db()
    if o.update:
        try:
            added, removed = update(o.full, db)
        except Unavailable as ex:
            print(f"ERROR {ex}", file=sys.stderr)
            return 2
        n = db.execute("select count(*) from issues").fetchone()[0]
        print(f"index: {n} issues ({added} added or changed, {removed} removed)")
        return 0
    if not o.title:
        a.error("title required")
    if not o.no_update:
        warning = refresh(db)
        if warning:
            print(f"WARNING {warning}", file=sys.stderr)
    if not db.execute("select 1 from issues limit 1").fetchone():
        print("ERROR empty index: use a keyword search (gh issue list --search)", file=sys.stderr)
        return 2
    try:
        (vec,) = embed([issue_text(o.title, o.body)])
    except Unavailable as ex:
        print(f"ERROR {ex}: use a keyword search (gh issue list --search)", file=sys.stderr)
        return 2
    found = closest(vec, db, o.k, o.repo)
    threshold = settings()["duplicate_threshold"] - (0 if o.body else NO_BODY_MARGIN)

    def probable(s, r):    # a high score outside the targeted repository is almost always a twin issue
        return s >= threshold and (not o.repo or r.lower() == o.repo.lower())

    if o.json:
        print(json.dumps([{"score": round(s, 3), "repo": r, "number": n, "title": t, "state": e, "url": u,
                           "probable_duplicate": probable(s, r)} for s, r, n, t, e, u, _ in found],
                         ensure_ascii=False, indent=1))
        return 0
    for s, r, n, t, e, u, _ in found:
        print(f"{s:.2f} {'PROBABLE DUPLICATE' if probable(s, r) else '':<18} {e:<6} {r}#{n}  {t[:80]}\n     {u}")
    if not found:
        print("no issue in the index" + (f" for {o.repo}" if o.repo else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
