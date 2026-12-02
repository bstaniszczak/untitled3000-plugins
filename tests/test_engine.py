"""One formatting run with the fake tool: every outcome, and the safety rules."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from black_format.formatkit.engine import (
    Failed,
    Formatted,
    Outcome,
    ToolSettings,
    Unchanged,
    declared_encoding,
    format_text,
    is_python,
    plan_invocation,
)
from black_format.main import SPEC as BLACK
from isort_format.main import SPEC as ISORT
from tests.conftest import fake_tool


def run(
    text: str,
    mode: str,
    *,
    path: Path | None = None,
    root: Path | None = None,
    spec: Any = BLACK,
    **kw,
) -> Outcome:
    settings = ToolSettings(tool_path=tuple(fake_tool(mode)), **kw)
    return asyncio.run(format_text(spec, text, path=path, root=root, settings=settings))


def test_formatted() -> None:
    out = run("a=b\nc = d\n", "format")
    assert isinstance(out, Formatted)
    assert out.text == "a = b\nc = d\n"
    assert out.invocation.source == "setting"


def test_unchanged() -> None:
    assert isinstance(run("a = b\n", "echo"), Unchanged)


def test_blank_buffer_is_not_sent() -> None:
    assert run("  \n\n", "fail") == Unchanged()


def test_crlf_buffer_keeps_crlf() -> None:
    out = run("a=b\r\nc=d\r\n", "format")
    assert isinstance(out, Formatted)
    assert out.text == "a = b\r\nc = d\r\n"


def test_text_mode_echo_is_not_a_change() -> None:
    """A tool echoing an excluded file in text mode turns LF into CRLF: no change."""
    assert isinstance(run("a = b\nc = d\n", "textmode"), Unchanged)


def test_syntax_error_changes_nothing() -> None:
    out = run("x = (\n", "syntax")
    assert isinstance(out, Failed)
    assert out.kind == "syntax"
    assert out.message == "cannot parse the file (line 3, column 7) — not formatted"
    assert "cannot parse" in out.detail


def test_tool_error() -> None:
    out = run("x = 1\n", "fail", spec=ISORT)
    assert isinstance(out, Failed)
    assert (out.kind, out.message) == ("error", "isort failed (exit 2): boom: something broke")


def test_empty_output_is_refused() -> None:
    out = run("x = 1\n", "empty")
    assert isinstance(out, Failed)
    assert "no text" in out.message


def test_output_must_be_utf8() -> None:
    out = run("x = 1\n", "notutf8")
    assert isinstance(out, Failed)
    assert "UTF-8" in out.message


def test_timeout() -> None:
    out = run("x = 1\n", "sleep", timeout_s=1.0)
    assert isinstance(out, Failed)
    assert out.kind == "timeout"
    assert out.message == "timed out after 1 s (setting black_format.timeout_s)"


def test_missing_tool(tmp_path: Path) -> None:
    empty = tmp_path / "bin"
    empty.mkdir()
    out = asyncio.run(
        format_text(
            BLACK,
            "x = 1\n",
            path=None,
            root=tmp_path,
            settings=ToolSettings(),
            search_path=str(empty),
        )
    )
    assert isinstance(out, Failed)
    assert out.kind == "missing"
    assert "uv" in out.message


def test_missing_tool_path_setting(tmp_path: Path) -> None:
    settings = ToolSettings(tool_path=(str(tmp_path / "nope"),))
    out = asyncio.run(format_text(BLACK, "x = 1\n", path=None, root=tmp_path, settings=settings))
    assert isinstance(out, Failed)
    assert out.kind == "config"
    assert "black_format.tool_path" in out.message


def test_non_utf8_coding_cookie_is_refused() -> None:
    out = run("# -*- coding: latin-1 -*-\nx = 1\n", "format")
    assert isinstance(out, Failed)
    assert out.kind == "encoding"
    assert declared_encoding("#!/usr/bin/env python\n# coding=utf-8\n") == "utf-8"
    assert isinstance(run("# coding: utf-8\na=b\n", "format"), Formatted)


def _args(out: Outcome) -> dict[str, object]:
    assert isinstance(out, Formatted)
    return json.loads(out.text)


def test_black_arguments_and_cwd(project: Path) -> None:
    f = project / "pkg" / "mod.py"
    out = run("x = 1\n", "args", path=f, root=project, extra_args=("--preview",))
    got = _args(out)
    assert got["args"] == ["-q", "--preview", "--stdin-filename", str(f), "-"]
    assert Path(str(got["cwd"])) == project


def test_isort_arguments_need_an_existing_file(project: Path) -> None:
    f = project / "pkg" / "mod.py"
    assert _args(run("import os\n", "args", path=f, root=project, spec=ISORT))["args"] == ["-"]
    f.write_text("import os\n", encoding="utf-8")
    assert _args(run("import os\n", "args", path=f, root=project, spec=ISORT))["args"] == [
        "--filename",
        str(f),
        "-",
    ]


def test_file_outside_the_project_runs_in_its_folder(project: Path, tmp_path: Path) -> None:
    f = tmp_path / "elsewhere" / "x.py"
    f.parent.mkdir()
    got = _args(run("x = 1\n", "args", path=f, root=project))
    assert Path(str(got["cwd"])) == f.parent


def test_untitled_buffer_has_no_file_name() -> None:
    assert _args(run("x = 1\n", "args"))["args"] == ["-q", "-"]


def test_plan_sets_utf8_io(project: Path) -> None:
    inv = plan_invocation(
        BLACK,
        path=None,
        root=project,
        settings=ToolSettings(tool_path=tuple(fake_tool("echo"))),
        environ={},
    )
    assert inv.env is not None and inv.env["PYTHONIOENCODING"] == "utf-8"
    assert inv.cwd == str(project)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, ToolSettings()),
        (
            {"on_save": False, "timeout_s": 2, "extra_args": ["--fast"], "tool_path": "/x/black"},
            ToolSettings(False, 2.0, ("--fast",), ("/x/black",)),
        ),
        (
            {"extra_args": "--line-length 100 --preview"},
            ToolSettings(extra_args=("--line-length", "100", "--preview")),
        ),
        ({"on_save": "yes", "timeout_s": -1, "extra_args": [1], "tool_path": 5}, ToolSettings()),
        ({"timeout_s": True}, ToolSettings()),
    ],
)
def test_settings_parsing(values: dict[str, object], expected: ToolSettings) -> None:
    assert ToolSettings.from_lookup(lambda k, d: values.get(k, d)) == expected


def test_is_python() -> None:
    assert is_python("python", None)
    assert is_python("plain", Path("x.pyi"))
    assert not is_python("markdown", Path("README.md"))
    assert not is_python("plain", None)


def test_plan_sets_pythonsafepath(project: Path) -> None:
    """`python -m black` in the project folder must not import the project's black.py."""
    inv = plan_invocation(
        BLACK,
        path=None,
        root=project,
        settings=ToolSettings(tool_path=tuple(fake_tool("echo"))),
        environ={},
    )
    assert inv.env is not None and inv.env["PYTHONSAFEPATH"] == "1"


def _make_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize("trusted", [True, False])
def test_untrusted_root_never_runs_the_projects_program(
    project: Path, tmp_path: Path, trusted: bool
) -> None:
    import sys

    scripts = "Scripts" if sys.platform == "win32" else "bin"
    ext = ".exe" if sys.platform == "win32" else ""
    venv_black = _make_exe(project / ".venv" / scripts / f"black{ext}")
    py_black = _make_exe(project / "env" / scripts / f"black{ext}")
    _make_exe(project / "env" / scripts / f"python{ext}")
    on_path = _make_exe(tmp_path / "bin" / f"black{ext}")
    inv = plan_invocation(
        BLACK,
        path=None,
        root=project,
        settings=ToolSettings(),
        trusted=trusted,
        environ={},
        search_path=str(on_path.parent),
        read_python=lambda _root: "env",
    )
    if trusted:
        assert inv.argv[0] == str(py_black)
    else:
        assert inv.argv[0] == str(on_path)
        assert str(venv_black) not in inv.argv and str(py_black) not in inv.argv
