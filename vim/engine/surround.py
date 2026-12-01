"""surround.vim (``ys`` / ``yss`` / ``cs`` / ``ds`` / visual ``S``) and commentary.vim
(``gc``), on the engine's buffer.

Targets as in surround.vim: ``( [ {`` add a space inside, ``) ] }`` (and ``b r B``) do not;
``>`` / ``a`` are ``<`` … ``>``; ``<tag attr>`` (typed after ``<`` or ``t``) wraps in a tag;
any other character goes on both sides (quotes, ``*``, ``_`` …). For ``cs`` / ``ds`` the
old target ``t`` is the nearest tag, an opening bracket also takes the blanks inside.
"""

from __future__ import annotations

from typing import Protocol

from .motions import Lines, first_nonblank
from .textobjects import BRACKETS, QUOTES, text_object

PAIRS: dict[str, tuple[str, str]] = {
    "(": ("( ", " )"), ")": ("(", ")"), "b": ("(", ")"),
    "[": ("[ ", " ]"), "]": ("[", "]"), "r": ("[", "]"),
    "{": ("{ ", " }"), "}": ("{", "}"), "B": ("{", "}"),
    ">": ("<", ">"), "a": ("<", ">"),
}  # fmt: skip
OBJECT_OF = {"b": "(", "r": "[", "B": "{", "a": "<", "t": "t"}  # target → text object
OPENERS = "([{<"


class Buf(Lines, Protocol):
    def line_start(self, n: int) -> int: ...
    def line_of(self, pos: int) -> int: ...
    def length(self) -> int: ...
    def eol(self) -> str: ...
    def text_range(self, a: int, b: int) -> str: ...
    def replace(self, a: int, b: int, text: str) -> None: ...


def pair(target: str) -> tuple[str, str]:
    """The text that goes before and after for a ``ys`` / ``cs`` target."""
    if len(target) > 2 and target.startswith("<") and target.endswith(">"):
        name = target[1:-1].split()[0]
        return target, f"</{name}>"
    return PAIRS.get(target, (target, target))


def wrap(buf: Buf, a: int, b: int, target: str, *, lines: bool, whole_lines: bool) -> int:
    """``ys``: put ``target``'s pair around ``[a, b)``. ``whole_lines`` (``yss``): around the
    lines' text without their indentation; ``lines`` (a linewise motion): the pair on lines
    of their own. Returns where the cursor goes."""
    before, after = pair(target)
    if lines and not whole_lines:
        first, last = buf.line_of(a), buf.line_of(max(a, b - 1))
        text = buf.line(first)
        indent = text[: len(text) - len(text.lstrip())]
        eol = buf.eol()
        end = buf.line_start(last) + len(buf.line(last))
        buf.replace(end, end, eol + indent + after.strip())
        start = buf.line_start(first)
        buf.replace(start, start, indent + before.strip() + eol)
        return start + len(indent)
    if whole_lines:
        first, last = buf.line_of(a), buf.line_of(max(a, b - 1))
        a = buf.line_start(first) + first_nonblank(buf.line(first))
        b = buf.line_start(last) + len(buf.line(last).rstrip())
    else:  # trailing blanks (ysw) stay outside
        text = buf.text_range(a, b)
        b -= len(text) - len(text.rstrip(" \t"))
    buf.replace(b, b, after)
    buf.replace(a, a, before)
    return a


def find(buf: Buf, cur: tuple[int, int], target: str) -> tuple[int, int, int, int] | None:
    """The surrounding to change / delete: (outer start, inner start, inner end, outer end)
    as offsets, or None when there is none around the cursor."""
    obj = OBJECT_OF.get(target, target)
    if obj in BRACKETS or obj == "t":
        span = text_object("a", obj, buf, cur)
        inner = text_object("i", obj, buf, cur) if obj == "t" else None
        if span is None or span.linewise:
            return None
        oa, ob = _off(buf, span.start), _off(buf, span.end)
        if inner is not None:
            ia, ib = _off(buf, inner.start), _off(buf, inner.end)
        else:
            ia, ib = oa + 1, ob - 1
            if target in OPENERS:  # ds( also takes the blanks inside
                body = buf.text_range(ia, ib)
                ia += len(body) - len(body.lstrip(" \t"))
                ib -= len(body) - len(body.rstrip(" \t"))
                ib = max(ib, ia)
        return oa, ia, ib, ob
    if obj in QUOTES or (len(obj) == 1 and not obj.isalnum() and not obj.isspace()):
        text = buf.line(cur[0])
        col = cur[1]
        marks = [i for i, ch in enumerate(text) if ch == obj]
        for x, y in zip(marks[::2], marks[1::2], strict=False):
            if x <= col <= y:
                start = buf.line_start(cur[0])
                return start + x, start + x + 1, start + y, start + y + 1
        return None
    return None


def delete(buf: Buf, spans: tuple[int, int, int, int]) -> int:
    oa, ia, ib, ob = spans
    buf.replace(ib, ob, "")
    buf.replace(oa, ia, "")
    return oa


def change(buf: Buf, spans: tuple[int, int, int, int], target: str) -> int:
    oa, ia, ib, ob = spans
    before, after = pair(target)
    buf.replace(ib, ob, after)
    buf.replace(oa, ia, before)
    return oa


def toggle_comments(buf: Buf, first: int, last: int, token: str | tuple[str, str]) -> None:
    """``gc``: comment the lines ``first``..``last`` out, or in when every non-blank one is
    a comment already (commentary.vim). A line token goes after the lines' common
    indentation; a block pair wraps each line."""
    if isinstance(token, str):
        before, after = token + " ", ""
    else:
        before, after = token[0] + " ", " " + token[1]
    rows = [buf.line(n) for n in range(first, last + 1)]
    filled = [r for r in rows if r.strip()]
    if not filled:
        return
    commented = all(_is_comment(r, before, after) for r in filled)
    indent = min(len(r) - len(r.lstrip()) for r in filled)
    out = []
    for r in rows:
        if not r.strip():
            out.append(r)
        elif commented:
            out.append(_uncomment(r, before, after))
        else:
            out.append(r[:indent] + before + r[indent:] + after)
    a = buf.line_start(first)
    b = buf.line_start(last) + len(buf.line(last))
    buf.replace(a, b, buf.eol().join(out))


def _is_comment(row: str, before: str, after: str) -> bool:
    body = row.strip()
    return body.startswith(before.rstrip()) and body.endswith(after.lstrip())


def _uncomment(row: str, before: str, after: str) -> str:
    indent = row[: len(row) - len(row.lstrip())]
    body = row.strip()
    for head in (before, before.rstrip()):
        if body.startswith(head):
            body = body[len(head) :]
            break
    if after:
        for tail in (after, after.lstrip()):
            if body.endswith(tail):
                body = body[: len(body) - len(tail)]
                break
    return indent + body


def _off(buf: Buf, p: tuple[int, int]) -> int:
    return buf.line_start(p[0]) + p[1]
