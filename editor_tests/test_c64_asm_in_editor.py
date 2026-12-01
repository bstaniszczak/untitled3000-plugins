"""C64 Studio inside the real editor (plugin API 1.3): an assembly file gets its context
key (the key map's Ctrl+F5 / Ctrl+Shift+B) and the selection's cycles show in the plugin's
status field.

Run from an editor checkout with API 1.3 (editor 0.5.0); older editors skip it."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import pump
from untitled3000 import api

pytestmark = pytest.mark.skipif(
    not hasattr(api.PluginContext, "diagnostics"),
    reason="c64_asm needs plugin API 1.3 (editor 0.5.0)",
)

PLUGIN_SRC = Path(__file__).resolve().parent.parent / "c64_asm"
TIMEOUT = 30
SRC = (
    "BORDER = $d020\nstart:  lda #$00\n        sta BORDER\nloop    lda ($fb),y\n        bne loop\n"
)


@pytest.fixture
def c64_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    data = home / "data"
    (data / "plugins").mkdir(parents=True)
    shutil.copytree(
        PLUGIN_SRC, data / "plugins" / "c64_asm", ignore=shutil.ignore_patterns("__pycache__")
    )
    (data / "plugins.json").write_text(json.dumps({"c64_asm": {"enabled": True}}))
    return home


@pytest.fixture
def frame(c64_home: Path, u3k: Any) -> Iterator[Any]:
    host = u3k.app.plugins
    host.start(defer=False)
    yield u3k
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def test_cycles_of_the_selection(frame: Any, tmp_path: Path) -> None:
    path = tmp_path / "game.asm"
    path.write_text(SRC)
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.context_keys().get("c64_asm.file") is True, timeout=TIMEOUT)
    start = view.PositionFromLine(1)
    end = view.GetLineEndPosition(4)
    view.SetSelection(start, end)

    def field() -> str:
        return frame.ext.status.text("plugin:c64_asm.cycles")

    assert pump(lambda: field() == "Σ 13-16 cycles · 9 bytes", timeout=TIMEOUT), field()
