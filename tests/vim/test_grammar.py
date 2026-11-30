"""Operators, motions, text objects, registers, visual mode and dot repeat on the engine.
``|`` in a text marks the caret; keys are written like Vim's (``<Esc>``, ``<C-a>``)."""

from __future__ import annotations

import re

import pytest

from tests.vim.test_engine import FakeBuffer
from vim.engine.core import Engine


def keys(s: str) -> list[str]:
    return re.findall(r"<[^>]+>|.", s)


def run(text: str, typed: str, eng: Engine | None = None) -> tuple[str, Engine, FakeBuffer]:
    buf = FakeBuffer(text)
    eng = eng or Engine()
    for k in keys(typed):
        eng.feed(k, buf)
    return buf.shown(), eng, buf


def type_text(buf: FakeBuffer, text: str) -> None:
    """What the editor does with typed text in insert mode."""
    buf.replace(buf.caret_pos, buf.caret_pos, text)
    buf.caret_pos += len(text)


@pytest.mark.parametrize(
    ("text", "typed", "want"),
    [
        # d + motions
        ("|foo bar baz", "dw", "|bar baz"),
        ("|foo bar baz", "d2w", "|baz"),
        ("|foo bar baz", "2dw", "|baz"),
        ("foo |bar\nnext", "dw", "foo| \nnext"),  # dw on the last word: not the line break
        ("|foo bar", "de", "| bar"),
        ("foo ba|r", "db", "foo |r"),
        ("a|bc def", "d$", "|a"),
        ("  ab|c", "d0", "|c"),
        ("  ab|c", "d^", "  |c"),
        ("a\n|b\nc\nd", "dj", "a\n|d"),
        ("a\nb\n|c", "dk", "|a"),
        ("|a\nb\nc", "dG", "|"),
        ("a\nb\n|c", "dgg", "|"),
        ("x |(a (b) c) y", "d%", "x | y"),
        ("|abcabc", "dfc", "|abc"),
        ("|abcabc", "dtc", "|cabc"),
        ("abc|abc", "dFa", "|abc"),
        ("|a b c d", "dfb", "| c d"),
        ("|p1\np1\n\np2", "d}", "|\np2"),
        # c / y / > / < / case
        ("|abc", "yl$p", "abc|a"),
        ("|abc\nxyz", "yyjp", "abc\nxyz\n|abc"),
        ("|a\nb", ">>", "    |a\nb"),
        ("|a\nb", "2>>", "    |a\n    b"),
        ("    |a", "<<", "|a"),
        ("|hello world", "gUiw", "|HELLO world"),
        ("|Hello", "g~~", "|hELLO"),
        ("|HELLO", "guu", "|hello"),
        ("|abc", "g??", "|nop"),
        # text objects
        ("foo b|ar baz", "diw", "foo | baz"),
        ("foo b|ar baz", "daw", "foo |baz"),
        ("f(a, |b)", "di(", "f(|)"),
        ("f(a, |b)", "da(", "|f"),
        ("f(a, |b)", "dib", "f(|)"),
        ('say "he|llo" now', 'di"', 'say "|" now'),
        ('say "he|llo" now', 'da"', "say |now"),
        ("f(a, (b|c), d)", "d2i(", "f(|)"),
        ("p1\n|p1\n\np2", "dip", "|\np2"),
        ("p1\n|p1\n\np2", "dap", "|p2"),
        ("if x {\n    |a\n    b\n}", "di{", "if x {\n|}"),
        # actions
        ("|abc", "rx", "|xbc"),
        ("|abc", "3rx", "xx|x"),
        ("|abc", "~~", "AB|c"),
        ("x |9 y", "<C-a>", "x 1|0 y"),
        ("|x 10 y", "5<C-x>", "x |5 y"),
        ("|a\nb\nc", "3J", "a b| c"),
        ("|foo bar", "D", "|"),
        ("|ab", "Yp", "ab\n|ab"),
        ("|a b", "xp", " |ab"),
    ],
)
def test_commands(text: str, typed: str, want: str) -> None:
    assert run(text, typed)[0] == want


def test_registers_named_append_and_numbered() -> None:
    _shown, eng, _ = run("|one\ntwo\nthree", '"ayyj"Ayyjdd')
    assert eng.registers.get("a").text == "one\ntwo\n"
    assert eng.registers.get("1").text == "three\n"
    assert eng.registers.get("0").text == ""  # a yank into a named register leaves "0
    _, eng, _ = run("|one\ntwo", "yyjdd")
    assert eng.registers.get("0").text == "one\n" and eng.registers.get("1").text == "two\n"
    _, eng, _ = run("|one\ntwo", '"_dd')
    assert eng.registers.get('"').text == ""  # black hole
    _, eng, _ = run("|ab cd", "dwx")
    assert eng.registers.get("-").text == "c"  # small deletes


def test_put_from_named_register() -> None:
    assert run("|one\ntwo", '"ayyj"ap')[0] == "one\ntwo\n|one"


def test_dot_repeats_delete_and_change() -> None:
    assert run("|a b c d", "dw.")[0] == "|c d"
    assert run("|a b c d e", "dw3.")[0] == "|e"
    buf = FakeBuffer("|foo foo foo")
    eng = Engine()
    for k in keys("cw"):
        eng.feed(k, buf)
    type_text(buf, "bar")
    eng.feed("<Esc>", buf)
    for k in keys("w."):
        eng.feed(k, buf)
    assert buf.shown() == "bar ba|r foo"


def test_dot_repeats_an_insert() -> None:
    buf = FakeBuffer("|x")
    eng = Engine()
    eng.feed("A", buf)
    type_text(buf, "!")
    eng.feed("<Esc>", buf)
    eng.feed(".", buf)
    assert buf.shown() == "x!|!"
    assert eng.mode == "normal"


def test_visual_charwise_delete_and_yank() -> None:
    shown, eng, _ = run("|hello world", "vlld")
    assert shown == "|lo world" and eng.mode == "normal"
    shown, eng, _ = run("|hello world", "veyP")
    assert eng.registers.get('"').text == "hello"


def test_visual_line_and_operators() -> None:
    assert run("|a\nb\nc", "Vjd")[0] == "|c"
    assert run("|a\nb\nc", "Vj>")[0] == "    |a\n    b\nc"
    assert run("|ab\ncd", "VjU")[0] == "|AB\nCD"


def test_visual_selection_shown_inclusive() -> None:
    _, eng, buf = run("|hello", "vl")
    assert buf.selection == (0, 2) and eng.mode == "visual"
    _, eng, buf = run("he|llo", "vh")
    assert buf.selection == (3, 1)


def test_visual_text_object_and_change() -> None:
    buf = FakeBuffer("say |hello now")
    eng = Engine()
    for k in keys("viwc"):
        eng.feed(k, buf)
    assert eng.mode == "insert"
    type_text(buf, "bye")
    eng.feed("<Esc>", buf)
    assert buf.shown() == "say by|e now"


def test_visual_escape_and_gv() -> None:
    _, eng, buf = run("|abc", "vl<Esc>")
    assert eng.mode == "normal"
    eng.feed("g", buf)
    eng.feed("v", buf)
    assert eng.mode == "visual" and buf.selection == (0, 2)


def test_visual_replace_and_join() -> None:
    assert run("|abc", "vlrx")[0] == "|xxc"
    assert run("|a\nb\nc", "VjjJ")[0] == "a b| c"


def test_pending_keys_and_escape() -> None:
    _, eng, buf = run("|abc", "2d")
    assert eng.pending == "2d"
    eng.feed("<Esc>", buf)
    assert eng.pending == "" and buf.shown() == "|abc"


def test_scroll_effects() -> None:
    eng = Engine()
    buf = FakeBuffer("|a")
    for k in keys("z"):
        eng.feed(k, buf)
    assert eng.feed("z", buf).scroll == ("center", 0)
    assert eng.feed("<C-d>", buf).scroll == ("half", 1)
    eng.feed("3", buf)
    assert eng.feed("<C-e>", buf).scroll == ("lines", 3)


def test_failed_motion_cancels_the_operator() -> None:
    assert run("|abc", "dfz")[0] == "|abc"


@pytest.mark.parametrize(
    ("text", "typed", "typed_text", "want"),
    [
        ("|foo bar", "cw", "X", "|X bar"),
        ("|foo bar", "cW", "X", "|X bar"),
        ("  |foo\nbar", "cc", "X", "  |X\nbar"),
        ("x = [1, |2]", "ci[", "0", "x = [|0]"),
        ("|abc", "s", "X", "|Xbc"),
        ("a|bc", "C", "X", "a|X"),
        ("|a\nb", "S", "X", "|X\nb"),
    ],
)
def test_changes_then_typing(text: str, typed: str, typed_text: str, want: str) -> None:
    buf = FakeBuffer(text)
    eng = Engine()
    for k in keys(typed):
        eng.feed(k, buf)
    assert eng.mode == "insert"
    type_text(buf, typed_text)
    eng.feed("<Esc>", buf)
    assert buf.shown() == want


def test_semicolon_and_comma_repeat_the_find() -> None:
    assert run("|a,b,c,d", "f,;")[0] == "a,b|,c,d"
    assert run("|a,b,c,d", "f,;;,")[0] == "a,b|,c,d"
    assert run("|a,b,c,d", "t,;")[0] == "a,|b,c,d"
