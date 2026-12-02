"""Code Peek inside the real editor (plugin API 1.3): its environment (tree-sitter and the
grammars) is created with the editor's uv, the backend indexes a small project, and
Code Peek: Peek Type at Caret shows a type defined in another file, with its subtype.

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
    reason="code_peek needs plugin API 1.3 (editor 0.5.0)",
)

PLUGIN_SRC = Path(__file__).resolve().parent.parent / "code_peek"
MODULE = "u3k_plugins.code_peek.main"
ENV_TIMEOUT = 600  # creating the environment: tree-sitter and the grammars from PyPI
TIMEOUT = 60


@pytest.fixture
def peek_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    data = home / "data"
    (data / "plugins").mkdir(parents=True)
    shutil.copytree(
        PLUGIN_SRC, data / "plugins" / "code_peek", ignore=shutil.ignore_patterns("__pycache__")
    )
    (data / "plugins.json").write_text(json.dumps({"code_peek": {"enabled": True}}))
    return home


@pytest.fixture
def frame(peek_home: Path, u3k: Any) -> Iterator[Any]:
    host = u3k.app.plugins
    host.start(defer=False)
    rec = host.records["code_peek"]
    if rec.state == "env_missing":
        host.envs.ensure("code_peek", quiet=True)
        assert pump(lambda: rec.state != "env_missing", timeout=ENV_TIMEOUT), rec.error
    assert rec.state in ("inactive", "active"), rec.error
    yield u3k
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def test_peek_a_type_from_another_file(frame: Any, tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "shapes.py").write_text("class Shape:\n    def area(self):\n        return 0\n")
    square = proj / "square.py"
    square.write_text("from shapes import Shape\n\nclass Square(Shape):\n    side = 1\n")
    frame.open_file(square)
    assert pump(lambda: frame.find_view(square.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(square.resolve())
    frame.focus_view(view)
    assert pump(
        lambda: MODULE in sys.modules and sys.modules[MODULE].PEEK is not None, timeout=TIMEOUT
    )
    peek = sys.modules[MODULE].PEEK
    posted: list[Any] = []
    real = peek.pane.post
    peek.pane.post = lambda msg: (posted.append(msg), real(msg))  # type: ignore[method-assign]
    view.GotoPos(view.GetText().index("Shape):"))
    assert frame.run_command("code_peek.peek")

    def shown() -> bool:
        return any(
            m.get("kind") == "peek" and (m.get("type") or {}).get("name") == "Shape" for m in posted
        )

    assert pump(shown, timeout=TIMEOUT), posted[-3:]
    msg = next(m for m in reversed(posted) if m.get("kind") == "peek")
    assert Path(msg["type"]["path"]).name == "shapes.py"
    assert [s["name"] for s in msg["type"]["subtypes"]] == ["Square"]
    assert "return 0" not in msg["type"]["skeleton"]
