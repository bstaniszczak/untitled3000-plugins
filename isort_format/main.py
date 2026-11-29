"""isort: the project's ``isort`` sorts the imports of the buffer, through stdin / stdout.

``isort [extra_args] --filename <file> -``: isort reads the buffer and finds the project's
configuration from the file's location (``pyproject.toml`` ``[tool.isort]``,
``setup.cfg``, ``.isort.cfg``, ``tox.ini`` …; its ``skip`` lists included). isort passes a
``--filename`` that does not exist on disk through unsorted, so for a file that is not
saved yet the name is left out and the configuration is found from the project folder.
"""

from __future__ import annotations

from collections.abc import Sequence

from untitled3000 import api

from .formatkit.engine import FailureKind, ToolSpec, first_line
from .formatkit.plugin import Formatter

NAME = "isort_format"


def build_args(filename: str | None, extra: Sequence[str]) -> list[str]:
    args = [*extra]
    if filename:
        args += ["--filename", filename]
    return [*args, "-"]


def failure(returncode: int, stderr: str) -> tuple[FailureKind, str] | None:
    if returncode == 0:
        return None
    return "error", f"isort failed (exit {returncode}): {first_line(stderr) or 'no message'}"


SPEC = ToolSpec(
    plugin=NAME,
    tool="isort",
    label="isort",
    command_id=f"{NAME}.sort_imports",
    order=10,
    build_args=build_args,
    failure=failure,
    filename_must_exist=True,
    done_message="imports sorted",
    unchanged_message="imports already sorted",
)


def activate(ctx: api.PluginContext) -> None:
    Formatter(ctx, SPEC).activate()
