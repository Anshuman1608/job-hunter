"""Shared pytest setup: every test gets its own data folder and freshly imported scripts."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
for path in (str(SCRIPTS), str(Path(__file__).parent)):
    if path not in sys.path:
        sys.path.insert(0, path)


def forget_scripts() -> None:
    """Drop the project's modules so the next import re-reads JOB_HUNTER_DATA."""
    for name, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if file and Path(file).resolve().is_relative_to(SCRIPTS):
            del sys.modules[name]


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    """A private data folder. Scripts imported inside the test use it instead of the real one."""
    target = tmp_path / "data"
    monkeypatch.setenv("JOB_HUNTER_DATA", str(target))
    # Never the real config: an empty folder unless the test puts files there.
    monkeypatch.setenv("JOB_HUNTER_CONFIG", str(tmp_path / "config"))
    forget_scripts()
    yield target
    forget_scripts()
