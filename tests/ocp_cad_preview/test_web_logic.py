"""The 3D page's pure JavaScript (``web/viewer_logic.js``) under node — paths, picks,
selections, display plans, exact measurements (``js/test_viewer_logic.mjs``). Skipped when
node is not installed (the CI runners have it)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_viewer_logic_under_node() -> None:
    assert NODE is not None
    out = subprocess.run(
        [NODE, "--test", str(HERE / "js" / "test_viewer_logic.mjs")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr
