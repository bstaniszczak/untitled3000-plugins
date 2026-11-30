"""Error positions → the region to underline and the line of the annotation."""

from __future__ import annotations

from sql_client.positions import ErrorSpot, error_spot

TEXT = "select 1;\n\nSELECT id,\n       nmae\n  FROM users;\nselect 3;"
STMT = TEXT.index("SELECT id")
END = TEXT.index(";", STMT)


def test_postgres_position_marks_the_word() -> None:
    sql = TEXT[STMT:END]
    position = sql.index("nmae") + 1  # 1-based, in characters
    spot = error_spot(TEXT, STMT, END, position=position)
    assert TEXT[spot.start : spot.end] == "nmae"
    assert spot.line == 3


def test_position_counts_characters_not_bytes() -> None:
    text = "select 'zażółć', nmae from t"
    position = text.index("nmae") + 1
    spot = error_spot(text, 0, len(text), position=position)
    assert text[spot.start : spot.end] == "nmae"


def test_position_on_punctuation_marks_one_character() -> None:
    text = "select (1"
    spot = error_spot(text, 0, len(text), position=8)
    assert text[spot.start : spot.end] == "("


def test_position_at_the_end_of_input() -> None:
    text = "select 1 +"
    spot = error_spot(text, 0, len(text), position=len(text) + 1)
    assert spot == ErrorSpot(len(text) - 1, len(text), 0)


def test_position_outside_the_statement_falls_back_to_its_first_line() -> None:
    spot = error_spot(TEXT, STMT, END, position=10_000)
    assert TEXT[spot.start : spot.end] == "SELECT id,"
    assert spot.line == 2


def test_mysql_line_marks_that_line() -> None:
    spot = error_spot(TEXT, STMT, END, line=3)
    assert TEXT[spot.start : spot.end] == "FROM users"
    assert spot.line == 4


def test_no_position_marks_the_first_line() -> None:
    spot = error_spot(TEXT, STMT, END)
    assert TEXT[spot.start : spot.end] == "SELECT id,"
    assert spot.line == 2


def test_line_beyond_the_statement_stays_inside() -> None:
    spot = error_spot(TEXT, STMT, END, line=99)
    assert STMT <= spot.start <= spot.end <= END


def test_crlf_text() -> None:
    text = "select 1;\r\nselect nmae\r\nfrom t"
    start = text.index("select nmae")
    spot = error_spot(text, start, len(text))
    assert text[spot.start : spot.end] == "select nmae"
    assert spot.line == 1
