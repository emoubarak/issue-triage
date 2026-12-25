# issue-triage

<p align="center"><img src="docs/banner.svg" alt="issue-triage: which open issues are already done" width="640"></p>

[![tests](https://github.com/emoubarak/issue-triage/actions/workflows/tests.yml/badge.svg)](https://github.com/emoubarak/issue-triage/actions/workflows/tests.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue)

**Find out which open issues are already done, with the evidence to check each verdict before you close it.**

- **Evidence on disk.** Each verdict comes with a dossier: the commits that cite the issue, their diffs, and where its identifiers are today.
- **Read-only triage.** It writes nothing to GitHub. Closing and fixing are separate optional steps, every write off by default.
- **Your model.** A command line agent or any OpenAI-compatible endpoint. Python standard library only.

## Install

You need Linux with bash, Python 3.11 or later, git, and `gh` logged in for real use ([all requirements](#requirements)).

```sh
git clone https://github.com/emoubarak/issue-triage
mkdir -p ~/.local/bin
ln -s "$PWD/issue-triage/issue-triage" ~/.local/bin/issue-triage
issue-triage install      # writes ~/.config/issue-triage/config.toml and a weekly timer, not enabled
issue-triage doctor
```

`issue-triage install --enable` schedules the weekly read-only pass. `issue-triage uninstall` removes the units. There
is no `serve`: this tool has no web page.

First run, with no account and no model:

```sh
cd issue-triage && python3 tests/demo.py
```

This builds a synthetic repository, replaces `gh` with a fake and the model with a local server that returns canned
answers, then runs `run.sh`. The answers are canned, the format is real (Markdown links and bold removed below):

```text
$ python3 tests/demo.py
...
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

## Not started (1)
- acme/shop#2 not_started 0  Export orders to CSV
  No export code.
  Remaining: The export and its header.
```

<details>
<summary>Part of the queue as written in Markdown</summary>

```markdown
## To close (both passes agree) (1)

- [acme/shop#1](https://github.com/acme/shop/issues/1) **done 95** Add `format_price` helper
  format_price exists in shop.py.
  Counter-argument (close): Nothing is missing.

## To decide (the counter-argument says keep) (1)

- [acme/shop#3](https://github.com/acme/shop/issues/3) **done 85** Validate the `quantity` field
  Negative quantities are rejected.
  Counter-argument (keep): No test covers the negative case.
```

</details>

## What it does

Triage of the open GitHub issues of several accounts and organisations against the current code, for a developer or a
small team whose backlog has drifted from what is already merged. A script collects the evidence, a language model you
point it at judges, and a person decides. Triage writes nothing to GitHub. Closing issues, and the loop that fixes the simple ones, are separate optional steps
with every GitHub write off by default.

## Features

- One dossier per issue: the issue and its comments, the commits that cite it with their diffs, the identifiers it
  names and where they appear today, later commits that touch them without citing the issue, open pull requests.
- A verdict per issue (`done`, `partial`, `not_started`, `obsolete`, `duplicate`, `unclear`) with a score, evidence
  and what remains.
- When closing is proposed, a second call that argues for keeping the issue open.
- A Markdown review queue: to close, to decide, partial, not started, unclear, errors.
- An effort estimate for what is left: difficulty 1 to 5, files, existing test, blockers, and whether a small coding
  agent could do it alone.
- Optional similar-issues search by embeddings, used in the dossiers and as a command before filing an issue.
- Your engine: any command line agent, or any OpenAI-compatible endpoint. Python standard library only.
- Optional fix loop: a coding agent works in a sandboxed copy, its new test must fail without the fix, one pull request
  per issue, then one or two reviewers you choose decide to merge, send back or drop it.

## Requirements

- Linux with bash (not tested elsewhere)
- Python 3.11 or later
- git
- [GitHub CLI](https://cli.github.com/) (`gh`), logged in
- A chat completion endpoint or a command line agent; optionally an embedding endpoint
- For the fix loop: a coding agent, and [bubblewrap](https://github.com/containers/bubblewrap) for the sandbox
- A local clone of each repository, whose `origin/HEAD` is set (`git clone` does that)

## Use

```sh
./run.sh                                          # every configured repository: triage, queue, estimate
python3 triage.py --repo owner/name 12 15         # some issues of one repository
python3 report.py 2026-01-31                      # rebuild the queue of a day
python3 estimate.py 2026-01-31 --only owner/name#12
python3 similar.py "Export fails on empty cart"   # closest existing issues (needs [embeddings])
```

Output goes to `runs/`: `queue-<date>.md`, `effort-<date>.jsonl`, and one folder per repository and day with the
dossiers and raw verdicts.

## Closing issues (optional)

```sh
python3 close.py     # dry run: lists what would be closed
ISSUE_TRIAGE_ALLOW_CLOSE=1 ISSUE_TRIAGE_ALLOW_COMMENT=1 python3 close.py
```

`close.py` only touches the repositories listed in `[close] repos`. There it closes the issues whose latest triage is
`closable`, if they are still open, unchanged since that triage and absent from `<runs_dir>/closed.json`. Each GitHub write has its own variable, both unset by default:
`ISSUE_TRIAGE_ALLOW_COMMENT` and `ISSUE_TRIAGE_ALLOW_CLOSE`. `run.sh` does not call it.

## The fix loop (optional)

```sh
issue-triage loop --dry                          # agent and checks, nothing pushed, nothing recorded
ISSUE_TRIAGE_ALLOW_PUSH=1 ISSUE_TRIAGE_ALLOW_PR=1 ISSUE_TRIAGE_ALLOW_LABEL=1 issue-triage loop --continuous
ISSUE_TRIAGE_ALLOW_COMMENT=1 ISSUE_TRIAGE_ALLOW_MERGE=1 issue-triage review
```

Without the variables a fix stops at a diff on disk and a review at a recorded verdict. The variables are `PUSH`, `PR`,
`COMMENT`, `LABEL` (label, and the go label), `CLOSE` (issues, dropped pull requests) and `MERGE`.

Safeguards, each covered by a test or enforced in one place:

- Private and internal repositories only. Visibility is read before every push, pull request, merge or close; if it
  cannot be read, nothing is written.
- The loop never works on its own engine, nor on the repositories in `never`.
- The agent gets no GitHub credentials, no push remote and, with `sandbox = "auto"`, a file system that is read-only
  outside its copy. The loop itself does every write.
- Refused: a weakened or deleted test, a generated file, a diff above `max_code_lines`, a new test that passes without
  the fix. A refusal goes back to the agent once.
- A merge is a squash pinned to the reviewed commit. Never merged without a second reviewer: a failing proof, a large
  change, workflows, scheduled tasks, code that sends or pays, commits or comments from someone else. A change that
  would send, pay or publish for real waits for you.

Every key of the loop, `repos_file` included: [config.example.toml](config.example.toml).

## Configuration

One file, `~/.config/issue-triage/config.toml` (`issue-triage config --path`); `ISSUE_TRIAGE_HOME` moves the folder.
`[engine]` is any command line agent, `[model]` any OpenAI-compatible endpoint: nothing has a default. API keys stay in
environment variables named by `api_key_env`. Every key is commented in [config.example.toml](config.example.toml).

## Scope

- Owns the evidence dossiers, the verdicts, the review queue, the effort estimate, the similar-issues index and the optional closing step.
- Fixes code and merges pull requests only through the optional loop, on private repositories, with the write variables set.
- Needs `git`, `gh` and a model endpoint. Without a model there is no verdict.
- Works with an embedding endpoint if configured. Without one, dossiers have no similar-issues section.

## Data sources

Links checked 2026-12-24.

- Issues and pull requests: official GitHub API through [`gh`](https://cli.github.com/manual/), within its [rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).
- Code and commits: your local clones (`git fetch`, then read).
- Verdicts and embeddings: the OpenAI-compatible endpoints in your `config.toml`.
- Runs and index: local Markdown, JSON and SQLite files.
- GitHub writes: all in `writes.py`, each kind behind its own environment variable.

## Tests

```sh
python3 -m unittest discover -s tests
```

The tests need git and bash, no network, no GitHub account and no model. They cover error classes and retries, the
model call, the similar-issues index, and one end-to-end pass on the synthetic repository. Verdict quality is not
tested, and this repository holds no accuracy or cost measurement: run it on issues whose state you know before
relying on it.

## Works with

- Any dashboard: `issue-triage loop-status` prints the loop's state as JSON.
- A machine shared with other work: `pause_command`, `busy_lock` and `[loop.gate]` let your own scripts stop the loop.
  [`adapters/`](adapters/README.md) has ready-made ones: a shared GPU, a paused routine, OpenCode as a reviewer.

## Design choices

- **Evidence first, without a model.** git and `gh` build the dossier, so the model needs no tools and no access to the
  machine, and each verdict can be checked against a file on disk.
- **Two passes for closing.** An issue is marked `closable` only if the first pass says done, obsolete or duplicate with
  a score of 80 or more and the second pass finds no reason to keep it. A wrong close costs more than a missed one.
- **A person closes, unless you say otherwise.** All GitHub writes go through `writes.py` and are off by default.
  Disputed items are never closed: they are listed apart, to be read by a person, with a stronger model if wanted.
- **Files instead of a service.** Runs are folders of Markdown and JSON, the index is one SQLite file. A scheduler is
  whatever you already use.
- **Transient and persistent errors are separated.** A dropped connection is retried and gets a second pass at the end
  of the run; a refused request is reported at once.
- **Duplicates need a citation.** The prompt allows `duplicate` only for an issue present in the dossier. The code does
  not check it.

## Known limits

- `triage.py` runs `git fetch` in the clone before reading it.
- Dossiers contain issue text and source code, and are sent to the endpoints you configure. With private repositories,
  use a local model or a provider you are allowed to send that code to.
- Issue text is untrusted input to the model. The prompts say to ignore instructions inside it, which is no guarantee.
  Read the evidence before closing an issue.
- A dossier is cut at 60,000 characters, 6,000 per commit, with at most 6 citing and 4 indirect commits. A fix outside
  those can be missed.
- Identifiers are found only when the issue writes them between backticks.
- Only commits reachable from `origin/HEAD` count: work on other branches is seen through open pull requests.
- `gh search` returns at most 1,000 issues per owner and query, and `gh pr list` is read up to 30 pull requests.
- The duplicate threshold (0.92 by default) depends on the embedding model; twin issues from one template score high.

- The sandbox keeps the agent from writing outside its copy and from GitHub and SSH credentials. It can still read the
  other files of your account and use the network: run it under a dedicated user if that matters.
- The loop was extracted from a private French version; its prompts were translated and the English ones have only been
  exercised with fake models here.

## License

MIT
