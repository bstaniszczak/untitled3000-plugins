"""Fixtures of the Django map tests: a fresh copy of the test project per test (the live
backend writes nothing into it, but tests change files)."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from .fakes_dj import DjContext
from .runner import FIXTURE


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "mysite"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("__pycache__", "*.sqlite3"))
    return root


@pytest.fixture(autouse=True)
def _close_contexts() -> Iterator[None]:
    yield
    for ctx in DjContext.made:
        ctx.close()
    DjContext.made.clear()
