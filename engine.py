"""Ask whichever model or agent the owner configured. From saddlery helpers/engine.py, extended with a working folder, a
sandbox wrapper and usage-limit detection. An engine is a table; there is no default.

    {type = "command", command = ["my-agent", "{prompt}"]}     # or the prompt on stdin
    {type = "openai", base_url = "http://127.0.0.1:8080/v1", model = "m", api_key_env = "MY_KEY"}
"""
import json
import os
import re
import signal
import subprocess
import time
import urllib.request

LIMIT = re.compile(r"usage limit|rate.?limit|limit reached|quota|resource_exhausted|overloaded|\b(402|429|502|503|529)\b"
                   r"|credit|session limit|no-route|model unavailable|temporarily unavailable", re.I)
RETRY_AFTER = re.compile(r"retry-after:\s*(\d{9,11})")


class EngineError(Exception):
    """`limit`: a usage limit or overload, nothing is counted against the caller. `retry_at`: epoch, if known."""

    def __init__(self, message, limit=False, retry_at=None, stopped=""):
        super().__init__(message)
        self.limit, self.retry_at, self.stopped = limit, retry_at, stopped


def configured(engine):
    return bool(engine) and engine.get("type") in ("command", "openai")


def name(engine):
    return engine.get("name") or engine.get("model") or " ".join(engine.get("command", [])[:2]) or "none"


def communicate(process, text, timeout, stop=None):
    """process.communicate that also ends when stop() returns a reason. Raises EngineError; the group is killed."""
    end = time.monotonic() + timeout
    while True:
        try:
            return process.communicate(text, timeout=min(5, max(0.1, end - time.monotonic())) if stop else timeout)
        except subprocess.TimeoutExpired as error:
            text = None     # already sent
            why = stop() if stop else ""
            if why or time.monotonic() >= end:
                _kill(process)
                process.communicate()
                raise EngineError(why or f"no answer in {timeout} s", limit=bool(why), stopped=why) from error


def ask(engine, prompt, timeout=600, cwd=None, env=None, wrap=(), stop=None):
    kind = (engine or {}).get("type")
    if kind == "command":
        return _command(engine, prompt, timeout, cwd, env, wrap, stop)
    if kind == "openai":
        return _openai(engine, prompt, timeout)
    raise EngineError('no engine configured: set type = "command" or "openai"')


def _command(engine, prompt, timeout, cwd, env, wrap, stop=None):
    argv = list(engine.get("command") or [])
    if not argv:
        raise EngineError("engine command is empty")
    inline = "{prompt}" in argv
    argv = [*wrap, *(prompt if part == "{prompt}" else os.path.expanduser(part) for part in argv)]
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, cwd=cwd, env=env, start_new_session=True)
    except OSError as error:
        raise EngineError(f"{argv[0]}: {type(error).__name__}", limit=True) from error
    out, err = communicate(process, "" if inline else prompt, timeout, stop)
    _kill(process)   # whatever it left running
    if process.returncode != 0:
        text = (err or out or "")[-400:].strip()
        later = RETRY_AFTER.search(err or "")
        raise EngineError(f"{name(engine)} exited {process.returncode}: {text}", limit=bool(later or LIMIT.search(text)),
                          retry_at=float(later.group(1)) if later else None)
    return out.strip()


def _kill(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _openai(engine, prompt, timeout):
    base, model = engine.get("base_url"), engine.get("model")
    if not base or not model:
        raise EngineError("engine needs base_url and model")
    headers = {"Content-Type": "application/json"}
    variable = engine.get("api_key_env")
    if variable:
        if not os.environ.get(variable):
            raise EngineError(f"the variable {variable} is not set")
        headers["Authorization"] = f"Bearer {os.environ[variable]}"
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       **engine.get("extra_body", {})}).encode()
    request = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return json.load(answer)["choices"][0]["message"]["content"].strip()
    except (OSError, ValueError, KeyError, IndexError, AttributeError) as error:
        raise EngineError(f"{base}: {type(error).__name__}: {str(error)[:200]}",
                          limit=getattr(error, "code", None) in (402, 429)) from error
