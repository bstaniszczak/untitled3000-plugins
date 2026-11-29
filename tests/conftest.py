from __future__ import annotations

import sys
from pathlib import Path

import pytest

FAKE_TOOL = Path(__file__).with_name("fake_tool.py")


def fake_tool(mode: str) -> list[str]:
    """A ``tool_path`` setting that runs the fake tool in ``mode``."""
    return [sys.executable, str(FAKE_TOOL), mode]


def real_tool(name: str) -> list[str]:
    """A ``tool_path`` setting that runs the dev dependency ``black`` / ``isort``."""
    return [sys.executable, "-m", name]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / "pkg").mkdir(parents=True)
    return root
