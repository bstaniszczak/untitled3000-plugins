"""Cell values for the grid and CSV, and the streamed CSV export."""

from __future__ import annotations

import csv
import datetime as dt
import decimal
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from sql_client.backend import values
from sql_client.backend.export import ExportCancelled, write_csv


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (None, None),
        (True, "true"),
        (False, "false"),
        (12345678901234567890, "12345678901234567890"),
        (decimal.Decimal("1.10"), "1.10"),
        (0.5, "0.5"),
        (float("nan"), "NaN"),
        (float("-inf"), "-Infinity"),
        ("zażółć", "zażółć"),
        (dt.datetime(2026, 11, 30, 12, 5, 7), "2026-11-30T12:05:07"),
        (
            dt.datetime(2026, 11, 30, 12, 5, tzinfo=dt.timezone(dt.timedelta(hours=1))),
            "2026-11-30T12:05:00+01:00",
        ),
        (dt.date(2026, 1, 2), "2026-01-02"),
        (dt.time(23, 59, 1, 500), "23:59:01.000500"),
        (dt.timedelta(hours=1, minutes=2), "1:02:00"),
        (uuid.UUID(int=1), "00000000-0000-0000-0000-000000000001"),
        ({"a": [1, "ż"]}, '{"a": [1, "ż"]}'),
        ([1, 2], "[1, 2]"),
    ],
)
def test_display(value: Any, shown: Any) -> None:
    assert values.display(value) == shown


def test_binary_is_hex_and_size() -> None:
    data = bytes(range(100))
    cell = values.display(data)
    assert cell == {"hex": data[: values.HEX_PREVIEW].hex(), "size": 100}
    assert values.display(memoryview(b"\x01\x02")) == {"hex": "0102", "size": 2}
    assert values.csv_value(b"\x01\xff") == "\\x01ff"


def test_long_text_is_cut_for_the_grid_only() -> None:
    text = "x" * (values.MAX_TEXT + 10)
    assert values.display(text) == {"text": "x" * values.MAX_TEXT, "length": len(text)}
    assert values.csv_value(text) == text


def test_csv_value_null_is_empty() -> None:
    assert values.csv_value(None) == ""
    assert values.csv_value("") == ""
    assert values.csv_value(dt.date(2026, 1, 2)) == "2026-01-02"


def test_numeric_columns() -> None:
    rows = [(1, "a", None, True), (2.5, "b", None, False), (decimal.Decimal(3), None, None, None)]
    assert values.numeric_columns(rows, 4) == [True, False, False, False]
    assert values.numeric_columns([], 2) == [False, False]


def read(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def test_write_csv_streams_batches(tmp_path: Path) -> None:
    produced: list[int] = []

    def batches() -> Iterator[Sequence[Sequence[Any]]]:
        for i in range(5):
            produced.append(i)
            yield [(i, f"row {i}", None), (i, 'quote " and , comma', b"\x00")]

    seen: list[int] = []
    out = tmp_path / "out.csv"
    n = write_csv(out, ["id", "text", "blob"], batches(), progress=seen.append)
    assert n == 10
    assert seen == [2, 4, 6, 8, 10]
    rows = read(out)
    assert rows[0] == ["id", "text", "blob"]
    assert rows[1] == ["0", "row 0", ""]
    assert rows[2] == ["0", 'quote " and , comma', "\\x00"]
    assert len(rows) == 11
    assert out.read_bytes().count(b"\r\n") == 11
    assert not (tmp_path / "out.csv.part").exists()


def test_write_csv_delimiter(tmp_path: Path) -> None:
    out = tmp_path / "semi.csv"
    write_csv(out, ["a", "b"], [[(1, "x;y")]], delimiter=";")
    assert out.read_text(encoding="utf-8").splitlines() == ["a;b", '1;"x;y"']
    with pytest.raises(ValueError):
        write_csv(out, ["a"], [], delimiter=";;")


def test_cancelled_export_leaves_no_file(tmp_path: Path) -> None:
    out = tmp_path / "gone.csv"
    calls = iter([False, True])
    with pytest.raises(ExportCancelled):
        write_csv(out, ["a"], [[(1,)], [(2,)], [(3,)]], cancelled=lambda: next(calls, True))
    assert not out.exists()
    assert not (tmp_path / "gone.csv.part").exists()


def test_failed_export_keeps_an_older_file(tmp_path: Path) -> None:
    out = tmp_path / "keep.csv"
    out.write_text("old", encoding="utf-8")

    def broken() -> Iterator[Sequence[Sequence[Any]]]:
        yield [(1,)]
        raise RuntimeError("driver failed")

    with pytest.raises(RuntimeError):
        write_csv(out, ["a"], broken())
    assert out.read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize(
    ("value", "written"),
    [
        ('=HYPERLINK("http://x")', '\'=HYPERLINK("http://x")'),
        ("+1", "'+1"),
        ("-1+2", "'-1+2"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("\tx", "'\tx"),
        ("\rx", "'\rx"),
        ("a=b", "a=b"),
        ("", ""),
        (-5, "-5"),  # a number stays a number
        (decimal.Decimal("-1.5"), "-1.5"),
        (b"=x", r"\x3d78"),  # binary data: \x + hex, never a formula
    ],
)
def test_csv_neutralises_formulas_in_texts(value: Any, written: str) -> None:
    assert values.csv_value(value) == written


def test_write_csv_neutralises_cells_and_column_names(tmp_path: Path) -> None:
    target = tmp_path / "out.csv"
    write_csv(target, ["=cmd", "ok"], [[("=1+1", -3)]])
    with target.open(encoding="utf-8", newline="") as f:
        assert list(csv.reader(f)) == [["'=cmd", "ok"], ["'=1+1", "-3"]]
