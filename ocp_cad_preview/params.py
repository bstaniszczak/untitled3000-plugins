"""The script's parameters (the *CAD Parameters* pane, like CQ-editor's): the module-level
constants a script assigns literally — ``width = 80.0``, ``holes = 4``, ``chamfer = True``,
``label = "A1"``, ``length, width = 80.0, 60.0``, ``n: int = 3`` — with where their literal
is in the text, so that a run can use other values without editing the file
(:func:`apply_overrides`: the literals replaced in the text the backend runs, on the same
lines) and *Write to code* can put them into the tab (:func:`edits`). Pure (standard
library only, ``ast``)."""

from __future__ import annotations

import ast
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

KINDS = ("bool", "int", "float", "str")
MAX_PARAMETERS = 200
MAX_STR = 1000


@dataclass(frozen=True)
class Param:
    """A literal module-level constant: ``begin`` / ``end`` are the character offsets of
    its literal (with a leading minus sign) in the text; ``line`` is 1-based."""

    name: str
    kind: str  # bool | int | float | str
    value: bool | int | float | str
    line: int
    begin: int
    end: int

    def message(self, override: Any = None, *, overridden: bool = False) -> dict[str, Any]:
        """A row of the pane: the code's value and the run's (``override``)."""
        return {
            "name": self.name,
            "kind": self.kind,
            "value": self.value,
            "line": self.line,
            "override": override if overridden else None,
            "overridden": overridden,
        }


def _literal(node: ast.expr) -> tuple[str, Any] | None:
    sign = 1
    target = node
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        sign = -1 if isinstance(node.op, ast.USub) else 1
        target = node.operand
    if not isinstance(target, ast.Constant):
        return None
    value = target.value
    if isinstance(value, bool):
        return None if target is not node else ("bool", value)
    if isinstance(value, int):
        return "int", sign * value
    if isinstance(value, float):
        return ("float", sign * value) if math.isfinite(value) else None
    if isinstance(value, str) and target is node and len(value) <= MAX_STR:
        return "str", value
    return None


class _Offsets:
    """``ast`` positions (1-based line, UTF-8 byte column) → character offsets."""

    def __init__(self, text: str) -> None:
        # lines as Python's tokenizer counts them: split at "\n" ("\r\n" keeps its "\r"),
        # not at the other characters str.splitlines() breaks at (form feed, U+2028 …)
        self.lines = [line + "\n" for line in text.split("\n")]
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line))

    def __call__(self, line: int, col: int) -> int:
        text = self.lines[line - 1] if 0 < line <= len(self.lines) else ""
        chars = len(text.encode("utf-8")[:col].decode("utf-8", errors="ignore"))
        return self.starts[line - 1] + chars


def _pairs(stmt: ast.stmt) -> Iterator[tuple[ast.Name, ast.expr]]:
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
        target, value = stmt.targets[0], stmt.value
        if isinstance(target, ast.Name):
            yield target, value
        elif (
            isinstance(target, ast.Tuple)
            and isinstance(value, ast.Tuple)
            and len(target.elts) == len(value.elts)
        ):
            for t, v in zip(target.elts, value.elts, strict=True):
                if isinstance(t, ast.Name):
                    yield t, v
    elif (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and stmt.value is not None
        and stmt.simple
    ):
        yield stmt.target, stmt.value


def find_parameters(text: str) -> list[Param]:
    """The parameters of a script, in the order of the text; a name assigned several times
    counts once (its first literal assignment); a script that does not parse has none."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return []
    offsets = _Offsets(text)
    out: list[Param] = []
    seen: set[str] = set()
    for stmt in tree.body:
        for target, value in _pairs(stmt):
            name = target.id
            if name in seen or name.startswith("_"):
                continue
            seen.add(name)
            literal = _literal(value)
            if literal is None or value.end_lineno is None or value.end_col_offset is None:
                continue
            kind, val = literal
            begin = offsets(value.lineno, value.col_offset)
            end = offsets(value.end_lineno, value.end_col_offset)
            out.append(Param(name, kind, val, value.lineno, begin, end))
            if len(out) >= MAX_PARAMETERS:
                return out
    return out


def coerce(kind: str, raw: Any) -> bool | int | float | str | None:
    """A value from the pane as a parameter of ``kind`` (None: not one)."""
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
            return raw.strip().lower() == "true"
        return None
    if kind == "int":
        if isinstance(raw, bool):
            return None
        if isinstance(raw, int):
            return raw
        if isinstance(raw, float) and raw.is_integer():
            return int(raw)
        if isinstance(raw, str):
            try:
                return int(raw.strip())
            except ValueError:
                return None
        return None
    if kind == "float":
        if isinstance(raw, bool):
            return None
        try:
            value = float(raw.strip()) if isinstance(raw, str) else float(raw)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None
    if kind == "str":
        return raw if isinstance(raw, str) and len(raw) <= MAX_STR else None
    return None


def code(value: Any) -> str:
    """A value as Python source (``repr``: one line, also for strings)."""
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e16:
        return f"{value:.1f}"
    return repr(value)


def edits(params: list[Param], values: Mapping[str, Any]) -> list[tuple[int, int, str]]:
    """``(begin, end, source)`` for the parameters with a value in ``values``, last first
    (so that applying them in this order keeps the earlier offsets right)."""
    out = [(p.begin, p.end, code(values[p.name])) for p in params if p.name in values]
    return sorted(out, reverse=True)


def apply_overrides(text: str, params: list[Param], overrides: Mapping[str, Any]) -> str:
    """``text`` with the literals of the overridden parameters replaced (same lines)."""
    for begin, end, source in edits(params, overrides):
        text = text[:begin] + source + text[end:]
    return text


def clean_overrides(params: list[Param], overrides: Mapping[str, Any]) -> dict[str, Any]:
    """The overrides that still fit (the parameter is there, of the same kind, and the value
    differs from the code's)."""
    by_name = {p.name: p for p in params}
    out = {}
    for name, value in overrides.items():
        p = by_name.get(name)
        if p is None or coerce(p.kind, value) is None:
            continue
        value = coerce(p.kind, value)
        if value != p.value or type(value) is not type(p.value):
            out[name] = value
    return out
