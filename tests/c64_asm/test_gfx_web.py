"""The charset and screen editors' pages: their pure JavaScript (``web/gfx_logic.js``)
under node (``js/test_gfx_logic.mjs``) and every page script parses. Skipped when node is
not installed (the CI runners have it)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WEB = HERE.parents[1] / "c64_asm" / "web"
NODE = shutil.which("node")


def node(*args: str) -> subprocess.CompletedProcess[str]:
    assert NODE is not None
    return subprocess.run(
        [NODE, *args], capture_output=True, text=True, encoding="utf-8", timeout=120, check=False
    )


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_gfx_logic_under_node() -> None:
    out = node("--test", str(HERE / "js" / "test_gfx_logic.mjs"))
    assert out.returncode == 0, out.stdout + out.stderr


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_every_page_script_parses(tmp_path: Path) -> None:
    for js in sorted(WEB.glob("*.js")):
        copy = tmp_path / f"{js.stem}.mjs"
        copy.write_text(js.read_text(encoding="utf-8"), encoding="utf-8")
        out = node("--check", str(copy))
        assert out.returncode == 0, f"{js.name}: {out.stderr}"


def test_pages_set_text_only() -> None:
    """The pages build their elements with textContent (no innerHTML / outerHTML /
    insertAdjacentHTML / document.write)."""
    for name in ("charset.js", "screen.js", "gfx_logic.js"):
        text = (WEB / name).read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            assert bad not in text, (name, bad)
