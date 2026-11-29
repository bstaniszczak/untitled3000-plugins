"""Which program to run for a tool (``black``, ``isort``) — the project's own one.

Order (:func:`resolve_native`), first hit wins:

1. the plugin's ``tool_path`` setting — a path (relative ones against the project root),
   a command on ``PATH``, or a list ``["python", "-m", "black"]``; when it is set but
   cannot be found that is an error (no silent fallback to another tool);
2. the project interpreter of ``.untitled/project.json`` (``"python"``: an executable, a
   command, a venv folder, or ``{"interpreter": …}`` — the editor's debugger reads the same
   key): the tool's script next to it (``<venv>/Scripts/black.exe``, ``<venv>/bin/black``);
3. the project's virtual environment ``<root>/.venv``, then ``<root>/venv``;
4. the tool on ``PATH``;
5. ``uvx <tool>`` (or ``uv tool run <tool>``) when uv is installed.

Blocking file checks: run off the GUI thread. ``search_path`` replaces ``PATH`` and
``windows`` the platform (tests).
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import jsonc

IS_WINDOWS = sys.platform == "win32"
VENV_DIRS = (".venv", "venv")
PROJECT_CONFIG = (".untitled", "project.json")


class ToolNotFound(Exception):
    """The tool is nowhere: not in the project, not on PATH, no uv."""


class ConfigError(Exception):
    """A setting points to something that does not exist."""


@dataclass(frozen=True, slots=True)
class Resolved:
    """The command prefix to run (the tool's arguments follow) and where it came from:
    ``setting`` | ``project`` | ``venv`` | ``path`` | ``uvx``."""

    argv: tuple[str, ...]
    source: str


def parse_tool_path(value: Any) -> tuple[str, ...]:
    """The ``tool_path`` setting as a command prefix: ``""`` / anything else → ``()``."""
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else ()
    if isinstance(value, Sequence) and value and all(isinstance(v, str) for v in value):
        return tuple(value)
    return ()


def project_python(root: Path | None) -> str | None:
    """The ``"python"`` value of ``<root>/.untitled/project.json`` (a string), else None.
    A missing or broken file counts as not set."""
    if root is None:
        return None
    try:
        text = root.joinpath(*PROJECT_CONFIG).read_text(encoding="utf-8")
        obj = jsonc.loads(text)
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    value = obj.get("python") if isinstance(obj, Mapping) else None
    if isinstance(value, Mapping):
        value = value.get("interpreter")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _which(name: str, search_path: str | None) -> str | None:
    return shutil.which(name, path=search_path) if search_path is not None else shutil.which(name)


def _has_dir(value: str, windows: bool) -> bool:
    return "/" in value or os.sep in value or (windows and ("\\" in value or ":" in value))


def _locate(value: str, root: Path | None, search_path: str | None, windows: bool) -> str | None:
    """An executable given as a path (relative to ``root``) or a command name."""
    v = os.path.expandvars(os.path.expanduser(value.strip()))
    if not v:
        return None
    if _has_dir(v, windows):
        p = Path(v)
        if not p.is_absolute() and root is not None:
            p = root / p
        if p.is_file():
            return str(p)
        return shutil.which(str(p))
    return _which(v, search_path)


def _bin_dir(venv: Path, windows: bool) -> Path:
    return venv / ("Scripts" if windows else "bin")


def _script(directory: Path, tool: str, windows: bool) -> Path | None:
    p = directory / (f"{tool}.exe" if windows else tool)
    return p if p.is_file() else None


def _interpreter(
    value: str, root: Path | None, search_path: str | None, windows: bool
) -> str | None:
    """The project interpreter as an executable (a venv folder → its python)."""
    v = os.path.expandvars(os.path.expanduser(value))
    if _has_dir(v, windows) or (root is not None and (root / v).is_dir()):  # ".venv" too
        p = Path(v)
        if not p.is_absolute() and root is not None:
            p = root / p
        if p.is_dir():
            exe = _bin_dir(p, windows) / ("python.exe" if windows else "python")
            return str(exe) if exe.is_file() else None
    return _locate(v, root, search_path, windows)


def _next_to_interpreter(exe: str, tool: str, windows: bool) -> Path | None:
    d = Path(exe).parent
    found = _script(d, tool, windows)
    if found is None and windows and d.name.lower() != "scripts":
        found = _script(d / "Scripts", tool, windows)  # a base install: python.exe + Scripts\
    return found


def resolve_native(
    tool: str,
    *,
    root: Path | None,
    tool_path: Sequence[str] = (),
    python: str | None = None,
    search_path: str | None = None,
    windows: bool = IS_WINDOWS,
) -> Resolved:
    """See the module docstring. Raises :class:`ConfigError` for a ``tool_path`` that is
    not there and :class:`ToolNotFound` when every step came up empty."""
    if tool_path:
        exe = _locate(tool_path[0], root, search_path, windows)
        if exe is None:
            raise ConfigError(f"tool_path {tool_path[0]!r} not found")
        return Resolved((exe, *tool_path[1:]), "setting")
    if python:
        exe = _interpreter(python, root, search_path, windows)
        script = _next_to_interpreter(exe, tool, windows) if exe else None
        if script is not None:
            return Resolved((str(script),), "project")
    if root is not None:
        for name in VENV_DIRS:
            script = _script(_bin_dir(root / name, windows), tool, windows)
            if script is not None:
                return Resolved((str(script),), "venv")
    found = _which(tool, search_path)
    if found:
        return Resolved((found,), "path")
    uvx = _which("uvx", search_path)
    if uvx:
        return Resolved((uvx, tool), "uvx")
    uv = _which("uv", search_path)
    if uv:
        return Resolved((uv, "tool", "run", tool), "uvx")
    raise ToolNotFound(
        f"{tool} not found: install it in the project's .venv, put it on PATH or install uv "
        "(then uvx runs it)"
    )
