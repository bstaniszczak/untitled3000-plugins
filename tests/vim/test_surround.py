"""surround.vim (ys / yss / cs / ds / visual S), commentary.vim (gc) and the tag text objects
(it / at) on the engine."""

from __future__ import annotations

import re

import pytest

from tests.vim.test_engine import FakeBuffer
from vim.engine.core import Engine


def run(text: str, typed: str, eng: Engine | None = None) -> tuple[str, Engine, FakeBuffer]:
    """Like test_grammar.run, but ``<`` is a key of its own (a tag is typed key by key);
    only ``<Esc>`` / ``<CR>`` are key names."""
    buf = FakeBuffer(text)
    eng = eng or Engine()
    for k in re.findall(r"<Esc>|<CR>|.", typed):
        eng.feed(k, buf)
    return buf.shown(), eng, buf


@pytest.mark.parametrize(
    ("text", "typed", "want"),
    [
        # ys{motion}{target}
        ("|hello world", "ysiw)", "|(hello) world"),
        ("|hello world", "ysiw(", "|( hello ) world"),
        ("|hello world", 'ysiw"', '|"hello" world'),
        ("|hello world", "ysw]", "|[hello] world"),  # the blank after the word stays out
        ("|hello world", "ys2w}", "|{hello world}"),
        ("he|llo world", "ysiwb", "|(hello) world"),
        ("|hello world", "ysiw<em>", "|<em>hello</em> world"),
        ("|hello world", 'ysiwt<a href="x">', '|<a href="x">hello</a> world'),
        ("|a b c", "ystc*", "|*a b* c"),  # the blank before c stays out
        # yss: the line's text, without its indentation
        ("  |foo bar  ", "yss)", "  |(foo bar)  "),
        # a linewise motion: the pair on lines of its own
        ("|a\nb", "ysj{", "|{\na\nb\n}"),
        ("  |a\n  b", "ysj}", "  |{\n  a\n  b\n  }"),
        # ds
        ("(|hello)", "ds)", "|hello"),
        ("( |hello )", "ds(", "|hello"),
        ("( |hello )", "ds)", "| hello "),
        ('say "|hi" now', 'ds"', "say |hi now"),
        ("x[a|b]y", "dsr", "x|aby"),
        ("<p>|text</p>", "dst", "|text"),
        ("<div><b>|x</b></div>", "dst", "<div>|x</div>"),
        # cs
        ('"|hello"', "cs\"'", "|'hello'"),
        ("(|hello)", "cs)]", "|[hello]"),
        ("(|hello)", "cs)[", "|[ hello ]"),
        ("<p>|text</p>", "cst<div>", "|<div>text</div>"),
        ("'|x'", "cs'<b>", "|<b>x</b>"),
        # nothing to change: the text stays
        ("|hello", "ds)", "|hello"),
        ("|hello", "cs)]", "|hello"),
    ],
)
def test_surround(text: str, typed: str, want: str) -> None:
    assert run(text, typed)[0] == want


def test_visual_S() -> None:
    assert run("|one two", "veS)")[0] == "|(one) two"
    assert run("|one two", "veS<i>")[0] == "|<i>one</i> two"
    assert run("|a\nb", "VjS}")[0] == "|{\na\nb\n}"


def test_dot_repeats_surround() -> None:
    assert run("|one two", "ysiw)W.")[0] == "(one) |(two)"
    assert run('"|a" "b"', 'ds"w.')[0] == "a |b"


def test_escape_cancels() -> None:
    shown, eng, _ = run("|hello", "ysiw<Esc>")
    assert shown == "|hello" and eng.mode == "normal" and not eng.keys


def test_cs_replaces_both_sides() -> None:
    _, _, buf = run("(|x)", "cs)]")
    assert buf.content == "[x]"


@pytest.mark.parametrize(
    ("text", "typed", "want"),
    [
        ("<a>x<b>|y</b>z</a>", "dit", "<a>x<b>|</b>z</a>"),
        ("<a>x<b>|y</b>z</a>", "d2it", "<a>|</a>"),
        ("<a>x<b>|y</b>z</a>", "dat", "<a>x|z</a>"),
        ("<p class='c'>|hi</p>", "cito<Esc>", "<p class='c'>|o</p>"),
        ("<br/><p>|a</p>", "dit", "<br/><p>|</p>"),
        ("|no tags", "dit", "|no tags"),
    ],
)
def test_tag_objects(text: str, typed: str, want: str) -> None:
    shown, eng, buf = run(text, typed.replace("o<Esc>", ""))
    if typed.endswith("o<Esc>"):
        from tests.vim.test_grammar import type_text

        type_text(buf, "o")
        eng.feed("<Esc>", buf)
        shown = buf.shown()
    assert shown == want


@pytest.mark.parametrize(
    ("text", "typed", "token", "want"),
    [
        ("|a\nb\nc", "gcj", "#", "|# a\n# b\nc"),
        ("|a\nb", "gcc", "#", "|# a\nb"),
        ("|# a\n# b", "gcj", "#", "|a\nb"),
        ("|#a", "gcc", "#", "|a"),  # without the blank after the token too
        ("  |a\n    b", "gcj", "//", "  |// a\n  //   b"),  # at the common indentation
        ("|a\n\nb", "gcG", "#", "|# a\n\n# b"),  # blank lines stay
        ("|# a\nb", "gcj", "#", "|# # a\n# b"),  # not all comments: comment them all
        ("|a", "gcc", ("<!--", "-->"), "|<!-- a -->"),
        ("|<!-- a -->", "gcc", ("<!--", "-->"), "|a"),
        ("|a\nb", "Vjgc", "--", "|-- a\n-- b"),
        ("|a\nb\nc", "gcip", "#", "|# a\n# b\n# c"),
    ],
)
def test_commentary(text: str, typed: str, token: str | tuple[str, str], want: str) -> None:
    eng = Engine()
    eng.comment = token
    assert run(text, typed, eng)[0] == want


def test_gc_without_a_token() -> None:
    from tests.vim.test_block_replace_format import feed

    eng = Engine()
    eng.comment = None
    buf = FakeBuffer("|a")
    eff = feed(eng, buf, "gcc")
    assert buf.content == "a" and eff.message and "no comment token" in eff.message
