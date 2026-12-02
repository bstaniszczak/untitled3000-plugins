"""The tool lookup order: tool_path → project.json interpreter → .venv → PATH → uvx."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from shared.formatkit.lookup import (
    IS_WINDOWS,
    ConfigError,
    ToolNotFound,
    parse_tool_path,
    project_python,
    resolve_native,
)

EXE = ".exe" if IS_WINDOWS else ""
BIN = "Scripts" if IS_WINDOWS else "bin"


def make_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.fixture
def empty_path(tmp_path: Path) -> str:
    d = tmp_path / "empty-bin"
    d.mkdir()
    return str(d)


def write_project_json(root: Path, text: str) -> None:
    (root / ".untitled").mkdir(parents=True, exist_ok=True)
    (root / ".untitled" / "project.json").write_text(text, encoding="utf-8")


def test_nothing_found(project: Path, empty_path: str) -> None:
    with pytest.raises(ToolNotFound, match="black not found"):
        resolve_native("black", root=project, search_path=empty_path)


def test_venv_beats_path(project: Path, tmp_path: Path) -> None:
    on_path = make_exe(tmp_path / "bin" / f"black{EXE}")
    venv_black = make_exe(project / ".venv" / BIN / f"black{EXE}")
    r = resolve_native("black", root=project, search_path=str(on_path.parent))
    assert (r.source, r.argv) == ("venv", (str(venv_black),))


def test_dot_venv_beats_venv(project: Path, empty_path: str) -> None:
    make_exe(project / "venv" / BIN / f"isort{EXE}")
    dot = make_exe(project / ".venv" / BIN / f"isort{EXE}")
    assert resolve_native("isort", root=project, search_path=empty_path).argv == (str(dot),)


def test_venv_without_the_tool_falls_through_to_path(project: Path, tmp_path: Path) -> None:
    make_exe(project / ".venv" / BIN / f"python{EXE}")
    on_path = make_exe(tmp_path / "bin" / f"black{EXE}")
    r = resolve_native("black", root=project, search_path=str(on_path.parent))
    assert r.source == "path"
    assert Path(r.argv[0]).name.lower() == f"black{EXE}"


def test_project_interpreter_beats_venv(project: Path, tmp_path: Path, empty_path: str) -> None:
    make_exe(project / ".venv" / BIN / f"black{EXE}")
    other = tmp_path / "envs" / "tools"
    make_exe(other / BIN / f"python{EXE}")
    chosen = make_exe(other / BIN / f"black{EXE}")
    for value in (str(other), str(other / BIN / f"python{EXE}")):  # venv folder or executable
        r = resolve_native("black", root=project, python=value, search_path=empty_path)
        assert (r.source, r.argv) == ("project", (str(chosen),))


def test_project_interpreter_relative_to_root(project: Path, empty_path: str) -> None:
    chosen = make_exe(project / "env" / BIN / f"black{EXE}")
    make_exe(project / "env" / BIN / f"python{EXE}")
    r = resolve_native("black", root=project, python="env", search_path=empty_path)
    assert r.argv == (str(chosen),)


def test_project_interpreter_without_the_tool_falls_through(
    project: Path, tmp_path: Path, empty_path: str
) -> None:
    other = tmp_path / "envs" / "bare"
    make_exe(other / BIN / f"python{EXE}")
    venv_black = make_exe(project / ".venv" / BIN / f"black{EXE}")
    r = resolve_native("black", root=project, python=str(other), search_path=empty_path)
    assert (r.source, r.argv) == ("venv", (str(venv_black),))


def test_uvx_then_uv_tool_run(project: Path, tmp_path: Path) -> None:
    bin_dir = tmp_path / "uvbin"
    uv = make_exe(bin_dir / f"uv{EXE}")
    r = resolve_native("isort", root=project, search_path=str(bin_dir))
    assert r.source == "uvx"
    assert r.argv[1:] == ("tool", "run", "isort")
    assert Path(r.argv[0]).name.lower() == uv.name.lower()
    make_exe(bin_dir / f"uvx{EXE}")
    r = resolve_native("isort", root=project, search_path=str(bin_dir))
    assert r.argv[1:] == ("isort",)
    assert Path(r.argv[0]).stem.lower() == "uvx"


def test_tool_path_wins_and_keeps_its_arguments(
    project: Path, tmp_path: Path, empty_path: str
) -> None:
    make_exe(project / ".venv" / BIN / f"black{EXE}")
    py = make_exe(tmp_path / "x" / f"python{EXE}")
    r = resolve_native(
        "black", root=project, tool_path=(str(py), "-m", "black"), search_path=empty_path
    )
    assert (r.source, r.argv) == ("setting", (str(py), "-m", "black"))


def test_tool_path_relative_to_root(project: Path, empty_path: str) -> None:
    tool = make_exe(project / "tools" / f"black{EXE}")
    rel = os.path.join("tools", f"black{EXE}")
    assert resolve_native("black", root=project, tool_path=(rel,), search_path=empty_path).argv == (
        str(tool),
    )


def test_missing_tool_path_is_an_error_not_a_fallback(project: Path, empty_path: str) -> None:
    make_exe(project / ".venv" / BIN / f"black{EXE}")
    with pytest.raises(ConfigError, match="nope"):
        resolve_native("black", root=project, tool_path=("nope/black",), search_path=empty_path)
    with pytest.raises(ConfigError):
        resolve_native(
            "black", root=project, tool_path=("no-such-command",), search_path=empty_path
        )


def test_parse_tool_path() -> None:
    assert parse_tool_path("") == ()
    assert parse_tool_path("  ") == ()
    assert parse_tool_path(" /x/black ") == ("/x/black",)
    assert parse_tool_path(["python", "-m", "black"]) == ("python", "-m", "black")
    assert parse_tool_path([1, 2]) == ()
    assert parse_tool_path(None) == ()


def test_project_python_forms(project: Path) -> None:
    assert project_python(None) is None
    assert project_python(project) is None  # no project.json
    write_project_json(project, '{\n  // jsonc\n  "python": ".venv",\n}')
    assert project_python(project) == ".venv"
    write_project_json(project, '{"python": {"interpreter": " /usr/bin/python3 "}}')
    assert project_python(project) == "/usr/bin/python3"
    write_project_json(project, '{"python": 3}')
    assert project_python(project) is None
    write_project_json(project, "{broken")
    assert project_python(project) is None


# -- an untrusted folder must not choose the program ---------------------------------------
def test_untrusted_ignores_venv_and_project_interpreter(project: Path, tmp_path: Path) -> None:
    make_exe(project / ".venv" / BIN / f"black{EXE}")
    make_exe(project / "venv" / BIN / f"black{EXE}")
    make_exe(project / "env" / BIN / f"black{EXE}")
    make_exe(project / "env" / BIN / f"python{EXE}")
    on_path = make_exe(tmp_path / "bin" / f"black{EXE}")
    r = resolve_native(
        "black", root=project, python="env", search_path=str(on_path.parent), trusted=False
    )
    assert (r.source, r.argv) == ("path", (str(on_path),))
    r = resolve_native(
        "black", root=project, python="env", search_path=str(on_path.parent), trusted=True
    )
    assert r.source == "project"


def test_untrusted_falls_back_to_uvx(project: Path, tmp_path: Path) -> None:
    make_exe(project / ".venv" / BIN / f"black{EXE}")
    uvx = make_exe(tmp_path / "bin" / f"uvx{EXE}")
    r = resolve_native("black", root=project, search_path=str(uvx.parent), trusted=False)
    assert (r.source, r.argv) == ("uvx", (str(uvx), "black"))


def test_untrusted_nothing_but_the_venv_is_not_found(project: Path, empty_path: str) -> None:
    make_exe(project / ".venv" / BIN / f"black{EXE}")
    with pytest.raises(ToolNotFound):
        resolve_native("black", root=project, search_path=empty_path, trusted=False)


def test_untrusted_relative_tool_path_is_not_resolved_in_the_project(
    project: Path, empty_path: str
) -> None:
    make_exe(project / "tools" / f"fmt{EXE}")
    with pytest.raises(ConfigError):
        resolve_native(
            "black", root=project, tool_path=("tools/fmt",), search_path=empty_path, trusted=False
        )


def test_find_program_never_looks_in_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from shared.formatkit.lookup import find_program

    here = make_exe(tmp_path / "work" / f"black{EXE}")
    monkeypatch.chdir(here.parent)
    assert find_program("black", os.pathsep.join(["", ".", "work"])) is None
    assert find_program("black", str(here.parent)) == str(here)
