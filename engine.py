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
import urllib.request

LIMIT = re.compile(r"usage limit|rate.?limit|limit reached|quota|resource_exhausted|overloaded|\b(402|429|529)\b|credit"
                   r"|session limit", re.I)
RETRY_AFTER = re.compile(r"retry-after:\s*(\d{9,11})")


class EngineError(Exception):
    """`limit`: a usage limit or overload, nothing is counted against the caller. `retry_at`: epoch, if known."""

    def __init__(self, message, limit=False, retry_at=None):
        super().__init__(message)
        self.limit, self.retry_at = limit, retry_at


def configured(engine):
    return bool(engine) and engine.get("type") in ("command", "openai")


def name(engine):
    return engine.get("name") or engine.get("model") or " ".join(engine.get("command", [])[:2]) or "none"


def ask(engine, prompt, timeout=600, cwd=None, env=None, wrap=()):
    kind = (engine or {}).get("type")
    if kind == "command":
        return _command(engine, prompt, timeout, cwd, env, wrap)
    if kind == "openai":
        return _openai(engine, prompt, timeout)
    raise EngineError('no engine configured: set type = "command" or "openai"')


def _command(engine, prompt, timeout, cwd, env, wrap):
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
    try:
        out, err = process.communicate("" if inline else prompt, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        _kill(process)
        process.communicate()
        raise EngineError(f"{argv[0]}: no answer in {timeout} s") from error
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
