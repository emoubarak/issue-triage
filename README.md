<div align="center">

# agent-loop

**Evidence-based GitHub issue triage and sandboxed AI issue-to-PR loop with test proofs and multi-model fallback chains.**

[![Tests](https://github.com/mahdidaemon/agent-loop/actions/workflows/tests.yml/badge.svg)](https://github.com/mahdidaemon/agent-loop/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-3a9bff)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3a9bff)
![Zero Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-30d158)
![Engine](https://img.shields.io/badge/engine-any%20LLM%20or%20CLI%20agent-7c5cff)

<p>
  <a href="#install">Install</a> ·
  <a href="#how-it-works">How It Works</a> ·
  <a href="#key-features">Features</a> ·
  <a href="#guardrails">Guardrails</a> ·
  <a href="#use">Use</a>
</p>

<img src="docs/demo.gif" alt="agent-loop web UI walkthrough: Activity, Projects, and Models" width="100%">

</div>

---

## Why agent-loop?

Backlogs drift from reality, and letting an AI blindly open PRs creates noise instead of merged code. **agent-loop** solves both halves with strict, verifiable guardrails:

1. **Read-only evidence triage**: gathers commits, diffs, symbol lookups, and open PRs for every open issue, then runs a judge + counter-argument pass before recommending closure.
2. **Sandboxed fix-and-review loop (optional)**: fixes eligible issues inside a `bubblewrap` sandbox, proves the new test fails on base and passes on head, opens one PR per issue, and runs a 2-stage cloud review chain before merging or holding for human sign-off.

## How It Works

```mermaid
flowchart LR
    A["Open Issue"] --> B["Evidence & Triage\n(difficulty 1-5)"]
    B --> C["Sandboxed Agent\n(bwrap + fallback chain)"]
    C --> D["Test Proof\n(red on base, green on head)"]
    D --> E["Review Chain\n(auto-merge or pr-only)"]
```

## Install

Run the offline demo first (synthetic repo, fake `gh`, canned model server):

```sh
git clone https://github.com/mahdidaemon/agent-loop && cd agent-loop
python3 tests/demo.py
```

Install the CLI and systemd timer:

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/agent-loop" ~/.local/bin/agent-loop
agent-loop install      # writes ~/.config/agent-loop/config.toml (every GitHub write OFF by default)
agent-loop doctor
```

<details>
<summary>Sample triage queue output</summary>

```text
# Issue triage queue (2026-12-25)

3 issues triaged, nothing changed on GitHub. To close: 1 | To decide: 1 | Partial: 0 |
Not started: 1 | Unclear or low score: 0 | Errors: 0

## To close (both passes agree) (1)
- acme/shop#1 done 95  Add `format_price` helper
  format_price exists in shop.py.
  Counter-argument (close): Nothing is missing.

## To decide (the counter-argument says keep) (1)
- acme/shop#3 done 85  Validate the `quantity` field
  Negative quantities are rejected.
  Counter-argument (keep): No test covers the negative case.
```

</details>

## Key Features

- **Model & agent agnostic**: plug in any CLI coding agent or OpenAI-compatible API endpoint. Python standard library only.
- **Ordered fallback chains**: configure `triage_chain`, `fix_chain`, `fix_hard_chain`, `review_first_chain`, and `review_second_chain` across local GPUs and cloud providers. When the local GPU is busy or a provider hits a rate limit, it falls back immediately to the next model. Subscriptions work through their own CLI: `claude:<model>[:effort]`, `codex:<model>[:effort]` (ChatGPT login), `grok:<model>[:effort]` (Grok or X login), `agy:<model>`.
- **Difficulty routing**: difficulty 1-2 uses `fix_chain`, 3-4 uses `fix_hard_chain` (without one, the cloud models of `fix_chain`). A failed attempt starts the next one a model further, and never goes back down.
- **Measured test proof**: every fix must include a test that **fails on the base commit** and **passes on the PR head**. Weakened existing tests or edits to generated files are rejected automatically. Node suites use the `node_modules` of your local clone; if a package is missing there, the loop says so instead of calling the suite red.
- **Per-repo merge modes**: set each repository to `auto-merge`, `pr-only` (holds PRs for manual release/staging with a configurable `base_branch` and `ready` label gate), or `off`.
- **Cross-repo ticket routing (`[routes]`)**: keep private issues in one hub repository tagged by label, while triaging, estimating, fixing and opening PRs against the target repository (with anonymized public PR titles/bodies, local `pre-push` hook enforcement, and automatic closing of the hub issue after merge).
- **External PR pre-review**: read-only security and quality review for incoming external PRs on public repositories (`agent-loop review-external`), with draft replies and notifications.
- **Optional tooling hooks**: injects code-graph context (`graphify`), runs responsive UI verification commands, and supports read-only staging browser checks.

## Guardrails

Every GitHub write is **disabled by default** and controlled by explicit environment switches (`AGENT_LOOP_ALLOW_PUSH`, `AGENT_LOOP_ALLOW_PR`, `AGENT_LOOP_ALLOW_MERGE`, `AGENT_LOOP_ALLOW_PUBLIC`).

- **No credentials in the sandbox**: `bwrap` isolates the agent clone and strips tokens (`GH_TOKEN`, `SSH_AUTH_SOCK`, merge flags).
- **Hard & soft merge safeguards**: PRs touching sensitive config, payment/sending code, large diffs, or `pr-only` repos are never auto-merged.
- **Two-stage review**: a first reviewer checks code and symbols without seeing comments; doubts or tripped safeguards escalate to a second reviewer or a human `go` label. A ticket of difficulty 3 or more goes straight to the second reviewer. A model reviews its own fix only when no other model of the chain answers. An outside API field used nowhere else in the repository blocks the merge, unless a test that runs the real program (a browser, not a mock) asserts it and was measured failing without the fix.
- **Public repo trust check**: on opted-in public repos, only issues authored by the repo owner or explicitly labelled `ready` / `agent-ok` by the owner are processed.

## Use

```sh
./run.sh                                          # incremental triage + queue + effort estimate (--full to re-triage all)
agent-loop serve --demo                         # standalone web UI on synthetic data (http://127.0.0.1:8560)
agent-loop loop-status                          # JSON state of repos, modes, chains, candidates, blocked & reviews
agent-loop retry owner/repo#42                  # reset a blocked/rejected issue and re-queue it
agent-loop waiting                              # tickets that wait for you (sent daily to Telegram when the list changes)
agent-loop review-external                      # read-only review of open external PRs on public repos
python3 triage.py --repo owner/name 12 15         # triage specific issues
python3 similar.py "Export fails on empty cart"   # semantic duplicate search (optional [embeddings])
```

## Configuration

`~/.config/agent-loop/config.toml` (written by `agent-loop install`, never overwritten). Secrets go in `secrets.env` (chmod 600) or environment variables. See [docs/instance.md](docs/instance.md) for `[engine]`, `[loop]`, fallback chains, and per-repo modes.

## Scope

- Owns read-only issue triage, sandboxed fix attempts, measured test proofs, PR review chains, and external PR pre-reviews.
- Does not modify GitHub unless explicit write switches (`AGENT_LOOP_ALLOW_*`) are enabled.

## Data sources

- Issues, PRs, labels, and CI checks: official GitHub API via `gh`.
- Code and git history: local clones of configured repositories.
- Model calls: your configured CLI agent or OpenAI-compatible API endpoint.

## Works with

- Optional integrations (all off by default): [agentdesk](https://github.com/mahdidaemon/agentdesk) (`#loop` tab), [local-inference](https://github.com/mahdidaemon/local-inference) (GPU gate), [browsie](https://github.com/mahdidaemon/browsie) (read-only staging checks), and `graphify` (code-graph context).

## Requirements

- Linux with `bash`, Python 3.11+ (stdlib only), `git`, and [GitHub CLI](https://cli.github.com/) (`gh`)
- An OpenAI-compatible endpoint or any CLI coding agent
- [bubblewrap](https://github.com/containers/bubblewrap) (`bwrap`) for the sandboxed fix loop

## Tests

```sh
python3 -m unittest discover -s tests
```

## License

MIT, El Mahdi Moubarak.
