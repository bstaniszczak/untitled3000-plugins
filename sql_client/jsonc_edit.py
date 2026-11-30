"""Read and edit JSONC (comments, trailing commas) **in place**: the user's settings file and
a project's ``.untitled/project.json`` keep their comments, layout and every other member
byte for byte. Standard library only.

The text is parsed into a tree of *spans* (start / end offsets of every value, member and
comma); an edit splices new text in:

* :func:`set_member` — set the value at a key path (nested objects; at the top level also a
  dotted key like ``"sql_client.connections"``), or insert it into the deepest existing
  object along the path;
* :func:`upsert_item` — in the list at a path, replace the object whose ``"name"`` matches
  (keeping the comments around it) or append a new one;
* :func:`remove_item` — drop such an object from the list.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_LITERALS = ("true", "false", "null")


class JsoncError(ValueError):
    """The text is not valid JSONC (``line`` / ``col`` 1-based)."""

    def __init__(self, msg: str, line: int = 1, col: int = 1) -> None:
        super().__init__(f"{line}:{col}: {msg}")
        self.line = line
        self.col = col


@dataclass
class Node:
    """A JSON value in the text: ``text[start:end]`` is its source."""

    kind: str  # "object" | "array" | "scalar"
    start: int
    end: int
    members: list[Member] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)


@dataclass
class Member:
    key: str
    key_start: int
    value: Node
    comma: int | None = None


@dataclass
class Item:
    value: Node
    comma: int | None = None


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.i = 0

    def error(self, msg: str) -> JsoncError:
        line = self.text.count("\n", 0, self.i) + 1
        col = self.i - (self.text.rfind("\n", 0, self.i) + 1) + 1
        return JsoncError(msg, line, col)

    def skip(self) -> None:
        t, n = self.text, len(self.text)
        while self.i < n:
            c = t[self.i]
            if c.isspace() or c == "﻿":
                self.i += 1
            elif t.startswith("//", self.i):
                j = t.find("\n", self.i)
                self.i = n if j == -1 else j
            elif t.startswith("/*", self.i):
                j = t.find("*/", self.i + 2)
                if j == -1:
                    raise self.error("unterminated block comment")
                self.i = j + 2
            else:
                return

    def value(self) -> Node:
        self.skip()
        if self.i >= len(self.text):
            raise self.error("value expected")
        c = self.text[self.i]
        if c == "{":
            return self.obj()
        if c == "[":
            return self.arr()
        start = self.i
        if c == '"':
            self.string()
            return Node("scalar", start, self.i)
        for lit in _LITERALS:
            if self.text.startswith(lit, self.i):
                self.i += len(lit)
                return Node("scalar", start, self.i)
        m = _NUMBER.match(self.text, self.i)
        if m:
            self.i = m.end()
            return Node("scalar", start, self.i)
        raise self.error(f"unexpected character {c!r}")

    def string(self) -> str:
        t = self.text
        start = self.i
        self.i += 1
        while self.i < len(t):
            c = t[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == '"':
                self.i += 1
                try:
                    return json.loads(t[start : self.i], strict=False)
                except json.JSONDecodeError:
                    raise self.error("bad string") from None
            self.i += 1
        raise self.error("unterminated string")

    def obj(self) -> Node:
        node = Node("object", self.i, -1)
        self.i += 1
        while True:
            self.skip()
            if self.i >= len(self.text):
                raise self.error("'}' expected")
            if self.text[self.i] == "}":
                self.i += 1
                node.end = self.i
                return node
            if self.text[self.i] != '"':
                raise self.error("member name expected")
            key_start = self.i
            key = self.string()
            self.skip()
            if not self.text.startswith(":", self.i):
                raise self.error("':' expected")
            self.i += 1
            member = Member(key, key_start, self.value())
            node.members.append(member)
            self.skip()
            if self.text.startswith(",", self.i):
                member.comma = self.i
                self.i += 1
            elif not self.text.startswith("}", self.i):
                raise self.error("',' or '}' expected")

    def arr(self) -> Node:
        node = Node("array", self.i, -1)
        self.i += 1
        while True:
            self.skip()
            if self.i >= len(self.text):
                raise self.error("']' expected")
            if self.text[self.i] == "]":
                self.i += 1
                node.end = self.i
                return node
            item = Item(self.value())
            node.items.append(item)
            self.skip()
            if self.text.startswith(",", self.i):
                item.comma = self.i
                self.i += 1
            elif not self.text.startswith("]", self.i):
                raise self.error("',' or ']' expected")


def parse(text: str) -> Node | None:
    """The span tree of the text's single value; None for an empty (or comment-only) text."""
    p = _Parser(text)
    p.skip()
    if p.i >= len(text):
        return None
    node = p.value()
    p.skip()
    if p.i < len(text):
        raise p.error("end of text expected")
    return node


def to_python(text: str, node: Node) -> Any:
    if node.kind == "object":
        return {m.key: to_python(text, m.value) for m in node.members}
    if node.kind == "array":
        return [to_python(text, it.value) for it in node.items]
    return json.loads(text[node.start : node.end], strict=False)


def loads(text: str) -> Any:
    """Parse JSONC; None for an empty text. Raises :class:`JsoncError`."""
    node = parse(text)
    return None if node is None else to_python(text, node)


# -- helpers -------------------------------------------------------------------------------------
def _line_start(text: str, pos: int) -> int:
    return text.rfind("\n", 0, pos) + 1


def _indent_at(text: str, pos: int) -> str:
    start = _line_start(text, pos)
    m = re.match(r"[ \t]*", text[start:pos])
    return m.group(0) if m else ""


_LINE_REST = re.compile(r"[ \t]*(?:/\*(?:(?!\*/)[^\n])*\*/[ \t]*)*(?://[^\n]*)?(?=\r?\n|$)")


def _after_line_comment(text: str, pos: int) -> int:
    """``pos`` moved past trailing spaces and comments on its line, if nothing else follows
    on that line."""
    m = _LINE_REST.match(text, pos)
    if m is None:
        return pos
    end = m.end()
    return end - 1 if text.startswith("\r\n", end - 1) else end


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _child_indent(text: str, container: Node, siblings: Sequence[int]) -> str:
    if siblings:
        return _indent_at(text, siblings[0])
    return _indent_at(text, container.start) + "  "


def _step(text: str, container: Node, indent: str) -> str:
    parent = _indent_at(text, container.start)
    if indent.startswith(parent) and len(indent) > len(parent):
        return indent[len(parent) :]
    return "  "


def dumps(value: Any, *, indent: str, step: str, nl: str) -> str:
    """``value`` as JSON over several lines: nested lines start with ``indent`` plus one
    ``step`` per level (the first line has no indentation of its own)."""
    raw = json.dumps(value, ensure_ascii=False, indent=1)
    out = []
    for i, line in enumerate(raw.split("\n")):
        stripped = line.lstrip(" ")
        level = len(line) - len(stripped)
        out.append(stripped if i == 0 else indent + step * level + stripped)
    return nl.join(out)


def _insert(
    text: str, container: Node, siblings: list[tuple[int, int, int | None]], body: str
) -> str:
    """``body`` (already rendered, without indentation of its first line) as a new last
    entry of ``container``, on its own line."""
    nl = _newline(text)
    indent = _child_indent(text, container, [s[0] for s in siblings])
    parent_indent = _indent_at(text, container.start)
    if siblings:
        _first, last_end, last_comma = siblings[-1]
        trailing = last_comma is not None
        out = text
        if last_comma is None:
            out = out[:last_end] + "," + out[last_end:]
            pos = last_end + 1
        else:
            pos = last_comma + 1
        pos = _after_line_comment(out, pos)
        block = nl + indent + body + ("," if trailing else "")
        eol = out.find("\n", pos)
        rest_of_line = out[pos : eol if eol >= 0 else len(out)]
        if rest_of_line.strip():  # the closing bracket of a one-line container
            block += nl + parent_indent
        return out[:pos] + block + out[pos:]
    open_end = container.start + 1
    close = container.end - 1
    block = nl + indent + body
    if "\n" in text[open_end:close]:
        pos = _after_line_comment(text, open_end)
        return text[:pos] + block + text[pos:]
    return text[:open_end] + block + nl + parent_indent + text[close:]


# -- objects -------------------------------------------------------------------------------------
def find_values(text: str, path: Sequence[str]) -> list[Node]:
    """Every value node that sets ``path`` (nested keys; at the top level also dotted keys
    and, below a top-level key, a dotted rest: ``"settings": {"sql_client.connections": …}``)."""
    root = parse(text)
    if root is None or root.kind != "object":
        return []
    return _find(root, list(path))


def _find(node: Node, path: list[str]) -> list[Node]:
    out: list[Node] = []
    for m in node.members:
        if m.key == path[0]:
            if len(path) == 1:
                out.append(m.value)
            elif m.value.kind == "object":
                out.extend(_find(m.value, path[1:]))
        elif "." in m.key:
            parts = m.key.split(".")
            if parts == path[: len(parts)]:
                rest = path[len(parts) :]
                if not rest:
                    out.append(m.value)
                elif m.value.kind == "object":
                    out.extend(_find(m.value, rest))
    return out


def get(text: str, path: Sequence[str]) -> Any:
    """The value at ``path`` (the last spelling wins, like the editor's settings); None."""
    hits = find_values(text, path)
    return to_python(text, hits[-1]) if hits else None


def _empty_root(text: str) -> str:
    nl = _newline(text)
    base = text if not text or text.endswith("\n") else text + nl
    return base + "{" + nl + "}" + nl


def set_member(text: str, path: Sequence[str], value: Any) -> str:
    """``text`` with the value at ``path`` set to ``value`` (every spelling of it), or the
    member added to the deepest existing object along the path."""
    path = list(path)
    if not path:
        raise ValueError("empty path")
    root = parse(text)
    if root is None:
        text = _empty_root(text)
        root = parse(text)
        assert root is not None
    if root.kind != "object":
        raise JsoncError("the file must contain an object")
    nl = _newline(text)
    hits = _find(root, path)
    if hits:
        for node in sorted(hits, key=lambda n: n.start, reverse=True):
            indent = _indent_at(text, node.start)
            encoded = dumps(value, indent=indent, step="  ", nl=nl)
            text = text[: node.start] + encoded + text[node.end :]
        return text
    node = root
    depth = 0
    while depth < len(path) - 1:
        nxt = next((m.value for m in reversed(node.members) if m.key == path[depth]), None)
        if nxt is None or nxt.kind != "object":
            break
        node = nxt
        depth += 1
    siblings = [(m.key_start, m.value.end, m.comma) for m in node.members]
    indent = _child_indent(text, node, [s[0] for s in siblings])
    step = _step(text, node, indent)
    nested: Any = value
    for key in reversed(path[depth + 1 :]):
        nested = {key: nested}
    body = json.dumps(path[depth], ensure_ascii=False) + ": "
    body += dumps(nested, indent=indent, step=step, nl=nl)
    return _insert(text, node, siblings, body)


# -- lists of named objects ----------------------------------------------------------------------
def _list_at(text: str, path: Sequence[str]) -> Node | None:
    hits = [n for n in find_values(text, path) if n.kind == "array"]
    return hits[-1] if hits else None


def _named(text: str, node: Node, name: str) -> int:
    for i, it in enumerate(node.items):
        if it.value.kind != "object":
            continue
        for m in it.value.members:
            if m.key == "name" and m.value.kind == "scalar":
                try:
                    if json.loads(text[m.value.start : m.value.end]) == name:
                        return i
                except ValueError:
                    pass
    return -1


def upsert_item(
    text: str, path: Sequence[str], item: dict[str, Any], *, name: str | None = None
) -> str:
    """``text`` with ``item`` in the list at ``path``: it replaces the object whose
    ``"name"`` is ``name`` (default: ``item["name"]``), else it is appended; without the
    list, the list is created (:func:`set_member`)."""
    name = str(item.get("name")) if name is None else name
    node = _list_at(text, path)
    if node is None:
        return set_member(text, path, [item])
    nl = _newline(text)
    i = _named(text, node, name)
    siblings = [(it.value.start, it.value.end, it.comma) for it in node.items]
    indent = _child_indent(text, node, [s[0] for s in siblings])
    step = _step(text, node, indent)
    if i >= 0:
        old = node.items[i].value
        body = dumps(item, indent=_indent_at(text, old.start), step=step, nl=nl)
        return text[: old.start] + body + text[old.end :]
    return _insert(text, node, siblings, dumps(item, indent=indent, step=step, nl=nl))


def remove_item(text: str, path: Sequence[str], name: str) -> str:
    """``text`` without the object named ``name`` in the list at ``path`` (with its line
    and its comma); unchanged when there is none."""
    node = _list_at(text, path)
    if node is None:
        return text
    i = _named(text, node, name)
    if i < 0:
        return text
    item = node.items[i]
    start, end = item.value.start, item.value.end
    if item.comma is not None:
        end = item.comma + 1
    elif i > 0:  # the last item: take the comma of the one before it instead
        prev = node.items[i - 1]
        if prev.comma is not None:
            start = prev.comma
    # whole lines when the item stands on its own lines
    line_start = _line_start(text, start)
    if not text[line_start:start].strip():
        after = _after_line_comment(text, end)
        if after < len(text) and text[after] == "\r":
            after += 1
        if after < len(text) and text[after] == "\n" and text[end:after].strip() == "":
            return text[:line_start] + text[after + 1 :]
    return text[:start] + text[end:]
