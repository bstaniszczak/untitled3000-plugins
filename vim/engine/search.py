"""Vim patterns on Python's ``re``: translation, case rules, searching with wrapscan, and
``:s`` replacement strings. Pure.

Supported (``:help pattern``): magic (default), ``\\v`` very magic, ``\\m``, ``\\M``,
``\\V`` very nomagic; ``\\c`` / ``\\C``; ``\\( \\) \\| \\+ \\? \\= \\{n,m} \\{-}``; ``\\< \\>``;
``\\zs`` (fixed-width text before it) and ``\\ze``; classes ``\\s \\S \\d \\D \\w \\W \\a \\A
\\l \\L \\u \\U \\x \\X \\h``; ``\\n`` (any line break), ``\\t``, ``\\_s`` ``\\_.``; ``~`` is
literal. Anything else unsupported raises :class:`PatternError` with a readable message.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass


class PatternError(ValueError):
    pass


CLASSES = {
    "s": r"[ \t]", "S": r"[^ \t\r\n]", "d": r"\d", "D": r"[^\d\r\n]", "w": r"[0-9A-Za-z_]",
    "W": r"[^0-9A-Za-z_\r\n]", "a": r"[A-Za-z]", "A": r"[^A-Za-z\r\n]", "l": r"[a-z]",
    "L": r"[^a-z\r\n]", "u": r"[A-Z]", "U": r"[^A-Z\r\n]", "x": r"[0-9A-Fa-f]",
    "X": r"[^0-9A-Fa-f\r\n]", "h": r"[A-Za-z_]", "H": r"[^A-Za-z_\r\n]",
}  # fmt: skip
EOL = r"(?:\r\n|\n|\r)"


@dataclass(frozen=True)
class Compiled:
    regex: re.Pattern[str]
    source: str


def has_upper(pattern: str) -> bool:
    """An uppercase letter that is not part of an escape (``\\S``, ``\\U``) — smartcase."""
    i = 0
    while i < len(pattern):
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i].isupper():
            return True
        i += 1
    return False


def translate(pattern: str) -> tuple[str, bool | None]:
    """Vim pattern → Python regex source, plus the case flag from ``\\c`` (True: ignore
    case) / ``\\C`` (False), None when neither is in the pattern."""
    out: list[str] = []
    case: bool | None = None
    magic = "m"  # v / m / M / V
    i = 0
    zs: int | None = None
    ze: int | None = None
    n = len(pattern)

    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            nxt = pattern[i + 1]
            i += 2
            if nxt in "vmMV":
                magic = nxt
                continue
            if nxt == "c":
                case = True
                continue
            if nxt == "C":
                case = False
                continue
            if nxt == "z" and i < n and pattern[i] in "se":
                if pattern[i] == "s":
                    zs = len(out)
                else:
                    ze = len(out)
                i += 1
                continue
            if nxt == "_" and i < n:
                kind = pattern[i]
                i += 1
                if kind == ".":
                    out.append(r"(?s:.)")
                elif kind in CLASSES:
                    out.append(f"(?:{CLASSES[kind]}|{EOL})")
                else:
                    raise PatternError(f"\\_{kind} is not supported")
                continue
            if nxt in CLASSES:
                out.append(CLASSES[nxt])
                continue
            if nxt == "n":
                out.append(EOL)
                continue
            if nxt == "t":
                out.append(r"\t")
                continue
            if nxt.isdigit() and nxt != "0":
                out.append("\\" + nxt)
                continue
            if magic == "v":  # very magic: an escaped operator is literal
                out.append(re.escape(nxt))
                continue
            # magic / nomagic: escaped operators
            if nxt == "(":
                out.append("(")
            elif nxt == ")":
                out.append(")")
            elif nxt == "|":
                out.append("|")
            elif nxt in "+?=":
                out.append("?" if nxt == "=" else nxt)
            elif nxt == "{":
                j = pattern.find("}", i)
                if j < 0:
                    raise PatternError("missing } after \\{")
                out.append(_braces(pattern[i:j].rstrip("\\")))
                i = j + 1
            elif nxt == "<":
                out.append(r"\b(?=\w)")
            elif nxt == ">":
                out.append(r"\b(?<=\w)")
            elif nxt in ".*[]~^$":
                if magic in "MV" and nxt in ".*[~":
                    out.append({".": ".", "*": "*", "[": "[", "~": "~"}[nxt])
                    if nxt == "[":
                        j, cls = _bracket(pattern, i)
                        out[-1] = cls
                        i = j
                else:
                    out.append(re.escape(nxt))
            elif nxt == "/" or nxt == "\\":
                out.append(re.escape(nxt))
            else:
                raise PatternError(f"\\{nxt} is not supported")
            continue
        i += 1
        if magic == "V":
            out.append(
                "^" if ch == "^" and i == 1 else "$" if ch == "$" and i == n else re.escape(ch)
            )
            continue
        if magic == "v" and ch in "()|+?=":
            out.append("?" if ch == "=" else ch)
            continue
        if magic == "v" and ch == "{":
            j = pattern.find("}", i)
            if j < 0:
                raise PatternError("missing }")
            out.append(_braces(pattern[i:j]))
            i = j + 1
            continue
        if magic == "v" and ch in "<>":
            out.append(r"\b(?=\w)" if ch == "<" else r"\b(?<=\w)")
            continue
        if ch == "[" and magic in "vm":
            j, cls = _bracket(pattern, i)
            out.append(cls)
            i = j
            continue
        if ch in ".*" and magic in "vm":
            out.append(ch)
            continue
        if ch == "^" and len(out) == 0:
            out.append("^")
            continue
        if ch == "$" and i == n:
            out.append("$")
            continue
        out.append(re.escape(ch))
    if zs is not None or ze is not None:
        start = zs or 0
        end = ze if ze is not None else len(out)
        pre, mid, post = "".join(out[:start]), "".join(out[start:end]), "".join(out[end:])
        src = (f"(?<={pre})" if pre else "") + mid + (f"(?={post})" if post else "")
        return src, case
    return "".join(out), case


def _braces(body: str) -> str:
    """``\\{n,m}`` / ``\\{-n,m}`` (lazy) → Python quantifiers."""
    lazy = body.startswith("-")
    body = body[1:] if lazy else body
    if not re.fullmatch(r"\d*(,\d*)?", body):
        raise PatternError(f"bad \\{{{body}}}")
    q = "*" if body in ("", ",") else "{" + body + "}"
    return q + ("?" if lazy else "")


def _bracket(pattern: str, i: int) -> tuple[int, str]:
    """A ``[...]`` class starting after ``[`` at ``i``: (index after it, Python class)."""
    j = i
    if j < len(pattern) and pattern[j] == "^":
        j += 1
    if j < len(pattern) and pattern[j] == "]":
        j += 1
    while j < len(pattern) and pattern[j] != "]":
        if pattern[j] == "\\" and j + 1 < len(pattern):
            j += 1
        j += 1
    if j >= len(pattern):
        return i, re.escape("[")  # no closing bracket: a literal [
    body = pattern[i:j]
    return j + 1, "[" + body.replace("[", r"\[") + "]"


def compile_pattern(pattern: str, *, ignorecase: bool = False, smartcase: bool = False) -> Compiled:
    src, case = translate(pattern)
    ignore = case if case is not None else (ignorecase and not (smartcase and has_upper(pattern)))
    try:
        regex = re.compile(src, re.MULTILINE | (re.IGNORECASE if ignore else 0))
    except re.error as e:
        raise PatternError(f"bad pattern {pattern!r}: {e}") from None
    return Compiled(regex, pattern)


@dataclass(frozen=True)
class Hit:
    start: int
    end: int
    wrapped: bool = False


def search(
    text: str, rx: re.Pattern[str], cursor: int, *, forward: bool, count: int = 1,
    wrapscan: bool = True,
) -> Hit | None:  # fmt: skip
    """The ``count``-th match from ``cursor`` (a match at the cursor itself is skipped),
    wrapping around the end / start when ``wrapscan``."""
    wrapped = False
    pos = cursor
    hit: Hit | None = None
    for _ in range(count):
        found = None
        if forward:
            m = rx.search(text, pos + 1) if pos + 1 <= len(text) else None
            while m is not None and m.start() == m.end() == pos:
                m = rx.search(text, m.end() + 1)
            if m is None and wrapscan:
                m = rx.search(text, 0)
                wrapped = True
            found = m
        else:
            last = None
            for m in rx.finditer(text, 0, max(pos, 0)) if pos > 0 else ():
                if m.start() < pos:
                    last = m
            if last is None and wrapscan:
                for m in rx.finditer(text):
                    last = m
                wrapped = True
            found = last
        if found is None:
            return None
        pos = found.start()
        hit = Hit(found.start(), found.end(), wrapped)
    return hit


def all_matches(text: str, rx: re.Pattern[str], limit: int = 5000) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for m in rx.finditer(text):
        if m.end() > m.start():
            out.append((m.start(), m.end()))
            if len(out) >= limit:
                break
    return out


# -- :s replacement ----------------------------------------------------------------------------
def replacer(rep: str, eol: str) -> Callable[[re.Match[str]], str]:
    """``:s`` replacement (``:help sub-replace-special``) → a function for ``re.sub``:
    ``&`` / ``\\0`` the match, ``\\1`` to ``\\9`` groups, ``\\r`` / ``\\n`` a line break,
    ``\\t``, ``\\&`` a literal ``&``, ``\\u \\l`` (next char) and ``\\U \\L … \\e \\E`` case."""
    parts: list[tuple[str, str]] = []  # (kind, value): text / group / case
    i = 0
    buf = ""
    while i < len(rep):
        ch = rep[i]
        if ch == "\\" and i + 1 < len(rep):
            nxt = rep[i + 1]
            i += 2
            if nxt.isdigit():
                parts.append(("text", buf))
                buf = ""
                parts.append(("group", nxt))
            elif nxt in "rn":
                buf += eol
            elif nxt == "t":
                buf += "\t"
            elif nxt in "uUlLeE":
                parts.append(("text", buf))
                buf = ""
                parts.append(("case", nxt))
            else:
                buf += nxt
            continue
        i += 1
        if ch == "&":
            parts.append(("text", buf))
            buf = ""
            parts.append(("group", "0"))
        else:
            buf += ch
    parts.append(("text", buf))

    def apply(m: re.Match[str]) -> str:
        out = ""
        one: str | None = None
        mode: str | None = None
        for kind, value in parts:
            if kind == "case":
                if value in "ul":
                    one = value
                else:
                    mode = None if value in "eE" else value
                continue
            piece = (m.group(int(value)) or "") if kind == "group" else value
            if mode == "U":
                piece = piece.upper()
            elif mode == "L":
                piece = piece.lower()
            if one and piece:
                piece = (piece[0].upper() if one == "u" else piece[0].lower()) + piece[1:]
                one = None
            out += piece
        return out

    return apply


def word_pattern(word: str, *, whole: bool) -> str:
    """``*`` / ``#`` (``whole``) and ``g*`` / ``g#``: the word as a very-nomagic pattern."""
    escaped = word.replace("\\", "\\\\")
    return ("\\V\\<" + escaped + "\\>") if whole and re.match(r"\w", word) else "\\V" + escaped
