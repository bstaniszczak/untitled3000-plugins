"""Reading JSONC (comments, trailing commas): the plugin's connections in the user settings
file and in a project's ``.untitled/project.json``, each file on its own — the editor's
settings API gives the merged value only, while the connection form needs to know which
file a connection is in. Writing goes through the editor (``ctx.settings.set``). Standard
library only.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any


class JsoncError(ValueError):
    """The text is not valid JSONC (``line`` / ``col`` 1-based)."""

    def __init__(self, msg: str, line: int = 1, col: int = 1) -> None:
        super().__init__(f"{line}:{col}: {msg}")
        self.line = line
        self.col = col


class _Object(list[tuple[str, Any]]):
    """An object's members in their order (a key may come more than once)."""


def _scan(text: str, *, drop_comments: bool, drop_trailing_commas: bool) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':  # a string: copied verbatim, escapes included
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
            continue
        if drop_comments and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if drop_comments and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            end = n if j < 0 else j + 2
            out.append("".join(ch if ch == "\n" else " " for ch in text[i:end]))
            i = end
            continue
        if drop_trailing_commas and c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "]}":
                out.append(" ")
                i += 1
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _parse(text: str) -> Any:
    text = text.removeprefix("﻿")
    text = _scan(text, drop_comments=True, drop_trailing_commas=False)
    text = _scan(text, drop_comments=False, drop_trailing_commas=True)
    if not text.strip():
        return None
    try:
        return json.loads(text, object_pairs_hook=_Object)
    except json.JSONDecodeError as e:
        raise JsoncError(e.msg, e.lineno, e.colno) from None


def _plain(value: Any) -> Any:
    if isinstance(value, _Object):
        return {k: _plain(v) for k, v in value}  # the last spelling of a key wins
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def loads(text: str) -> Any:
    """The JSONC ``text`` as Python values (None for an empty text); :class:`JsoncError`."""
    return _plain(_parse(text))


def _find(node: _Object, path: list[str]) -> list[Any]:
    out: list[Any] = []
    for key, value in node:
        parts = key.split(".") if "." in key else [key]
        if parts != path[: len(parts)]:
            continue
        rest = path[len(parts) :]
        if not rest:
            out.append(value)
        elif isinstance(value, _Object):
            out.extend(_find(value, rest))
    return out


def get(text: str, path: Sequence[str]) -> Any:
    """The value at ``path`` — nested keys, or dotted ones (``"sql_client.connections"``,
    ``"settings": {"sql_client.connections": …}``); the last spelling wins, as in the
    editor's settings. None when it is not there."""
    root = _parse(text)
    if not isinstance(root, _Object):
        return None
    hits = _find(root, list(path))
    return _plain(hits[-1]) if hits else None
