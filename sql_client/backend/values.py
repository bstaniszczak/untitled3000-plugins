"""Cell values of a result: what the grid shows (JSON for the page) and what a CSV export
writes. Standard library only (the drivers' value types are standard Python types)."""

from __future__ import annotations

import datetime as dt
import decimal
import json
import math
import uuid
from collections.abc import Sequence
from typing import Any

MAX_TEXT = 2000
"""Characters of a long text sent to the grid; the rest is left out (the export has it)."""
HEX_PREVIEW = 32
"""Bytes of a binary value shown as hex in the grid."""

NUMERIC_TYPES = (int, float, decimal.Decimal)


def _iso(value: dt.date | dt.time) -> str:
    return value.isoformat()


def display(value: Any) -> Any:
    """A cell for the grid: ``None`` (NULL), a string, or for binary data
    ``{"hex": <first bytes as hex>, "size": <bytes>}`` and for a cut text
    ``{"text": <start>, "length": <characters>}``. Numbers become exact strings (a JS number
    cannot hold a 64-bit integer or a decimal), dates and times ISO 8601."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        return {"hex": data[:HEX_PREVIEW].hex(), "size": len(data)}
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            return {"text": value[:MAX_TEXT], "length": len(value)}
        return value
    return text(value)


def text(value: Any) -> str:
    """A non-NULL value as text — the CSV form (binary data as ``\\x`` + hex, like
    PostgreSQL's ``bytea`` output)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return repr(value)
    if isinstance(value, (int, decimal.Decimal)):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return _iso(value)
    if isinstance(value, dt.timedelta):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(value).hex()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
"""What a spreadsheet may read as the start of a formula (CSV / formula injection)."""


def csv_text(text_: str) -> str:
    """A text for a CSV cell that a spreadsheet will not run: one starting with
    :data:`FORMULA_START` gets a ``'`` in front (OWASP's advice; the spreadsheet shows the
    text, the ``'`` stays in the file)."""
    return "'" + text_ if text_.startswith(FORMULA_START) else text_


def csv_value(value: Any) -> str:
    """A cell for a CSV file: NULL is an empty field; a text from the database is
    neutralised (:func:`csv_text`) — numbers, dates and the rest are written as they are
    (``-5`` stays a number)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return csv_text(value)
    return text(value)


def display_rows(rows: Sequence[Sequence[Any]]) -> list[list[Any]]:
    return [[display(v) for v in row] for row in rows]


def numeric_columns(rows: Sequence[Sequence[Any]], width: int) -> list[bool]:
    """Per column: every non-NULL value of ``rows`` is a number (the grid aligns those
    right)."""
    out = [True] * width
    seen = [False] * width
    for row in rows:
        for i, v in enumerate(row[:width]):
            if v is None:
                continue
            seen[i] = True
            if isinstance(v, bool) or not isinstance(v, NUMERIC_TYPES):
                out[i] = False
    return [o and s for o, s in zip(out, seen, strict=True)]
