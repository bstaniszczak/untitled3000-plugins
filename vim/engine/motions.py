"""Vim motions on a line-based buffer. Pure: positions are ``(line, column)`` pairs.

A motion returns a :class:`Target` — where the cursor goes and how an operator treats the
text up to it (``:help exclusive`` / ``inclusive`` / ``linewise``) — or None when it fails
(``fx`` with no ``x``, ``%`` without a bracket); a failed motion cancels its operator.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

Pos = tuple[int, int]
Kind = Literal["exclusive", "inclusive", "linewise"]


class Lines(Protocol):
    def line_count(self) -> int: ...
    def line(self, n: int) -> str: ...


@dataclass(frozen=True)
class Target:
    pos: Pos
    kind: Kind
    keep_want: bool = False  # j / k / $ keep the wanted column


@dataclass
class MotionCtx:
    buf: Lines
    pos: Pos
    count: int = 1
    count_given: bool = False
    char: str | None = None  # f / t / F / T and marks
    curswant: int | None = None  # wanted column (-1: end of line)
    visible: tuple[int, int] | None = None  # first / last visible line (H M L)


# -- characters ---------------------------------------------------------------------------------
def char_class(ch: str, big: bool = False) -> int:
    """0 blank, 1 keyword (or any non-blank for WORD motions), 2 other."""
    if ch.isspace():
        return 0
    if big or ch.isalnum() or ch == "_":
        return 1
    return 2


def first_nonblank(text: str) -> int:
    return len(text) - len(text.lstrip(" \t"))


def _char(buf: Lines, p: Pos) -> str:
    text = buf.line(p[0])
    return text[p[1]] if p[1] < len(text) else "\n"


def _next(buf: Lines, p: Pos) -> Pos | None:
    """The next character position; an empty line is one position (column 0)."""
    line, col = p
    if col + 1 < len(buf.line(line)):
        return line, col + 1
    if line + 1 < buf.line_count():
        return line + 1, 0
    return None


def _prev(buf: Lines, p: Pos) -> Pos | None:
    line, col = p
    if col > 0:
        return line, col - 1
    if line > 0:
        return line - 1, max(len(buf.line(line - 1)) - 1, 0)
    return None


def _empty(buf: Lines, p: Pos) -> bool:
    return not buf.line(p[0])


def _last_pos(buf: Lines) -> Pos:
    last = buf.line_count() - 1
    return last, max(len(buf.line(last)) - 1, 0)


# -- word motions ---------------------------------------------------------------------------------
def word_forward(buf: Lines, p: Pos, big: bool) -> Pos:
    """``w`` / ``W``: the start of the next word; an empty line counts as a word. Past the
    last word: the end of the buffer (column = line length, for an operator)."""
    line, col = p
    text = buf.line(line)
    if col < len(text) and char_class(text[col], big) != 0:
        c0 = char_class(text[col], big)
        while col < len(text) and char_class(text[col], big) == c0:
            col += 1
    while col < len(text) and char_class(text[col], big) == 0:
        col += 1
    if col < len(text):
        return line, col
    for nxt in range(line + 1, buf.line_count()):
        t = buf.line(nxt)
        if not t:
            return nxt, 0
        fnb = first_nonblank(t)
        if fnb < len(t) and not t[fnb:].isspace():
            return nxt, fnb
    last = buf.line_count() - 1
    return last, len(buf.line(last))


def word_backward(buf: Lines, p: Pos, big: bool) -> Pos:
    """``b`` / ``B``."""
    cur = _prev(buf, p)
    while cur is not None and not _empty(buf, cur) and char_class(_char(buf, cur), big) == 0:
        cur = _prev(buf, cur)
    if cur is None:
        return 0, 0
    if _empty(buf, cur):
        return cur
    c = char_class(_char(buf, cur), big)
    while True:
        q = _prev(buf, cur)
        if q is None or q[0] != cur[0] or char_class(_char(buf, q), big) != c:
            return cur
        cur = q


def word_end(buf: Lines, p: Pos, big: bool) -> Pos:
    """``e`` / ``E``."""
    cur = _next(buf, p)
    while cur is not None and (_empty(buf, cur) or char_class(_char(buf, cur), big) == 0):
        cur = _next(buf, cur)
    if cur is None:
        return _last_pos(buf)
    c = char_class(_char(buf, cur), big)
    while True:
        nxt = _next(buf, cur)
        if nxt is None or nxt[0] != cur[0] or char_class(_char(buf, nxt), big) != c:
            return cur
        cur = nxt


def word_end_backward(buf: Lines, p: Pos, big: bool) -> Pos:
    """``ge`` / ``gE``: the end of the previous word (an empty line counts as one)."""
    cur: Pos | None
    if not _empty(buf, p) and char_class(_char(buf, p), big) != 0:
        c0 = char_class(_char(buf, p), big)
        cur = p
        q = _prev(buf, cur)
        while q is not None and q[0] == cur[0] and char_class(_char(buf, q), big) == c0:
            cur = q
            q = _prev(buf, cur)
        cur = q
    else:
        cur = _prev(buf, p)
    while cur is not None and not _empty(buf, cur) and char_class(_char(buf, cur), big) == 0:
        cur = _prev(buf, cur)
    return cur if cur is not None else (0, 0)


# -- finds on the line --------------------------------------------------------------------------
def find_in_line(
    text: str, col: int, ch: str, count: int, kind: str, *, repeat: bool = False
) -> int | None:
    """``f`` ``F`` ``t`` ``T``: the target column, None if not found."""
    if kind in ("f", "t"):
        start = col + 1
        if kind == "t" and repeat:
            start += 1  # ``;`` after ``t`` does not stick before the same character
        pos = start - 1
        for _ in range(count):
            pos = text.find(ch, pos + 1)
            if pos < 0:
                return None
        return pos - 1 if kind == "t" else pos
    end = col
    if kind == "T" and repeat:
        end -= 1
    pos = end
    for _ in range(count):
        pos = text.rfind(ch, 0, pos)
        if pos < 0:
            return None
    return pos + 1 if kind == "T" else pos


# -- brackets -------------------------------------------------------------------------------------
PAIRS = {"(": ")", "[": "]", "{": "}"}
CLOSERS = {v: k for k, v in PAIRS.items()}


def match_bracket(buf: Lines, p: Pos) -> Pos | None:
    """``%``: the bracket on or after the cursor (on its line) and its match."""
    text = buf.line(p[0])
    col = next((i for i in range(p[1], len(text)) if text[i] in PAIRS or text[i] in CLOSERS), None)
    if col is None:
        return None
    ch = text[col]
    if ch in PAIRS:
        return scan_pair(buf, (p[0], col), ch, PAIRS[ch], forward=True)
    return scan_pair(buf, (p[0], col), CLOSERS[ch], ch, forward=False)


def scan_pair(buf: Lines, start: Pos, opener: str, closer: str, *, forward: bool) -> Pos | None:
    """From the bracket at ``start``, the matching one (nesting counted, across lines)."""
    depth = 0
    cur: Pos | None = start
    step = _next if forward else _prev
    while cur is not None:
        ch = _char(buf, cur)
        if ch == opener:
            depth += 1 if forward else -1
        elif ch == closer:
            depth -= 1 if forward else -1
        if depth == 0:
            return cur
        cur = step(buf, cur)
    return None


# -- paragraphs -----------------------------------------------------------------------------------
def paragraph_forward(buf: Lines, line: int, count: int) -> Pos:
    last = buf.line_count() - 1
    for _ in range(count):
        while line < last and not buf.line(line).strip():
            line += 1
        while line < last and buf.line(line).strip():
            line += 1
        if line == last and buf.line(line).strip():
            return last, len(buf.line(last))
    return line, 0


def paragraph_backward(buf: Lines, line: int, count: int) -> Pos:
    for _ in range(count):
        while line > 0 and not buf.line(line).strip():
            line -= 1
        while line > 0 and buf.line(line).strip():
            line -= 1
    return line, 0


# -- the table ------------------------------------------------------------------------------------
def _clamp_line(buf: Lines, n: int) -> int:
    return max(0, min(n, buf.line_count() - 1))


def motion(token: str, c: MotionCtx) -> Target | None:
    """The motion ``token`` (``w``, ``gg``, ``f`` with ``c.char`` …) from ``c.pos``."""
    buf, (line, col), n = c.buf, c.pos, c.count
    text = buf.line(line)
    last = buf.line_count() - 1
    if token in ("h", "<Left>", "<BS>", "<C-h>"):
        if col == 0:
            return None if token == "h" else Target((line, 0), "exclusive")
        return Target((line, max(col - n, 0)), "exclusive")
    if token in ("l", "<Right>", " "):
        if not text:
            return None
        return Target((line, min(col + n, len(text))), "exclusive")  # dl on the last char
    if token in ("j", "<Down>", "<C-n>", "<C-j>", "k", "<Up>", "<C-p>"):
        down = token in ("j", "<Down>", "<C-n>", "<C-j>")
        target = line + n if down else line - n
        if target < 0 or target > last:
            if (down and line == last) or (not down and line == 0):
                return None
            target = _clamp_line(buf, target)
        want = c.curswant if c.curswant is not None else col
        tcol = len(buf.line(target)) if want == -1 else want
        return Target((target, tcol), "linewise", keep_want=True)
    if token in ("+", "<CR>", "-", "_"):
        if token == "-":
            target = line - n
        elif token == "_":
            target = line + n - 1
        else:
            target = line + n
        if target < 0 or target > last:
            return None
        return Target((target, first_nonblank(buf.line(target))), "linewise")
    if token in ("0", "<Home>"):
        return Target((line, 0), "exclusive")
    if token == "^":
        return Target((line, first_nonblank(text)), "exclusive")
    if token in ("$", "<End>"):
        target = _clamp_line(buf, line + n - 1)
        return Target((target, max(len(buf.line(target)) - 1, 0)), "inclusive", keep_want=True)
    if token == "g_":
        target = _clamp_line(buf, line + n - 1)
        t = buf.line(target)
        return Target((target, max(len(t.rstrip()) - 1, 0)), "inclusive")
    if token == "|":
        return Target((line, min(n - 1, max(len(text) - 1, 0))), "exclusive")
    if token in ("gg", "G"):
        target = _clamp_line(buf, n - 1) if c.count_given else 0 if token == "gg" else last
        return Target((target, first_nonblank(buf.line(target))), "linewise")
    if token in ("w", "W"):
        p = c.pos
        for _ in range(n):
            p = word_forward(buf, p, token == "W")
        return Target(p, "exclusive")
    if token in ("b", "B"):
        p = c.pos
        for _ in range(n):
            p = word_backward(buf, p, token == "B")
        return Target(p, "exclusive")
    if token in ("e", "E"):
        p = c.pos
        for _ in range(n):
            p = word_end(buf, p, token == "E")
        return Target(p, "inclusive")
    if token in ("ge", "gE"):
        p = c.pos
        for _ in range(n):
            p = word_end_backward(buf, p, token == "gE")
        return Target(p, "inclusive")
    if token in ("f", "F", "t", "T") and c.char:
        tcol = find_in_line(text, col, c.char, n, token)
        if tcol is None:
            return None
        return Target((line, tcol), "inclusive" if token in ("f", "t") else "exclusive")
    if token == "}":
        return Target(paragraph_forward(buf, line, n), "exclusive")
    if token == "{":
        return Target(paragraph_backward(buf, line, n), "exclusive")
    if token == "%":
        if c.count_given:  # N% goes to N percent of the file
            target = _clamp_line(buf, (n * (last + 1) + 99) // 100 - 1)
            return Target((target, first_nonblank(buf.line(target))), "linewise")
        p = match_bracket(buf, c.pos)
        return Target(p, "inclusive") if p is not None else None
    if token in ("H", "M", "L"):
        first, final = c.visible or (0, last)
        final = min(final, last)
        if token == "H":
            target = min(first + n - 1, final)
        elif token == "L":
            target = max(final - n + 1, first)
        else:
            target = (first + final) // 2
        return Target((target, first_nonblank(buf.line(target))), "linewise")
    return None


#: tokens :func:`motion` knows (the parser's lookup); ``f t F T`` take a character
MOTIONS = frozenset(
    {
        *"h l j k 0 ^ $ | w W b B e E G + - _ } { % H M L".split(),
        *"gg g_ ge gE <Left> <Right> <Up> <Down> <Home> <End> <BS> <CR>".split(),
        *"<C-h> <C-n> <C-p> <C-j>".split(),
        " ",
    }
)
CHAR_MOTIONS = frozenset("fFtT")
