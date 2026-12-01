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


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_every_page_script_parses(tmp_path: Path) -> None:
    """The pages' modules are valid JavaScript (``node --check`` of an .mjs copy each)."""
    assert NODE is not None
    web = HERE.parents[1] / "ocp_cad_preview" / "web"
    for js in sorted(web.glob("*.js")):
        copy = tmp_path / f"{js.stem}.mjs"
        copy.write_text(js.read_text(encoding="utf-8"), encoding="utf-8")
        out = subprocess.run(
            [NODE, "--check", str(copy)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        assert out.returncode == 0, f"{js.name}: {out.stderr}"
