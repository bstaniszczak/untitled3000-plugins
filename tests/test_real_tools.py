"""The real black and isort (dev dependencies): results, the project's config found from the
file name, and the isort → black chain of the save participants."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from typing import Any

import pytest

from black_format import main as black_main
from black_format.formatkit import process
from black_format.formatkit.engine import (
    Failed,
    Formatted,
    ToolSettings,
    Unchanged,
    format_text,
    judge,
    plan_invocation,
)
from isort_format import main as isort_main
from tests.conftest import real_tool
from tests.fakes import FakeContext, FakeView, FakeWindow, SaveChain

BLACK, ISORT = black_main.SPEC, isort_main.SPEC

PYPROJECT = """\
[tool.black]
line-length = 40

[tool.isort]
profile = "black"
line_length = 40
force_single_line = true
"""

LONG_DICT = "x = {'alpha': 1, 'beta': 2, 'gamma': 3, 'delta': 4}\n"  # > 40, < 88 columns

MESSY = """\
import sys, os
from collections import (OrderedDict, defaultdict)
def f(a,b):
    return {'a':a,'b':b, 'sum_of_both_values': a+b}
"""


def settings(tool: str) -> ToolSettings:
    return ToolSettings(timeout_s=60, tool_path=tuple(real_tool(tool)))


@pytest.fixture
def configured(project: Path) -> Path:
    (project / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    f = project / "pkg" / "mod.py"
    f.write_text(MESSY, encoding="utf-8")
    return f


def fmt(spec: Any, text: str, path: Path | None, root: Path | None, tool: str):
    return asyncio.run(format_text(spec, text, path=path, root=root, settings=settings(tool)))


def run_with_cwd(spec: Any, text: str, path: Path, cwd: Path, tool: str):
    """Like format_text, but the tool runs in ``cwd`` (outside the project): the config can
    only come from the file name."""
    inv = plan_invocation(spec, path=path, root=None, settings=settings(tool))
    inv = dataclasses.replace(inv, cwd=str(cwd))
    result = asyncio.run(
        process.run(inv.argv, stdin=text.encode(), cwd=inv.cwd, env=inv.env, timeout=60)
    )
    return judge(spec, text, result, inv)


def test_black_formats_with_the_project_line_length(configured: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out = run_with_cwd(BLACK, LONG_DICT, configured, elsewhere, "black")
    assert isinstance(out, Formatted)
    assert out.text == (  # line-length 40 from the project's pyproject.toml
        'x = {\n    "alpha": 1,\n    "beta": 2,\n    "gamma": 3,\n    "delta": 4,\n}\n'
    )


def test_black_without_the_config_uses_its_defaults(tmp_path: Path) -> None:
    f = tmp_path / "loose" / "x.py"
    f.parent.mkdir()
    out = fmt(BLACK, LONG_DICT, f, None, "black")
    assert isinstance(out, Formatted)
    assert out.text == 'x = {"alpha": 1, "beta": 2, "gamma": 3, "delta": 4}\n'


def test_black_syntax_error(configured: Path) -> None:
    out = fmt(BLACK, "def f(:\n    pass\n", configured, configured.parent.parent, "black")
    assert isinstance(out, Failed)
    assert out.kind == "syntax"
    assert "line 1" in out.message


def test_black_unchanged_and_crlf(configured: Path) -> None:
    assert isinstance(fmt(BLACK, "x = 1\n", configured, None, "black"), Unchanged)
    out = fmt(BLACK, "x=1\r\ny=2\r\n", configured, None, "black")
    assert isinstance(out, Formatted)
    assert out.text == "x = 1\r\ny = 2\r\n"


def test_black_force_exclude_is_respected(project: Path) -> None:
    (project / "pyproject.toml").write_text(
        "[tool.black]\nforce-exclude = 'skip_me'\n", encoding="utf-8"
    )
    f = project / "pkg" / "skip_me.py"
    assert isinstance(fmt(BLACK, "x=1\n", f, project, "black"), Unchanged)


def test_isort_uses_the_config_found_from_the_file(configured: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out = run_with_cwd(ISORT, MESSY, configured, elsewhere, "isort")
    assert isinstance(out, Formatted)
    head = out.text.split("def f")[0]
    assert head == (
        "import os\nimport sys\nfrom collections import OrderedDict\n"
        "from collections import defaultdict\n\n\n"
    )


def test_isort_unchanged_and_non_ascii(configured: Path) -> None:
    text = 'import os\nimport sys\n\nx = "zażółć gęślą jaźń"\n'
    configured.write_text(text, encoding="utf-8")
    assert isinstance(fmt(ISORT, text, configured, None, "isort"), Unchanged)
    out = fmt(ISORT, "import sys\nimport os\n\nx = 'ąę'\n", configured, None, "isort")
    assert isinstance(out, Formatted)
    assert out.text == "import os\nimport sys\n\nx = 'ąę'\n"


def test_isort_skip_config_is_respected(project: Path) -> None:
    (project / "pyproject.toml").write_text(
        '[tool.isort]\nskip = ["legacy.py"]\n', encoding="utf-8"
    )
    f = project / "pkg" / "legacy.py"
    f.write_text("import sys\nimport os\n", encoding="utf-8")
    assert isinstance(fmt(ISORT, "import sys\nimport os\n", f, project, "isort"), Unchanged)


def test_command_with_real_black_keeps_the_caret(configured: Path) -> None:
    root = configured.parent.parent
    window = FakeWindow(root)
    ctx = FakeContext("black_format", window, {"tool_path": real_tool("black"), "timeout_s": 60})
    black_main.activate(ctx)
    text = "x = 1\ndef f(a,b):\n    return a+b\ny = 2\n"
    view = FakeView(text, path=configured)
    caret = text.index("return") + 3
    view.set_selections([(caret, caret)])
    ctx.run_command("black_format.format_file", view)
    ctx.drain()
    new = view.text()
    assert new == "x = 1\n\n\ndef f(a, b):\n    return a + b\n\n\ny = 2\n"
    assert new[view.selections()[0].b :].startswith("urn a + b")
    assert view.edit_groups == 1
    assert all(op[3] != new for op in view.ops)  # never the whole text in one replace


def test_save_chain_runs_isort_then_black(configured: Path) -> None:
    root = configured.parent.parent
    chain = SaveChain()
    # activation order black first: the order comes from the participants, not activation
    for name, module, tool in (
        ("black_format", black_main, "black"),
        ("isort_format", isort_main, "isort"),
    ):
        settings = {"tool_path": real_tool(tool), "timeout_s": 60, "on_save": True}
        ctx = FakeContext(name, FakeWindow(root), settings, chain=chain)
        module.activate(ctx)
    out = asyncio.run(chain.run(MESSY, path=configured))
    assert chain.skipped == []
    assert out == (
        "import os\n"
        "import sys\n"
        "from collections import OrderedDict\n"
        "from collections import defaultdict\n"
        "\n"
        "\n"
        "def f(a, b):\n"
        "    return {\n"
        '        "a": a,\n'
        '        "b": b,\n'
        '        "sum_of_both_values": a + b,\n'
        "    }\n"
    )
    # the result is stable: both tools leave it alone
    assert isinstance(fmt(ISORT, out, configured, root, "isort"), Unchanged)
    assert isinstance(fmt(BLACK, out, configured, root, "black"), Unchanged)
