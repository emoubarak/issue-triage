#!/usr/bin/env python3
"""State of the fix loop as JSON, for a dashboard. Read only.

    status.py < repos.json      (optional JSON list of "owner/name" to describe)
"""
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from loop import chain, external, settings, state, tools  # noqa: E402


def last_run():
    for f in reversed(sorted(config.runs_dir().glob("loop-20*.md"))[-2:]):
        text = f.read_text(errors="replace")
        runs = list(re.finditer(r"(?m)^## Run of (\d\d)/(\d\d) (\d\d:\d\d)", text))
        if not runs:
            continue
        p, day = runs[-1], f.stem.removeprefix("loop-")
        end = re.search(r"(?m)^- end at (\d\d:\d\d)", text[p.end():])
        return {"started": f"{day}T{p[3]}", "running": not end, "ended": f"{day}T{end[1]}" if end else None}
    return None


def collect(asked=()):
    everything, repos = state.load(), settings.repositories()
    hand = {k.lower() for k in settings.read_json(settings.files()[0], {})}
    known = {k.lower(): (k, v) for k, v in repos.items()}
    ready = state.candidates(everything, repos)
    per = {}
    for e in ready:
        per[e["repo"].lower()] = per.get(e["repo"].lower(), 0) + 1
    on_switch, off_switch = settings._pair("loop", "on", "off")
    out = {}
    for full in asked or repos:
        f = full.lower()
        why = settings.excluded(full)
        if why is None and settings.hidden(full):
            why = "hidden"
        k, cfg = known.get(f, (None, {}))
        lists = ("never", "exclude_repos", "exclude_orgs")          # without the switches of the choices file
        _, repos_off, orgs_off = ({x.lower() for x in settings.loop()[name]} for name in lists)
        default_off = ("hidden" if settings.hidden(full) else "never" if f in settings.never() else
                       "excluded" if f in repos_off else "excluded organisation" if f.split("/")[0] in orgs_off else None)
        ov = settings.repo_override(full)
        out[full] = {"on": why is None, "reason": why, "default_off": default_off, "locked": why == "never",
                     "choice": "on" if f in on_switch else "off" if f in off_switch else None, "known": k is not None,
                     "source": "manual" if f in hand else "discovered" if k else None, "added": cfg.get("added"),
                     "test": bool(cfg.get("test")), "manual_merge": bool(cfg.get("manual_merge")),
                     "private": cfg.get("private", True),
                     "mode": settings.repo_mode(full, cfg),
                     "base_branch": settings.base_branch(full, cfg),
                     "ready_only": settings.ready_only(full, cfg),
                     "max_open": settings.repo_max_open(full, cfg),
                     "fix_chain": ov.get("fix_chain") or "",
                     "tools": tools.capabilities(full, cfg),
                     "candidates": per.get(f, 0)}
    active = {k.lower() for k, v in out.items() if v.get("on")}
    ests = state.estimates()
    week, rejected, merged_week, merged_total, blocked, skipped_blocked, recent_merged = time.time() - 7 * 86400, 0, 0, 0, [], 0, []
    for k, v in everything.items():
        if not isinstance(v, dict):
            continue
        st = v.get("status")
        if st in ("rejected", "abandoned", "error") and "#" in k:
            repo_k, _, num_k = k.rpartition("#")
            if repo_k.lower() in active:
                reason = (v.get("reasons") or [v.get("detail") or v.get("abandon") or ""])[0]
                est = ests.get((repo_k, int(num_k))) if num_k.isdigit() else None
                eligible = est is None or state.is_eligible_estimate(est, repo_k)
                if not eligible and not v.get("escalated"):
                    skipped_blocked += 1
                else:
                    nxt_ts = state.next_retry_at(v) if eligible else None
                    blocked.append({
                        "key": k, "repo": repo_k, "n": int(num_k) if num_k.isdigit() else 0,
                        "status": st, "reason": str(reason).replace("\n", " ")[:180],
                        "when": v.get("when") or "", "url": f"https://github.com/{repo_k}/issues/{num_k}",
                        "auto_retries": int(v.get("auto_retries") or 0),
                        "retry_max": int(settings.loop().get("retry_max_cycles") or 0),
                        "next_retry": datetime.fromtimestamp(nxt_ts).astimezone().isoformat(timespec="minutes") if nxt_ts else None,
                        "escalated": bool(v.get("escalated")),
                    })
        elif st == "merged":
            merged_total += 1
            if "#" in k and v.get("pr"):
                repo_k, _, num_k = k.rpartition("#")
                pr_url = str(v.get("pr") or "")
                pr_m = re.search(r"/pull/(\d+)$", pr_url)
                recent_merged.append({
                    "key": k, "repo": repo_k, "n": int(num_k) if num_k.isdigit() else 0,
                    "pr_n": int(pr_m.group(1)) if pr_m else 0, "url": pr_url,
                    "issue_url": f"https://github.com/{repo_k}/issues/{num_k}",
                    "model": str(v.get("model") or ""), "review_model": str(v.get("review_model") or ""),
                    "when": v.get("when") or "",
                })
        try:
            when = datetime.fromisoformat(v.get("when") or "").timestamp()
        except ValueError:
            continue
        if when >= week:
            rejected += st == "rejected"
            merged_week += st == "merged"
    blocked.sort(key=lambda x: x["when"], reverse=True)
    recent_merged.sort(key=lambda x: x["when"], reverse=True)
    lu = settings._choices().get("loop") or {}
    cfg_loop = settings.loop()
    ext_prs = sorted(external.records().values(), key=lambda x: x.get("reviewed_at") or "", reverse=True)[:20]
    raw_reviews = settings.read_json(config.runs_dir() / "reviews.json", {})
    pr_reviews = {}
    for url, rec in list(raw_reviews.items())[-40:]:
        if not isinstance(rec, dict):
            continue
        ans = (rec.get("second") or {}).get("answer") or rec.get("answer") or {}
        pr_reviews[url] = {
            "verdict": rec.get("final") or ans.get("verdict") or "",
            "reviewer": rec.get("reviewed_by") or rec.get("reviewer") or "",
            "summary": str(ans.get("summary") or "")[:300],
            "action": str(rec.get("action") or "")[:200],
            "measured_green": bool((rec.get("measured") or {}).get("green")),
            "at": rec.get("at") or "",
        }
    return {"repos": out, "loop": {"last_run": last_run(), "candidates": len(ready),
                                   "candidate_list": [f"{e['repo']}#{e['n']}" for e in ready][:20],
                                   "blocked": blocked[:20],
                                   "skipped_blocked": skipped_blocked,
                                   "recent_merged": recent_merged[:20],
                                   "merged_total": merged_total,
                                   "pr_reviews": pr_reviews,
                                   "week": {"rejected": rejected, "merged": merged_week}, "repos": sum(r["on"] for r in out.values()),
                                   "fix_chain": lu.get("fix_chain") or cfg_loop.get("fix_chain") or "",
                                   "review_first_chain": lu.get("review_first_chain") or cfg_loop.get("review_first_chain") or "",
                                   "review_second_chain": lu.get("review_second_chain") or cfg_loop.get("review_second_chain") or "",
                                   # read by scripts outside the loop (routines); the loop itself ignores them
                                   **{k: lu.get(k) or "" for k in ("task_seo_chain", "task_seo_writer_chain", "task_video_chain", "task_backlinks_chain", "task_repair_chain")},
                                   "frontier_daily_limit": chain.frontier_daily_limit(),
                                   "frontier_used_today": chain.frontier_used_today(),
                                   "external_pr_review": external.mode(),
                                   "external_prs": ext_prs}}


def main():
    asked = []
    if not sys.stdin.isatty():
        try:
            asked = json.load(sys.stdin)
        except ValueError:
            pass
    json.dump(collect(asked), sys.stdout)
    print()


if __name__ == "__main__":
    main()
