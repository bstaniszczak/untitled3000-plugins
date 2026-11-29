from __future__ import annotations

import itertools
import random

import pytest

from shared.formatkit.textedit import (
    CHAR_DIFF_LIMIT,
    Hunk,
    apply_hunks,
    detect_eol,
    line_hunks,
    map_offset,
    map_selections,
    split_lines,
    to_lf,
    with_eol,
)


@pytest.mark.parametrize(
    ("text", "lines"),
    [
        ("", []),
        ("a", ["a"]),
        ("a\n", ["a\n"]),
        ("a\nb", ["a\n", "b"]),
        ("a\r\nb\rc\n", ["a\r\n", "b\r", "c\n"]),
        ("\n\n", ["\n", "\n"]),
        ("a\x0cb\n", ["a\x0cb\n"]),  # form feed is not a line break for the editor
    ],
)
def test_split_lines(text: str, lines: list[str]) -> None:
    assert split_lines(text) == lines
    assert "".join(split_lines(text)) == text


def test_no_hunks_for_equal_texts() -> None:
    assert line_hunks("a\nb\n", "a\nb\n") == []


def test_hunks_touch_only_changed_lines() -> None:
    old = "import os\nx=1\ny = 2\nz=3\n"
    new = "import os\nx = 1\ny = 2\nz = 3\n"
    hunks = line_hunks(old, new)
    assert [(old[h.start : h.end], h.text) for h in hunks] == [
        ("x=1\n", "x = 1\n"),
        ("z=3\n", "z = 3\n"),
    ]
    assert apply_hunks(old, hunks) == new


def test_hunk_insertion_and_deletion() -> None:
    old = "a\nb\nc\n"
    assert [(h.start, h.end, h.text) for h in line_hunks(old, "a\nNEW\nb\nc\n")] == [
        (2, 2, "NEW\n")
    ]
    assert [(h.start, h.end, h.text) for h in line_hunks(old, "a\nc\n")] == [(2, 4, "")]


def test_hunks_reproduce_the_new_text_randomly() -> None:
    rng = random.Random(3000)
    words = ["import os\n", "x = 1\n", "\n", "def f():\n", "    pass\n", "y=2\n", "z"]
    for _ in range(300):
        old = "".join(rng.choice(words) for _ in range(rng.randint(0, 12)))
        new = "".join(rng.choice(words) for _ in range(rng.randint(0, 12)))
        hunks = line_hunks(old, new)
        assert apply_hunks(old, hunks) == new
        assert all(h.old == old[h.start : h.end] for h in hunks)
        assert all(a.end <= b.start for a, b in itertools.pairwise(hunks))
        for pos in range(len(old) + 1):
            assert 0 <= map_offset(pos, hunks) <= len(new)


def test_offset_before_and_after_hunks_shifts() -> None:
    old = "a=1\nkeep\nb=2\nend\n"
    new = "a = 1\nkeep\nb = 2\nend\n"
    hunks = line_hunks(old, new)
    assert map_offset(old.index("keep"), hunks) == new.index("keep")
    assert map_offset(old.index("end") + 2, hunks) == new.index("end") + 2
    assert map_offset(len(old), hunks) == len(new)
    assert map_offset(0, hunks) == 0


def test_caret_inside_a_respaced_line_stays_at_its_character() -> None:
    old = "x=foo(a,b)\n"
    new = "x = foo(a, b)\n"
    hunks = line_hunks(old, new)
    caret = old.index("b")
    assert new[map_offset(caret, hunks)] == "b"
    end_of_line = old.index("\n")
    assert map_offset(end_of_line, hunks) == new.index("\n")


def test_caret_on_a_line_below_inserted_lines_stays_on_its_line() -> None:
    old = "import b\nx = 1\n"
    new = "import a\nimport b\nx = 1\n"  # a line inserted at the start
    hunks = line_hunks(old, new)
    assert map_offset(0, hunks) == new.index("import b")
    assert map_offset(old.index("x"), hunks) == new.index("x")


def test_caret_in_a_deleted_line_goes_to_the_next_line() -> None:
    old = "a\nremove me\nc\n"
    new = "a\nc\n"
    hunks = line_hunks(old, new)
    assert map_offset(old.index("move"), hunks) == new.index("c")


def test_caret_in_a_split_line() -> None:
    old = "f(aaaa, bbbb, cccc)\n"
    new = "f(\n    aaaa,\n    bbbb,\n    cccc,\n)\n"
    hunks = line_hunks(old, new)
    for word in ("aaaa", "bbbb", "cccc"):
        assert new[map_offset(old.index(word), hunks)] == word[0]


def test_large_hunk_maps_by_line_and_column() -> None:
    old = "".join(f"line{i}=0\n" for i in range(CHAR_DIFF_LIMIT // 8))
    new = "".join(f"line{i} = 0\n" for i in range(CHAR_DIFF_LIMIT // 8))
    hunks = line_hunks(old, new)
    assert len(hunks) == 1
    third = old.index("line2=")
    mapped = map_offset(third + 3, hunks)  # "line2" column 3
    assert new[mapped - 3 : mapped + 2] == "line2"


def test_map_selections_keeps_direction() -> None:
    hunks = [Hunk(0, 4, "a = 1\n", "a=1\n")]
    assert map_selections([(6, 4)], hunks) == [(8, 6)]


def test_line_breaks() -> None:
    assert detect_eol("a\r\nb\n") == "\r\n"
    assert detect_eol("a\rb") == "\r"
    assert detect_eol("abc") == "\n"
    assert to_lf("a\r\nb\rc\n") == "a\nb\nc\n"
    assert with_eol("a\nb\r\n", "\r\n") == "a\r\nb\r\n"
    assert with_eol("a\r\nb", "\n") == "a\nb"
