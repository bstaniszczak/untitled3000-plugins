"""Black Formatter: the project's ``black`` on the buffer, through stdin / stdout.

``black -q [extra_args] --stdin-filename <file> -``: black reads the buffer, finds the
project's configuration from the file name (``pyproject.toml`` ``[tool.black]``,
``--force-exclude`` included) and writes the formatted file. Exit 123 = the file cannot
be parsed (black then echoes the input — never used).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from untitled3000 import api

from .formatkit.engine import FailureKind, ToolSpec, first_line
from .formatkit.plugin import Formatter

NAME = "black_format"
SYNTAX_ERROR = 123
_POSITION = re.compile(r":(\d+):(\d+)(?::|$)")


def build_args(filename: str | None, extra: Sequence[str]) -> list[str]:
    args = ["-q", *extra]
    if filename:
        args += ["--stdin-filename", filename]
    return [*args, "-"]


def failure(returncode: int, stderr: str) -> tuple[FailureKind, str] | None:
    if returncode == 0:
        return None
    line = first_line(stderr)
    if returncode == SYNTAX_ERROR and "cannot parse" in line.lower():
        m = _POSITION.search(line)
        where = f" (line {m.group(1)}, column {m.group(2)})" if m else ""
        return "syntax", f"cannot parse the file{where} — not formatted"
    return "error", f"black failed (exit {returncode}): {line or 'no message'}"


SPEC = ToolSpec(
    plugin=NAME,
    tool="black",
    label="black",
    command_id=f"{NAME}.format_file",
    order=20,
    build_args=build_args,
    failure=failure,
    filename_must_exist=False,
    done_message="formatted",
    unchanged_message="already formatted",
)


def activate(ctx: api.PluginContext) -> None:
    Formatter(ctx, SPEC).activate()
