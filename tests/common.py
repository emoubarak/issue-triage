"""Shared test setup: project on the path, and a configuration that never reads the developer's config.toml."""
import copy
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import config  # noqa: E402


def use_config(test, **sections):
    """Replace the configuration for one test: built-in defaults plus `sections`, with a temporary output folder."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    cfg = copy.deepcopy(config.DEFAULTS)
    cfg["output"] = {"runs_dir": str(Path(tmp.name) / "runs"), "index_db": str(Path(tmp.name) / "index.sqlite")}
    for name, values in sections.items():
        cfg[name].update(values)
    patch = mock.patch.object(config, "load", lambda: cfg)
    patch.start()
    test.addCleanup(patch.stop)
    return Path(tmp.name)
