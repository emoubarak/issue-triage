"""Errors and retries.

Two classes of error:
- transient: a service missed an answer (5xx, 429, dropped connection, timeout, GitHub EOF or TLS failure). Retried
  on the spot (`sh`, `triage.ask`) and, if it survives, once more at the end of the run, after the other issues.
- persistent: the request itself is wrong (4xx, rejected token, bug, unreadable answer). Not retried, because it
  would happen again. Reported in the results.
The class is decided where the error is born: `sh` raises `Transient` or `RuntimeError`.
"""
import http.client
import json
import re
import subprocess
import time
import urllib.error
import urllib.request

import config


class Transient(RuntimeError):
    """A service missed an answer: the same request will probably succeed later."""


# Error texts from gh, git and urllib, always with their context: a bare "502" can be an issue or line number.
TRANSIENT = re.compile(
    r"HTTP( Error)? (5\d\d|429|499)\b|Bad Gateway|Service Unavailable|Gateway Time-?out|unexpected EOF|early EOF"
    r"|TLS handshake|handshake (failed|timeout)|SSL_ERROR|gnutls_handshake|timed out|deadline exceeded"
    r"|connection (reset|refused|closed)|reset by peer|broken pipe|Connection closed by remote host|error connecting to"
    r"|no such host|could not resolve host|name resolution|network is unreachable|remote end hung up|GOAWAY"
    r"|stream error|invalid character .<. looking for|Failed to connect to|returned error: 5\d\d"
    r"|secondary rate limit|API rate limit exceeded", re.I)

# Refusals from GitHub or git that would happen again: never retried, even though they come over the network.
REFUSED = re.compile(
    r"HTTP (40[0-9]|41\d|42[0-8]|4[3-8]\d)\b|Could not resolve to|not found|already exists|Bad credentials"
    r"|authentication|Permission denied|permission to|non-fast-forward|\[rejected\]|protected branch"
    r"|does not appear to be a git repository|invalid (argument|flag|value|option)|unknown (flag|command)", re.I)


def transient(err):
    """True if the error (exception or text) comes from a service that missed an answer."""
    if isinstance(err, Transient):
        return True
    if isinstance(err, urllib.error.HTTPError):
        return err.code >= 500 or err.code == 429
    if isinstance(err, (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException)):
        return True
    if isinstance(err, Exception):
        return False             # RuntimeError, ValueError, KeyError: a bug or an unreadable answer
    return bool(TRANSIENT.search(str(err))) and not REFUSED.search(str(err))


def sh(cmd, cwd=None, check=False, attempts=4):
    """Run a command and return its output. For gh and for git commands that use the network, a failure is transient
    unless it is an explicit refusal, and is tried 4 times (5 s, 10 s, 15 s apart). check=True raises Transient or
    RuntimeError with stderr."""
    network = cmd[0] == "gh" or (cmd[0] == "git" and any(a in ("fetch", "push", "clone", "ls-remote") for a in cmd))
    for attempt in range(attempts if network else 1):
        # errors="replace": `git show` can print bytes that are not UTF-8
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace")
        failed = network and r.returncode != 0 and not REFUSED.search(r.stderr)
        if not failed or attempt == attempts - 1:
            break
        time.sleep(5 * (attempt + 1))
    if check and r.returncode:
        raise (Transient if failed else RuntimeError)(f"{' '.join(cmd[:4])} : {r.stderr.strip()[-300:]}")
    return r.stdout


def post_json(url, body, headers, timeout=900):
    """POST a JSON body, return the decoded JSON answer. The text of an HTTP error keeps the start of its body."""
    request = urllib.request.Request(url, json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as ex:
        detail = ex.read()[:300].decode(errors="replace")
        raise urllib.error.HTTPError(url, ex.code, detail, ex.headers, None) from None


def model_ready(wait=600):
    """Wait until the model answers a real one-token request (a proxy can answer /models while the model behind it
    returns 502). False if it has not answered after `wait` seconds."""
    if (config.load().get("engine") or {}).get("type") == "command":
        return True
    from loop import chain      # here: loop modules import this one
    triage = chain.triage_chain()
    if triage and chain.is_frontier(triage[0]):
        return True
    model = config.load()["model"]
    body = {"model": model["name"], "messages": [{"role": "user", "content": "ok"}], "max_tokens": 1,
            **model["extra_body"]}
    end = time.time() + wait
    while True:
        try:
            post_json(model["url"].rstrip("/") + "/chat/completions", body, config.headers("model"), 120)
            return True
        except (OSError, ValueError, http.client.HTTPException):
            pass
        if time.time() > end:
            return False
        time.sleep(30)


def github_ready(wait=600):
    """Wait until the GitHub API answers (`gh api rate_limit` costs no quota)."""
    end = time.time() + wait
    while subprocess.run(["gh", "api", "rate_limit"], capture_output=True).returncode:
        if time.time() > end:
            return False
        time.sleep(30)
    return True


def services_ready(wait=600):
    return model_ready(wait) and github_ready(wait)
