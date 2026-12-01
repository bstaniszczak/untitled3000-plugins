"""Vim text objects (``iw`` ``a(`` ``i"`` ``ip`` ``it`` …). Pure, on a line-based buffer.

A text object returns a :class:`Span` — start and end positions (end exclusive) and whether
it is linewise — or None when there is no such object around the cursor.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass

from .motions import Lines, Pos, char_class, first_nonblank, scan_pair


@dataclass(frozen=True)
class Span:
    start: Pos
    end: Pos  # exclusive; for a linewise span: the last line, column ignored
    linewise: bool = False


BRACKETS = {
    "(": ("(", ")"), ")": ("(", ")"), "b": ("(", ")"),
    "{": ("{", "}"), "}": ("{", "}"), "B": ("{", "}"),
    "[": ("[", "]"), "]": ("[", "]"),
    "<": ("<", ">"), ">": ("<", ">"),
}  # fmt: skip
QUOTES = ('"', "'", "`")
OBJECTS = frozenset([*BRACKETS, *QUOTES, "w", "W", "p", "s", "t"])
TAG_LIMIT = 2_000_000  # characters: a bigger buffer has no tag objects (it would be slow)
_TAG = re.compile(r"<(/?)([A-Za-z][\w:.-]*)(?:\s[^<>]*?)?(/?)>")


def text_object(kind: str, obj: str, buf: Lines, pos: Pos, count: int = 1) -> Span | None:
    """``kind`` ``i`` (inner) or ``a`` (a / around); ``obj`` the object character."""
    inner = kind == "i"
    if obj in ("w", "W"):
        return _word(buf, pos, inner, obj == "W", count)
    if obj in BRACKETS:
        opener, closer = BRACKETS[obj]
        return _brackets(buf, pos, opener, closer, inner, count)
    if obj in QUOTES:
        return _quotes(buf, pos, obj, inner)
    if obj == "p":
        return _paragraph(buf, pos, inner, count)
    if obj == "s":
        return _sentence(buf, pos, inner)
    if obj == "t":
        return _tag(buf, pos, inner, count)
    return None


def tag_pairs(text: str) -> list[tuple[int, int, int, int]]:
    """Matching ``<name …>`` … ``</name>`` pairs in ``text`` as offsets (open start, open
    end, close start, close end). Self-closing tags and stray closers are skipped; a closer
    closes the nearest open tag of its name (unclosed ones inside it are dropped)."""
    pairs: list[tuple[int, int, int, int]] = []
    stack: list[tuple[str, int, int]] = []
    for m in _TAG.finditer(text):
        closing, name, selfclosing = m.group(1), m.group(2).lower(), m.group(3)
        if selfclosing:
            continue
        if not closing:
            stack.append((name, m.start(), m.end()))
            continue
        for i in range(len(stack) - 1, -1, -1):
            if stack[i][0] == name:
                _, a, b = stack[i]
                pairs.append((a, b, m.start(), m.end()))
                del stack[i:]
                break
    return pairs


def _tag(buf: Lines, pos: Pos, inner: bool, count: int) -> Span | None:
    """``it`` / ``at``: the ``count``-th tag block around the cursor (a cursor on a tag
    counts as inside its block)."""
    lines = [buf.line(i) for i in range(buf.line_count())]
    starts = [0]
    for text in lines:
        starts.append(starts[-1] + len(text) + 1)
    if starts[-1] > TAG_LIMIT:
        return None
    text = "\n".join(lines)
    cur = starts[pos[0]] + pos[1]
    around = sorted((p for p in tag_pairs(text) if p[0] <= cur < p[3]), key=lambda p: p[3] - p[0])
    if len(around) < count:
        return None
    a, b, c, d = around[count - 1]

    def at(off: int) -> Pos:
        line = bisect_right(starts, off) - 1
        return line, off - starts[line]

    return Span(at(b), at(c)) if inner else Span(at(a), at(d))


def _word(buf: Lines, pos: Pos, inner: bool, big: bool, count: int) -> Span | None:
    line, col = pos
    text = buf.line(line)
    if not text:
        return None
    col = min(col, len(text) - 1)

    def run_end(i: int) -> int:
        c = char_class(text[i], big)
        while i < len(text) and char_class(text[i], big) == c:
            i += 1
        return i

    def run_start(i: int) -> int:
        c = char_class(text[i], big)
        while i > 0 and char_class(text[i - 1], big) == c:
            i -= 1
        return i

    start = run_start(col)
    end = run_end(col)
    on_blank = char_class(text[col], big) == 0
    for _ in range(count - 1):  # iw with a count: following runs (words and blanks alike)
        if end < len(text):
            end = run_end(end)
    if inner:
        return Span((line, start), (line, end))
    if on_blank:  # "a word" on blanks: the blanks and the following word
        if end < len(text):
            end = run_end(end)
        return Span((line, start), (line, end))
    # trailing blanks, or (none) the leading ones
    if end < len(text) and char_class(text[end], big) == 0:
        end = run_end(end)
    elif start > 0 and char_class(text[start - 1], big) == 0:
        start = run_start(start - 1)
    return Span((line, start), (line, end))


def _brackets(
    buf: Lines, pos: Pos, opener: str, closer: str, inner: bool, count: int
) -> Span | None:
    text = buf.line(pos[0])
    here = text[pos[1]] if pos[1] < len(text) else ""
    open_pos: Pos | None = None
    search: Pos | None = pos
    if here == opener:  # on a bracket: that pair is the innermost one
        open_pos, count = pos, count - 1
        search = _step_back(buf, pos)
    elif here == closer:
        open_pos, count = scan_pair(buf, pos, opener, closer, forward=False), count - 1
        search = _step_back(buf, open_pos) if open_pos else None
    else:  # the cursor's character is no bracket: scan back from it
        search = pos if text else _step_back(buf, pos)
    for _ in range(count):
        open_pos = _enclosing_opener(buf, search, opener, closer) if search else None
        if open_pos is None:
            return None
        search = _step_back(buf, open_pos)
    if open_pos is None:
        return None
    close_pos = scan_pair(buf, open_pos, opener, closer, forward=True)
    if close_pos is None:
        return None
    if not inner:
        return Span(open_pos, (close_pos[0], close_pos[1] + 1))
    start: Pos = (open_pos[0], open_pos[1] + 1)
    end: Pos = close_pos
    # a block: brackets on their own lines keep their lines (di{ empties the body only)
    if start[1] >= len(buf.line(start[0])) and start[0] < end[0]:
        if not buf.line(end[0])[: end[1]].strip():
            if end[0] - 1 < start[0] + 1:
                return Span((start[0] + 1, 0), (start[0] + 1, 0))
            return Span((start[0] + 1, 0), (end[0] - 1, 0), linewise=True)
        start = (start[0] + 1, 0)
    return Span(start, end)


def _step_back(buf: Lines, p: Pos) -> Pos | None:
    """The position before ``p``; at a line start: the previous line's last character."""
    if p[1] > 0:
        return p[0], p[1] - 1
    line = p[0] - 1
    while line >= 0:
        if buf.line(line):
            return line, len(buf.line(line)) - 1
        line -= 1
    return None


def _enclosing_opener(buf: Lines, pos: Pos, opener: str, closer: str) -> Pos | None:
    """The nearest unmatched ``opener`` at or before ``pos`` (scanning backwards)."""
    depth = 0
    line, col = pos
    while line >= 0:
        text = buf.line(line)
        col = min(col, len(text) - 1)
        while col >= 0:
            ch = text[col]
            if ch == closer:
                depth += 1
            elif ch == opener:
                if depth == 0:
                    return line, col
                depth -= 1
            col -= 1
        line -= 1
        col = 1 << 30
    return None


def _quotes(buf: Lines, pos: Pos, q: str, inner: bool) -> Span | None:
    line, col = pos
    text = buf.line(line)
    marks = [i for i, ch in enumerate(text) if ch == q and (i == 0 or text[i - 1] != "\\")]
    pair: tuple[int, int] | None = None
    for a, b in zip(marks[::2], marks[1::2], strict=False):
        if a <= col <= b:
            pair = (a, b)
            break
    if pair is None:  # the first quoted string after the cursor
        pair = next(
            ((a, b) for a, b in zip(marks[::2], marks[1::2], strict=False) if a > col), None
        )
    if pair is None:
        return None
    a, b = pair
    if inner:
        return Span((line, a + 1), (line, b))
    end = b + 1
    start = a
    if end < len(text) and text[end] in " \t":
        while end < len(text) and text[end] in " \t":
            end += 1
    else:
        while start > 0 and text[start - 1] in " \t":
            start -= 1
    return Span((line, start), (line, end))


def _paragraph(buf: Lines, pos: Pos, inner: bool, count: int) -> Span:
    line = pos[0]
    last = buf.line_count() - 1

    def blank(n: int) -> bool:
        return not buf.line(n).strip()

    kind = blank(line)
    start = line
    while start > 0 and blank(start - 1) == kind:
        start -= 1
    end = line
    for i in range(count):
        if i:
            if end >= last:
                break
            end += 1
            kind = blank(end)
        while end < last and blank(end + 1) == kind:
            end += 1
    if not inner and end < last:
        k = blank(end + 1)
        end += 1
        while end < last and blank(end + 1) == k:
            end += 1
    return Span((start, 0), (end, 0), linewise=True)


def _sentence(buf: Lines, pos: Pos, inner: bool) -> Span | None:
    """``is`` / ``as`` on the current line: text between sentence ends (``.`` ``!`` ``?``)."""
    line, col = pos
    text = buf.line(line)
    if not text:
        return None
    start = 0
    for i in range(min(col, len(text)) - 1, -1, -1):
        if text[i] in ".!?" and (i + 1 >= len(text) or text[i + 1] in " \t"):
            start = i + 1
            break
    while start < len(text) and text[start] in " \t":
        start += 1
    end = len(text)
    for i in range(max(col, start), len(text)):
        if text[i] in ".!?" and (i + 1 >= len(text) or text[i + 1] in " \t"):
            end = i + 1
            break
    if not inner:
        while end < len(text) and text[end] in " \t":
            end += 1
    return Span((line, start), (line, end))


__all__ = ["OBJECTS", "Span", "first_nonblank", "text_object"]
