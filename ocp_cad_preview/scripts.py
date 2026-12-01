"""Pure helpers about the script itself (no editor API): which CAD library it imports, the
line an error points at, the name at the caret, the templates of *CAD: New Script*."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from typing import Any

LIBRARIES = ("cadquery", "build123d")
#: the preview provider's content condition (API 1.3; searched in the first 64 KB with
#: ``re.MULTILINE``): an import of cadquery / build123d, as :func:`detect_library` sees it
CAD_CONTENT = (
    r"^[ \t]*(?:from[ \t]+(?:cadquery|build123d)(?:\.[\w.]*)?[ \t]+import\b"
    r"|import[ \t]+(?:[\w.]+(?:[ \t]+as[ \t]+\w+)?[ \t]*,[ \t]*)*(?:cadquery|build123d)\b)"
)
_IMPORT = re.compile(
    r"^[ \t]*(?:from[ \t]+(cadquery|build123d)(?:\.[\w.]*)?[ \t]+import\b"
    r"|import[ \t]+([\w., \t]+?)(?:[ \t]+as[ \t]+\w+)?[ \t]*(?:#[^\r\n]*)?\r?$)",
    re.MULTILINE,
)


def detect_library(text: str) -> str | None:
    """``"cadquery"``, ``"build123d"``, ``"mixed"`` (both) or None (neither) — by the
    script's own import statements (``import cadquery as cq``, ``from build123d import *``,
    also indented ones inside ``try`` / functions)."""
    found: set[str] = set()
    for m in _IMPORT.finditer(text):
        if m.group(1):
            found.add(m.group(1))
            continue
        for part in (m.group(2) or "").split(","):
            name = part.strip().split()[0] if part.strip() else ""
            top = name.split(".")[0]
            if top in LIBRARIES:
                found.add(top)
    if len(found) == 2:
        return "mixed"
    return next(iter(found), None)


def same_file(a: str | None, b: str | None) -> bool:
    """Two paths name the same file (case and separators as the system compares them)."""
    if not a or not b:
        return False
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _frames(error: Any) -> list[dict[str, Any]]:
    if not isinstance(error, dict):
        return []
    frames = [f for f in error.get("frames") or [] if isinstance(f, dict)]
    return [f for f in frames if isinstance(f.get("line"), int) and f["line"] >= 1]


def error_frame(error: Any, script: str | None) -> dict[str, Any] | None:
    """The frame of an ``ErrorInfo`` to mark in the script: the innermost one in the
    script's file (the paths already mapped to the editor's side — :func:`map_paths`),
    else None (the error is in another module)."""
    for f in reversed(_frames(error)):
        if same_file(str(f.get("file") or ""), script):
            return f
    return None


def problem_frames(error: Any, script: str | None) -> list[tuple[dict[str, Any], bool]]:
    """The frames of an ``ErrorInfo`` that become diagnostics, each with "it is in the
    script": the innermost one in the script and the innermost one of all when that is in
    another file (a jig module of the project)."""
    frames = _frames(error)
    out: list[tuple[dict[str, Any], bool]] = []
    mine = error_frame(error, script)
    if mine is not None:
        out.append((mine, True))
    if frames and frames[-1] is not mine and not same_file(str(frames[-1].get("file")), script):
        out.append((frames[-1], False))
    return out


def map_paths(result: Any, local: Callable[[str], str | None]) -> None:
    """The backend's paths in a ``RunResult`` (error frames, the objects' files, the
    imported modules) → the editor's, in place (``local``: ``Backend.local_path``; a path
    it cannot map stays as it is — WSL / Docker paths the editor cannot reach)."""
    if not isinstance(result, dict):
        return

    def mapped(path: Any) -> Any:
        return (local(path) or path) if isinstance(path, str) and path else path

    for f in _frames(result.get("error")):
        f["file"] = mapped(f.get("file"))
    for o in result.get("objects") or []:
        if isinstance(o, dict) and o.get("file"):
            o["file"] = mapped(o["file"])
    imports = result.get("imports")
    if isinstance(imports, list):
        result["imports"] = [mapped(p) for p in imports if isinstance(p, str) and p]


def error_summary(error: Any, limit: int = 300) -> str:
    """``"ValueError: No pending wires"`` — one line, shortened."""
    if not isinstance(error, dict):
        return "error"
    kind = str(error.get("type") or "Error")
    message = " ".join(str(error.get("message") or "").split())
    text = f"{kind}: {message}" if message else kind
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def identifier_at(text: str, pos: int) -> str | None:
    """The (dotted) name at or just before character offset ``pos`` — what *Inspect at
    caret* looks at: ``result`` in ``result.faces(">Z")`` with the caret anywhere in
    ``result``; ``a.b`` with the caret in ``b``. None on a number, keyword-free space or
    an operator."""
    pos = max(0, min(pos, len(text)))
    a = pos
    while a > 0 and (_ident_char(text[a - 1]) or text[a - 1] == "."):
        a -= 1
    b = pos
    while b < len(text) and _ident_char(text[b]):
        b += 1
    name = text[a:b].strip(".")
    if not name or not (name[0].isalpha() or name[0] == "_"):
        return None
    if any(not part or part[0].isdigit() for part in name.split(".")):
        return None
    return name


def line_offsets(text: str, line: int) -> tuple[int, int] | None:
    """Character offsets of the text of 1-based ``line`` without its indentation and line
    break (None: no such line)."""
    if line < 1:
        return None
    start = 0
    for _ in range(line - 1):
        nl = text.find("\n", start)
        if nl < 0:
            return None
        start = nl + 1
    end = text.find("\n", start)
    end = len(text) if end < 0 else end
    if end > start and text[end - 1] == "\r":
        end -= 1
    stripped = start
    while stripped < end and text[stripped] in " \t":
        stripped += 1
    if stripped == end:
        return (start, end)
    return (stripped, end)


TEMPLATES: dict[str, str] = {
    "cadquery": '''"""A CadQuery part (shown with OCP CAD Preview: save or CAD: Run)."""

import cadquery as cq

length, width, thickness = 80.0, 60.0, 10.0
hole = 22.0

result = (
    cq.Workplane("XY")
    .box(length, width, thickness)
    .faces(">Z")
    .workplane()
    .hole(hole)
    .edges("|Z")
    .fillet(2.0)
)

show_object(result, name="plate")
''',
    "build123d": '''"""A build123d part (shown with OCP CAD Preview: save or CAD: Run)."""

from build123d import *

length, width, thickness = 80.0, 60.0, 10.0
hole = 22.0

with BuildPart() as plate:
    Box(length, width, thickness)
    with Locations(plate.faces().sort_by(Axis.Z)[-1]):
        Hole(hole / 2)
    fillet(plate.edges().filter_by(Axis.Z), radius=2.0)

show_object(plate.part, name="plate")
''',
}


def summarize_names(names: Sequence[str], limit: int = 3) -> str:
    """``"a, b, c and 2 more"``."""
    names = [n for n in names if n]
    if len(names) <= limit:
        return ", ".join(names)
    return ", ".join(names[:limit]) + f" and {len(names) - limit} more"
