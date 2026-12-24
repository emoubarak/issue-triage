# issue-triage

Triage of the open GitHub issues of several accounts and organisations against the current code, for a developer or a
small team whose backlog has drifted from what is already merged. A script collects the evidence, a language model you
point it at judges, and a person decides. Triage writes nothing to GitHub; closing is a separate, optional step that is off by default.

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
- Any OpenAI-compatible endpoint, local or hosted. Python standard library only.

## Requirements

- Linux with bash (not tested elsewhere)
- Python 3.11 or later
- git
- [GitHub CLI](https://cli.github.com/) (`gh`), logged in
- A chat completion endpoint; optionally an embedding endpoint
- A local clone of each repository, whose `origin/HEAD` is set (`git clone` does that)

## Install

```sh
git clone <this repository> issue-triage
cd issue-triage
cp config.example.toml config.toml   # then edit: owners, clone folder, endpoints
```

## Usage

```sh
./run.sh                                          # every configured repository: triage, queue, estimate
python3 triage.py --repo owner/name 12 15         # some issues of one repository
python3 report.py 2026-01-31                      # rebuild the queue of a day
python3 estimate.py 2026-01-31 --only owner/name#12
python3 similar.py "Export fails on empty cart"   # closest existing issues (needs [embeddings])
```

Output goes to `runs/`: `queue-<date>.md`, `effort-<date>.jsonl`, and one folder per repository and day with the
dossiers and raw verdicts.

To try it without an account or a model:

```sh
python3 tests/demo.py
```

This builds a synthetic repository, replaces `gh` with a fake and the model with a local server that returns canned
answers, then runs `run.sh`. Part of its output (the answers are canned, the format is real):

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

## Closing issues (optional)

```sh
python3 close.py     # dry run: lists what would be closed
ISSUE_TRIAGE_ALLOW_CLOSE=1 ISSUE_TRIAGE_ALLOW_COMMENT=1 python3 close.py
```

`close.py` only touches the repositories listed in `[close] repos`. There it closes the issues whose latest triage is
`closable`, if they are still open, unchanged since that triage and absent from `<runs_dir>/closed.json`. Each GitHub write has its own variable, both unset by default:
`ISSUE_TRIAGE_ALLOW_COMMENT` and `ISSUE_TRIAGE_ALLOW_CLOSE`. `run.sh` does not call it.

## Scope

- Owns the evidence dossiers, the verdicts, the review queue, the effort estimate, the similar-issues index and the optional closing step.
- Does not fix code, merge pull requests, edit labels or schedule itself.
- Needs `git`, `gh` and a model endpoint. Without a model there is no verdict.
- Works with an embedding endpoint if configured. Without one, dossiers have no similar-issues section.

## Data sources

Links checked 2026-12-24.

- Issues and pull requests: official GitHub API through [`gh`](https://cli.github.com/manual/), within its [rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).
- Code and commits: your local clones (`git fetch`, then read).
- Verdicts and embeddings: the OpenAI-compatible endpoints in your `config.toml`.
- Runs and index: local Markdown, JSON and SQLite files.
- GitHub writes: comments and closes only, through `close.py`, each behind its own environment variable.

## Tests

```sh
python3 -m unittest discover -s tests
```

The tests need git and bash, no network, no GitHub account and no model. They cover error classes and retries, the
model call, the similar-issues index, and one end-to-end pass on the synthetic repository. Verdict quality is not
tested, and this repository holds no accuracy or cost measurement: run it on issues whose state you know before
relying on it.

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

## License

MIT
