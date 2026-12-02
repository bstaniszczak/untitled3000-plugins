"""CSV export, streamed: rows arrive in batches and go straight to the file — a result is
never held in memory as a whole. The file appears only when it is complete (written to
``<name>.part`` first, then renamed)."""

from __future__ import annotations

import contextlib
import csv
import os
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from .values import csv_text, csv_value


class ExportCancelled(Exception):
    """The export was cancelled; no file was left behind."""


def write_csv(
    path: str | os.PathLike[str],
    columns: Sequence[str],
    batches: Iterable[Sequence[Sequence[Any]]],
    *,
    delimiter: str = ",",
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[int], None] | None = None,
) -> int:
    """Write ``columns`` as the header and every row of ``batches`` to ``path`` (UTF-8,
    RFC 4180 quoting, ``\\r\\n`` line ends, NULL as an empty field; a text — a column name
    too — that a spreadsheet would read as a formula starts with ``'``). Returns the
    number of rows. ``cancelled()`` is asked between batches (:class:`ExportCancelled`);
    ``progress(rows)`` after each batch. The target folder must exist."""
    if len(delimiter) != 1:
        raise ValueError("the CSV delimiter must be one character")
    target = Path(path)
    part = target.with_name(target.name + ".part")
    rows = 0
    try:
        with part.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter=delimiter, lineterminator="\r\n")
            w.writerow([csv_text(str(c)) for c in columns])
            for batch in batches:
                if cancelled():
                    raise ExportCancelled("export cancelled")
                w.writerows([csv_value(v) for v in row] for row in batch)
                rows += len(batch)
                if progress is not None:
                    progress(rows)
        os.replace(part, target)
    except BaseException:
        with contextlib.suppress(OSError):
            part.unlink()
        raise
    return rows
