"""Assembly View inside the real editor (plugin API 1.3): the preview opens next to a C
file, the page asks for the assembly, the session gets rows with source lines, and an edit
compiles again. Needs a C compiler (clang / gcc / cc) on PATH; skipped without one or on
editors without API 1.3."""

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

pytestmark = [
    pytest.mark.skipif(
        not hasattr(api.PluginContext, "diagnostics"),
        reason="asm_view needs plugin API 1.3 (editor 0.5.0)",
    ),
    pytest.mark.skipif(
        not any(shutil.which(c) for c in ("clang", "gcc", "cc")), reason="no C compiler"
    ),
]

PLUGIN_SRC = Path(__file__).resolve().parent.parent / "asm_view"
MODULE = "u3k_plugins.asm_view.main"
TIMEOUT = 30


@pytest.fixture
def asm_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    data = home / "data"
    (data / "plugins").mkdir(parents=True)
    shutil.copytree(PLUGIN_SRC, data / "plugins" / "asm_view",
                    ignore=shutil.ignore_patterns("__pycache__"))  # fmt: skip
    (data / "plugins.json").write_text(json.dumps({"asm_view": {"enabled": True}}))
    return home


@pytest.fixture
def frame(asm_home: Path, u3k: Any) -> Iterator[Any]:
    host = u3k.app.plugins
    host.start(defer=False)
    yield u3k
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def test_preview_compiles_and_follows_edits(frame: Any, tmp_path: Path) -> None:
    path = tmp_path / "a.c"
    path.write_text("int add(int a, int b) {\n  return a + b;\n}\n")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: MODULE in sys.modules and sys.modules[MODULE].PLUGIN is not None,
                timeout=TIMEOUT)  # fmt: skip
    assert frame.run_command("asm_view.show")
    plugin = sys.modules[MODULE].PLUGIN
    assert pump(lambda: len(plugin.sessions) == 1, timeout=TIMEOUT)
    (session,) = plugin.sessions.values()
    # which of lines 1-3 the instructions get depends on the compiler (gcc, clang, MSVC target)
    assert pump(lambda: bool(session.lines) and session.lines <= {1, 2, 3}, timeout=TIMEOUT), (
        session.lines
    )
    view.SetText(
        "int add(int a, int b) {\n  return a + b;\n}\n\nint twice(int x) {\n  return 2 * x;\n}\n"
    )
    assert pump(lambda: any(n >= 5 for n in session.lines), timeout=TIMEOUT), session.lines
