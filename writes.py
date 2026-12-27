"""The only module that writes to GitHub. Every kind of write has its own environment variable, all unset by default:
ISSUE_TRIAGE_ALLOW_PUSH, _PR, _COMMENT, _LABEL, _CLOSE, _MERGE.

Comments and issue closing are also used by close.py on the repositories the owner listed. Everything the fix loop does
(push, pull request, label, merge, closing a pull request) additionally requires a private or internal repository,
read from GitHub right before the write: an unknown visibility refuses it, so nothing is ever pushed or merged on a
public repository.
"""
import os
import re

import retry

FLAGS = {kind: f"ISSUE_TRIAGE_ALLOW_{kind.upper()}" for kind in ("push", "pr", "comment", "label", "close", "merge", "public")}


def allowed(kind):
    return os.environ.get(FLAGS[kind]) == "1"


def is_private(repo):
    """True only if GitHub says so. Any error means no."""
    try:
        out = retry.sh(["gh", "repo", "view", repo, "--json", "visibility", "--jq", ".visibility"], check=True)
    except (RuntimeError, OSError):
        return False
    return out.strip() in ("PRIVATE", "INTERNAL")


def _gate(kind):
    if not allowed(kind):
        raise PermissionError(f"GitHub write refused: set {FLAGS[kind]}=1 to allow it")


def _repo_writable(repo):
    if is_private(repo):
        return
    if allowed("public"):
        from loop import settings
        if settings.is_public_opted_in(repo):
            return
    raise PermissionError(f"{repo}: not a private repository (or not explicitly opted-in public): the loop never writes to it")


def _private(repo):
    _repo_writable(repo)


def comment_pr_public(url, body):
    """Post an explicit external pre-review comment on a public PR (only when ISSUE_TRIAGE_ALLOW_COMMENT=1)."""
    _write("comment", ["gh", "pr", "comment", url, "--body", body])


def _write(kind, args, cwd=None):
    _gate(kind)
    return retry.sh(args, cwd=cwd, check=True)


def comment(repo, number, body):
    _write("comment", ["gh", "issue", "comment", str(number), "--repo", repo, "--body", body])


def close(repo, number, completed):
    _write("close", ["gh", "issue", "close", str(number), "--repo", repo,
                     "--reason", "completed" if completed else "not planned"])


# --- the fix loop: private repositories only -------------------------------------------------------------------------

def issue_comment(repo, number, body):
    _private(repo)
    comment(repo, number, body)


def issue_close(repo, number, completed):
    _private(repo)
    close(repo, number, completed)


def issue_create(repo, title, body, labels=()):
    """Create a GitHub issue on a writable repo (gated by ISSUE_TRIAGE_ALLOW_PR=1)."""
    _gate("pr")
    _private(repo)
    args = ["gh", "issue", "create", "--repo", repo, "--title", title, "--body", body]
    for name in labels:
        if name in ("ci", "bug"):
            colors = {"ci": ("b60205", "Continuous integration failure"), "bug": ("d73a4a", "Something isn't working")}
            if allowed("label"):
                label_create(repo, name, *colors[name])
            args += ["--label", name]
    return retry.sh(args, check=True).strip()


def push(repo, clone, url, branch):
    """Force-push HEAD of `clone` to the loop's own branch."""
    _gate("push")
    _private(repo)
    if not branch.startswith("agent/"):
        raise PermissionError(f"the loop only pushes agent/ branches, not {branch}")
    target = re.search(r"([^/:]+/[^/:]+?)(?:\.git)?/?$", url)
    if not target or target.group(1).lower() != repo.lower():
        raise PermissionError(f"the clone's origin is not {repo}: nothing pushed")
    retry.sh(["git", "-C", clone, "push", "-q", url, f"+HEAD:refs/heads/{branch}"], check=True)


def pr_create(repo, branch, title, label, body, base=None):
    _gate("pr")
    _private(repo)
    base_args = ["--base", base] if base else []
    return _write("pr", ["gh", "pr", "create", "--repo", repo, "--head", branch, *base_args, "--title", title,
                         "--label", label, "--body", body]).strip()


def pr_body(repo, url, body):
    _private(repo)
    _write("pr", ["gh", "pr", "edit", url, "--body", body])


def pr_comment(repo, url, body):
    _private(repo)
    _write("comment", ["gh", "pr", "comment", url, "--body", body])


def label_create(repo, name, color, description):
    """Fails quietly when the label exists."""
    _gate("label")
    _private(repo)
    retry.sh(["gh", "label", "create", name, "--repo", repo, "--color", color, "--description", description])


def issue_labels(repo, number, add=(), remove=()):
    """Add/remove labels on an issue (creates missing status labels quietly). Best-effort when ISSUE_TRIAGE_ALLOW_LABEL=1."""
    if not allowed("label"):
        return
    _private(repo)
    colors = {
        "agent-wip": ("1d76db", "Agent loop is currently working on this issue"),
        "agent-pr": ("5319e7", "Pull request opened by the agent loop"),
        "agent-blocked": ("d93f0b", "Agent loop failed or abandoned after retries"),
        "needs-human": ("e99695", "Agent loop exhausted automatic retries; human review needed"),
        "wrong-repo": ("fbca04", "Code referenced by this issue lives in another repository"),
    }
    for name in add:
        if name in colors:
            label_create(repo, name, *colors[name])
    args = []
    for name in add:
        args += ["--add-label", name]
    for name in remove:
        args += ["--remove-label", name]
    if args:
        _write("label", ["gh", "issue", "edit", str(number), "--repo", repo, *args])


def pr_labels(repo, url, add=None, remove=None):
    _private(repo)
    args = (["--add-label", add] if add else []) + (["--remove-label", remove] if remove else [])
    _write("label", ["gh", "pr", "edit", url, *args])


def pr_merge(repo, url, head=None, cwd=None):
    """Squash merge; `head` pins the commit that was reviewed. Run outside any clone so only GitHub's branch goes."""
    _gate("merge")
    _private(repo)
    pin = ["--match-head-commit", head] if head else []
    _write("merge", ["gh", "pr", "merge", url, "--squash", "--delete-branch", *pin], cwd=cwd)


def pr_close(repo, url, delete_branch, cwd=None):
    _gate("close")
    _private(repo)
    _write("close", ["gh", "pr", "close", url, *(["--delete-branch"] if delete_branch else [])], cwd=cwd)
