"""Visual block, replace mode, gq / gw and macros that stop at a failure."""

from __future__ import annotations

import pytest

from tests.vim.test_engine import FakeBuffer
from tests.vim.test_grammar import keys, run, type_text
from vim.engine.core import Effects, Engine, format_lines


def feed(eng: Engine, buf: FakeBuffer, typed: str) -> Effects:
    eff = Effects()
    for k in keys(typed):
        eff = eng.feed(k, buf)
    return eff


def type_over(buf: FakeBuffer, text: str) -> None:
    """What the editor's overtype does with typed text (replace mode)."""
    for ch in text:
        at = buf.caret_pos
        line = buf.line_of(at)
        end = buf.line_start(line) + len(buf.line(line))
        buf.replace(at, at + 1 if at < end else at, ch)
        buf.caret_pos = at + 1


# -- visual block -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "typed", "want"),
    [
        ("|abcd\nefgh\nijkl", "<C-v>jld", "|cd\ngh\nijkl"),
        ("a|bcd\ne\nijkl", "<C-v>jjld", "a|d\ne\nil"),  # a short line: nothing to delete
        ("|abcd\nefgh", "l<C-v>j$d", "|a\ne"),  # $: to every line's end
        ("|abcd\nefgh", "<C-v>jlrx", "|xxcd\nxxgh"),
        ("|abcd\nefgh", "<C-v>jlU", "|ABcd\nEFgh"),
        ("|ab\ncd", "<C-v>j>", "    |ab\n    cd"),
        ("|abcd\nefgh", "<C-v>jlD", "|\n"),  # D: to the end of every line
        ("|abcd\nefgh\nijkl", "l<C-v>jjlO", "|abcd\nefgh\nijkl"),  # O then Esc below
    ],
)
def test_block_operators(text: str, typed: str, want: str) -> None:
    if typed.endswith("O"):
        _, eng, _ = run(text, typed)
        assert eng.mode == "visual_block" and eng.vanchor == (0, 2) and eng.vcursor == (2, 1)
        return
    assert run(text, typed)[0] == want


def test_block_selection_is_one_range_per_line() -> None:
    _, eng, buf = run("|abcd\nef\nijkl", "l<C-v>jjl")
    assert eng.mode == "visual_block"
    assert buf.selections == [(1, 3), (6, 7), (9, 11)]


def test_block_yank_and_put() -> None:
    _, eng, buf = run("|ab12\ncd34\nef", "ll<C-v>jly")
    reg = eng.registers.get('"')
    assert reg.block and reg.text == "12\n34"
    feed(eng, buf, "jjp")
    assert buf.content == "ab12\ncd34\nef12\n  34"


@pytest.mark.parametrize(
    ("text", "keys_", "typed", "want"),
    [
        ("|ab\ncd\nef", "<C-v>jjI", "# ", "# ab\n# cd\n# ef"),
        ("|abc\nd\nefg", "l<C-v>jjI", "-", "a-bc\nd\ne-fg"),  # I skips a short line
        ("|ab\ncd", "<C-v>jA", "|", "a|b\nc|d"),
        ("|abc\nd", "ll<C-v>jA", "!", "abc!\nd  !"),  # A pads a short line
        ("|ab\ncdef", "<C-v>j$A", ";", "ab;\ncdef;"),  # $A: every line's end
        ("|abcd\nefgh", "l<C-v>jlc", "XY", "aXYd\neXYh"),
    ],
)
def test_block_insert_repeats_on_every_line(text: str, keys_: str, typed: str, want: str) -> None:
    buf = FakeBuffer(text)
    eng = Engine()
    feed(eng, buf, keys_)
    assert eng.mode == "insert"
    type_text(buf, typed)
    feed(eng, buf, "<Esc>")
    assert buf.content == want


def test_switching_between_visual_modes() -> None:
    _, eng, _ = run("|abc\ndef", "vj<C-v>")
    assert eng.mode == "visual_block"
    _, eng, _ = run("|abc\ndef", "<C-v>jV")
    assert eng.mode == "visual_line"
    _, eng, _ = run("|abc\ndef", "<C-v><C-v>")
    assert eng.mode == "normal"


# -- visual I / A (characterwise, linewise) ---------------------------------------------------
def test_visual_I_and_A() -> None:
    buf = FakeBuffer("a |bc d")
    eng = Engine()
    feed(eng, buf, "veA")
    type_text(buf, "!")
    feed(eng, buf, "<Esc>")
    assert buf.content == "a bc! d"
    feed(eng, buf, "VI")
    type_text(buf, ">")
    feed(eng, buf, "<Esc>")
    assert buf.content == ">a bc! d"


# -- replace mode -----------------------------------------------------------------------------
def test_replace_mode_and_dot() -> None:
    buf = FakeBuffer("|abcdef\nabcdef")
    eng = Engine()
    eff = feed(eng, buf, "R")
    assert eff.mode == "insert" and eng.replace_mode
    type_over(buf, "XY")
    feed(eng, buf, "<Esc>")
    assert buf.content == "XYcdef\nabcdef"
    assert not eng.replace_mode
    feed(eng, buf, "j0.")
    assert buf.content == "XYcdef\nXYcdef"


def test_replace_past_the_line_end_and_macro() -> None:
    buf = FakeBuffer("|ab\nab")
    eng = Engine()
    feed(eng, buf, "qqR")
    type_over(buf, "xyz")
    feed(eng, buf, "<Esc>j0q")
    assert buf.content == "xyz\nab"
    feed(eng, buf, "@q")
    assert buf.content == "xyz\nxyz"


# -- gq / gw ----------------------------------------------------------------------------------
def test_format_lines() -> None:
    assert format_lines(["aaa bbb ccc ddd"], 8) == ["aaa bbb", "ccc ddd"]
    assert format_lines(["  # one two", "  # three four"], 12) == [
        "  # one two",
        "  # three",
        "  # four",
    ]
    assert format_lines(["a b", "", "c", "d"], 10) == ["a b", "", "c d"]
    assert format_lines(["// x", "// y"], 40) == ["// x y"]


def test_gq_gw_and_textwidth() -> None:
    buf = FakeBuffer("|one two three four five\nsix")
    eng = Engine()
    for k in [":", *"set tw=10", "<CR>"]:
        eng.feed(k, buf)
    assert eng.options["textwidth"] == 10
    feed(eng, buf, "gqip")
    assert buf.content == "one two\nthree four\nfive six"
    assert buf.shown().startswith("one two\nthree four\n|five")  # gq: on the last line
    buf2 = FakeBuffer("aa bb |cc")
    feed(eng, buf2, "gww")
    assert buf2.content == "aa bb cc"
    eff = [eng.feed(k, buf) for k in [":", *"set tw?", "<CR>"]][-1]
    assert "textwidth=10" in (eff.message or "")


def test_gqq_keeps_the_cursor_line_with_gw() -> None:
    buf = FakeBuffer("x\n|alpha beta gamma\ny")
    eng = Engine()
    eng.options["textwidth"] = 11
    feed(eng, buf, "gww")
    assert buf.content == "x\nalpha beta\ngamma\ny"
    assert eng.pos(buf, buf.caret_pos) == (1, 0)


# -- macros stop at a failure -----------------------------------------------------------------
def test_macro_stops_at_a_failing_motion() -> None:
    buf = FakeBuffer("|a1\na2\na3")
    eng = Engine()
    feed(eng, buf, "qqxjq")  # x, then down
    feed(eng, buf, "10@q")  # stops when j fails on the last line
    assert buf.content == "1\n2\n3"


def test_recursive_macro_until_failure() -> None:
    buf = FakeBuffer("|x;\nx;\nx;\nend")
    eng = Engine()
    feed(eng, buf, "qa/x;<CR>xq")
    assert buf.content == "x;\n;\nx;\nend"
    eng.registers.regs["a"].text = "/x;<CR>x@a"  # recursive: until the search fails
    eng.options["wrapscan"] = False
    feed(eng, buf, "gg@a")
    assert buf.content == "x;\n;\n;\nend"  # the search starts after the cursor, as in Vim
