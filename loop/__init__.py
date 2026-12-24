"""The optional fix loop: a coding agent fixes the issues judged within its reach and opens a pull request for each;
reviewers configured by the owner merge, send back or drop them. Every GitHub write is off by default (writes.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
