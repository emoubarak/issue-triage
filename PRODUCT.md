# Product: Agent Loop (issue-triage web UI)

## Surface & Mode
- Platform: web (desktop 1440, mobile 390 / tactile 448, iframe in the hub)
- Mode: Operate (monitoring and configuration cockpit for the CLI fix loop)

## Users & Job
- Primary user: a solo developer running the issue-triage fix loop across many GitHub accounts and projects.
- Core job: in one pass see what the loop is doing, retry what failed, review incoming external PRs, and change per-repo or model settings without editing config files.
- Day-1 experience: calm empty sections that explain what will appear here, with one useful action (Refresh, or Review external PRs); nothing looks broken at zero.

## Mental Model (3 objects)
1. Activity: open agent PRs, blocked tickets with retry, ready queue, recently merged, external PR reviews.
2. Projects: every discovered repository with its merge mode, base branch and ready-label gate.
3. Models: ordered fix and review fallback chains plus the loop guardrails.

## Real Volume & Constraints (measured 2026-12-28 on the live instance)
- 29 repositories (25 active, 4 off; 18 auto-merge, 7 PR only, 4 off), 1 blocked ticket, 20 recent merged PRs (74 total, 39 in the last 7 days), 0 open PRs and 0 ready tickets at snapshot time.
- 3 fallback chains with 7, 3 and 4 steps (14 total); daily cloud cap 0 means unlimited; 36 cloud runs used today.
- Demo dataset: 4 repositories, 2 open PRs, 1 blocked ticket, 6 ready tickets, 2 merged, 1 external PR review.
- Preserved capabilities: all endpoints (/api/status, /api/repo, /api/chains, /api/retry, /api/external-review), every tab and per-repo/chain action, hash routes (#activity, #projects, #models), 30 s auto-refresh on Activity.
- Cut or folded from primary view: only the six latest merged PRs show until "Show older" expands; external review findings stay in a details drawer; guardrails live in a side column; theme follows the system or the hub iframe.

## Surfaces
- Standalone page and iframe embedded in the hub: same-origin `{hub: "theme"}` message, `in-hub` class, `{hub: "ready"}` handshake, legacy `hub-theme` accepted.
- Touch: 44 px targets, stacked controls, 16 px inputs; keyboard: tab roving arrows, `/` focuses project search, pickers on Enter/Space/Arrows/Escape.
