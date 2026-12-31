#!/usr/bin/env python3
"""Run a triage command behind the GPU wrapper only when triage starts on the local model.

Usage: gpu_if_local.py WRAPPER... ::: COMMAND...   (e.g. egpu usage -- ::: issue-triage run)
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from loop import chain  # noqa: E402

args = sys.argv[1:]
if ":::" not in args:
    sys.exit(__doc__)
cut = args.index(":::")
wrapper, command = args[:cut], args[cut + 1:]
argv = command if chain.has_frontier(chain.triage_chain()[:1]) else wrapper + command
os.execvp(argv[0], argv)
