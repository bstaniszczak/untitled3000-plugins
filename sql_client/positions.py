"""Where an SQL error goes in the editor: from what the database reports (a character
position in the statement, a line of it, or nothing) to a region of the file and the line
of its annotation. Positions are character offsets into the editor's text."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ErrorSpot:
    start: int
    end: int
    line: int  # 0-based line of the file (the annotation's)


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos)


def _word_end(text: str, pos: int, limit: int) -> int:
    end = pos
    while end < limit and (text[end].isalnum() or text[end] in "_$\"'`."):
        end += 1
    return end if end > pos else min(pos + 1, limit)


def _line_span(text: str, pos: int, lo: int, hi: int) -> tuple[int, int]:
    """The non-blank part of the line holding ``pos``, kept within ``lo .. hi``."""
    start = max(text.rfind("\n", 0, pos) + 1, lo)
    nl = text.find("\n", pos)
    end = min(hi, len(text) if nl < 0 else nl)
    while start < end and text[start] in " \t\r":
        start += 1
    while end > start and text[end - 1] in " \t\r":
        end -= 1
    return start, max(end, start)


def error_spot(
    text: str,
    stmt_start: int,
    stmt_end: int,
    *,
    position: int | None = None,
    line: int | None = None,
) -> ErrorSpot:
    """The region to underline for an error in ``text[stmt_start:stmt_end]``:

    * ``position`` (PostgreSQL: 1-based character in the statement) → the word there;
    * ``line`` (MySQL's "at line N": 1-based line of the statement) → that line;
    * neither → the statement's first line.
    """
    stmt_end = max(min(stmt_end, len(text)), stmt_start)
    if position is not None and position >= 1:
        pos = stmt_start + position - 1
        if stmt_start <= pos < stmt_end:
            return ErrorSpot(pos, _word_end(text, pos, stmt_end), _line_of(text, pos))
        if pos == stmt_end:  # "at end of input"
            start = max(stmt_end - 1, stmt_start)
            return ErrorSpot(start, stmt_end, _line_of(text, start))
    target = stmt_start
    if line is not None and line > 1:
        for _ in range(line - 1):
            nl = text.find("\n", target, stmt_end)
            if nl < 0:
                break
            target = nl + 1
    start, end = _line_span(text, target, stmt_start, stmt_end)
    return ErrorSpot(start, end, _line_of(text, start))
