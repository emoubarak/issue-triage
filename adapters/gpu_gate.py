#!/usr/bin/env python3
"""[loop.gate] for a GPU shared with other programs, whose local models are served by llama-swap.

  gpu_gate.py ready   exit 0 when a ticket may start: nobody else wants the card or is using the local model
  gpu_gate.py watch   exit 1 when the running ticket must stop: card wanted back, RAM low for 15 s, another client

--llama-swap URL     default $LLAMA_SWAP_URL, or http://127.0.0.1:8080
--only REGEX         count only the models whose llama-swap command matches (default: all)
--calm SECONDS       ready only after this long without a request, when `egpu` knows it (default 120)

`egpu`, the arbiter of github.com/mahdidaemon/local-inference, is used when it is on the PATH (or named by $EGPU). Without
it only llama-swap is read. An unreadable arbiter never blocks the loop: the problem is printed and the ticket goes on.
"""
import argparse
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

PRESSURE_S = 15


def egpu():
    path = os.environ.get("EGPU") or shutil.which("egpu")
    if not path or not os.path.exists(path):
        return None
    loader = importlib.machinery.SourceFileLoader("egpu", os.path.realpath(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("egpu", loader))
    loader.exec_module(module)
    return module


def get(url):
    with urllib.request.urlopen(url, timeout=3) as answer:
        return json.load(answer)


def load(url, only=""):
    """(requests running, requests queued) on the loaded models: /status (queue included), else llama.cpp's /slots."""
    try:
        running = get(url.rstrip("/") + "/running").get("running") or []
    except (OSError, ValueError):
        return 0, 0
    busy = queued = 0
    for model in running:
        if model.get("state") != "ready" or not re.search(only, model.get("cmd") or ""):
            continue
        base = (model.get("proxy") or "").rstrip("/")
        try:
            status = get(base + "/status")
            busy += bool(status.get("busy"))
            queued += int(status.get("queued") or 0)
        except (OSError, ValueError, AttributeError):
            try:
                busy += sum(bool(slot.get("is_processing")) for slot in get(base + "/slots"))
            except (OSError, ValueError, AttributeError):
                pass
    return busy, queued


def ram_pressure(module):
    """A model is on the card and RAM is below what egpu accepts: it has to change models, which a ticket would block."""
    seen = module.observe() or {}
    model = seen.get("rtx") or module.NAMES.get(seen.get("model"))
    if not model:
        return ""
    free, stalled = module.mem_gb(), module.psi_full()
    if free < module.SLOTS.get(model, {}).get("pressure_gb", 2) or stalled >= module.PSI_PRESSURE:
        return f"RAM low ({free:.1f} GB, pressure {stalled:.0f} %)"
    return ""


def low_since(why, path, now):
    """Seconds the RAM has been low, over the calls of one ticket (the loop calls `watch` again and again)."""
    if not why:
        if os.path.exists(path):
            os.unlink(path)
        return 0.0
    try:
        with open(path) as handle:
            since, last = (float(x) for x in handle.read().split())
    except (OSError, ValueError):
        since = last = 0.0
    since = since if now - last < 60 else now      # a gap means another ticket: count again
    with open(path, "w") as handle:
        handle.write(f"{since} {now}")
    return now - since


def ready(module, a):
    """The reason to wait, or an empty string."""
    if module:
        ok, why = module.available()
        if not ok:
            return f"GPU not available: {why}"
        if why := ram_pressure(module):
            return why
        seen = json.loads(subprocess.run([module.__file__, "status", "--json"], capture_output=True, text=True,
                                         timeout=20).stdout)
        if seen.get("quiet_s") is not None and seen["quiet_s"] < a.calm:
            return f"the local model was used {seen['quiet_s']:.0f} s ago"
    return "another client is using the local model" if sum(load(a.llama_swap, a.only)) else ""


def watch(module, a):
    """The reason to stop the running ticket, or an empty string."""
    if module:
        ok, why = module.available()
        if not ok:
            return f"GPU wanted back: {why}"
        why = ram_pressure(module)
        path = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "issue-triage-ram-low")
        if low_since(why, path, time.time()) >= PRESSURE_S:
            return why
    # the loop has one request at a time: a second one is somebody else's
    return "another client is using the local model" if sum(load(a.llama_swap, a.only)) >= 2 else ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("when", choices=("ready", "watch"))
    ap.add_argument("--llama-swap", default=os.environ.get("LLAMA_SWAP_URL", "http://127.0.0.1:8080"))
    ap.add_argument("--only", default="")
    ap.add_argument("--calm", type=float, default=120)
    a = ap.parse_args(argv)
    try:
        why = (ready if a.when == "ready" else watch)(egpu(), a)
    except Exception as error:     # an unreadable arbiter does not block the task
        print(f"gate unreadable: {type(error).__name__}: {error}")
        return 0
    if why:
        print(why, file=sys.stderr)
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main())
