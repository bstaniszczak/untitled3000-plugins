"""Search (``/ ? n N * #``), the command line and Ex commands on the engine."""

from __future__ import annotations

import pytest

from tests.vim.test_engine import FakeBuffer
from tests.vim.test_grammar import keys, run
from vim.engine import ex
from vim.engine.core import Effects, Engine
from vim.engine.search import PatternError, compile_pattern, replacer, translate


# -- patterns --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("vim", "text", "found"),
    [
        (r"foo\|bar", "xx bar", "bar"),
        (r"\<is\>", "this is", "is"),
        (r"a\{2,3}", "caaaat", "aaa"),
        (r"\v(ab)+", "xababy", "abab"),
        (r"\Va.b", "axb a.b", "a.b"),
        (r"x\zsy", "xy", "y"),
        (r"x\zey", "xy", "x"),
        (r"^\s*def", "  def f", "  def"),
        (r"\d\+", "ab 123 c", "123"),
        (r"(lit)", "a(lit)", "(lit)"),
        (r"\cFOO", "a foo", "foo"),
        (r"a\{-1,}", "aaa", "a"),
    ],
)
def test_patterns(vim: str, text: str, found: str) -> None:
    m = compile_pattern(vim).regex.search(text)
    assert m is not None and m.group() == found


def test_smartcase() -> None:
    assert compile_pattern("foo", ignorecase=True, smartcase=True).regex.search("FOO")
    assert not compile_pattern("Foo", ignorecase=True, smartcase=True).regex.search("FOO")
    assert translate(r"\Sfoo")[1] is None  # \S is no uppercase letter for smartcase


def test_bad_pattern() -> None:
    with pytest.raises(PatternError):
        compile_pattern(r"\%V")


def test_replacement_specials() -> None:
    import re

    rx = compile_pattern(r"\(\w\+\) \(\w\+\)").regex
    assert re.sub(rx, replacer(r"\2 \1", "\n"), "hello world") == "world hello"
    assert re.sub(rx, replacer(r"\u\1 \U\2\E!", "\n"), "hello world") == "Hello WORLD!"
    assert re.sub(rx, replacer(r"[&] \&", "\n"), "hello world") == "[hello world] &"
    assert re.sub(rx, replacer(r"\1\r\2", "\n"), "hello world") == "hello\nworld"


# -- search motions --------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "typed", "want"),
    [
        ("|foo bar foo", "/foo<CR>", "foo bar |foo"),
        ("|foo bar foo", "/foo<CR>n", "|foo bar foo"),  # wraps around
        ("foo bar |foo", "?bar<CR>", "foo |bar foo"),
        ("|a x a x a", "/x<CR>nN", "a |x a x a"),
        ("|word other word", "*", "word other |word"),
        ("word other |word", "#", "|word other word"),
        ("|foo foobar", "*", "|foo foobar"),  # whole word: no other match, wraps to itself
        ("|foo foobar", "g*", "foo |foobar"),
        ("|abc abc abc", "2/abc<CR>", "abc abc |abc"),
        ("|one two three", "d/thr<CR>", "|three"),
        ("|x\ny\nx", "/x<CR>", "x\ny\n|x"),
        (
            "|Foo foo",
            "/foo<CR>",
            "Foo |foo",
        ),  # smartcase: lowercase pattern ignores case… from the cursor
    ],
)
def test_search_motions(text: str, typed: str, want: str) -> None:
    assert run(text, typed)[0] == want


def test_search_not_found_and_messages() -> None:
    buf = FakeBuffer("|abc")
    eng = Engine()
    effs = [eng.feed(k, buf) for k in keys("/zzz<CR>")]
    assert "E486" in (effs[-1].message or "")
    assert buf.shown() == "|abc"
    effs = [eng.feed(k, buf) for k in keys("/c<CR>n")]
    assert effs[-1].message and "BOTTOM" in effs[-1].message


def test_search_input_editing_and_history() -> None:
    buf = FakeBuffer("|ab ac ad")
    eng = Engine()
    for k in keys("/ax<BS>c"):
        eng.feed(k, buf)
    assert eng.search_input() == "/ac"
    assert eng.search_preview(buf) == (3, 5)
    eng.feed("<CR>", buf)
    assert buf.shown() == "ab |ac ad"
    for k in keys("/zz<C-u>a<Up>"):
        eng.feed(k, buf)
    assert eng.search_input() == "/ac"  # the history entry starting with "a"
    eng.feed("<Esc>", buf)
    assert eng.keys == [] and buf.shown() == "ab |ac ad"
    eng.feed("/", buf)
    eng.feed("<BS>", buf)  # backspace over the "/" cancels
    assert eng.keys == []


def test_highlights_after_search_and_noh() -> None:
    buf = FakeBuffer("|a b a")
    eng = Engine()
    effs = [eng.feed(k, buf) for k in keys("/a<CR>")]
    assert effs[-1].highlight == [(0, 1), (4, 5)]
    effs = [eng.feed(k, buf) for k in keys(":noh<CR>")]
    assert effs[-1].highlight == [] and not eng.hl_on


def test_accepts_text() -> None:
    eng = Engine()
    buf = FakeBuffer("|x")
    assert not eng.accepts_text()
    eng.feed("f", buf)
    assert eng.accepts_text()
    eng.feed("<Esc>", buf)
    eng.feed(":", buf)
    assert eng.mode == "cmdline" and eng.accepts_text()


# -- the command line ------------------------------------------------------------------------------
def ex_run(text: str, line: str, eng: Engine | None = None) -> tuple[str, Engine, Effects]:
    buf = FakeBuffer(text)
    eng = eng or Engine()
    effs = [eng.feed(k, buf) for k in [":", *line, "<CR>"]]  # typed character by character
    return buf.shown(), eng, effs[-1]


@pytest.mark.parametrize(
    ("text", "line", "want"),
    [
        ("|foo foo\nfoo", "s/foo/bar/", "|bar foo\nfoo"),
        ("|foo foo\nfoo", "s/foo/bar/g", "|bar bar\nfoo"),
        ("|foo foo\nfoo", "%s/foo/bar/g", "bar bar\n|bar"),
        ("|a1\nb2\nc3", "%s/\\d/<&>/", "a<1>\nb<2>\n|c<3>"),
        ("|a,b", "s/,/\\r/", "a\n|b"),
        ("|x\nx\nx", "2,3s/x/y/", "x\ny\n|y"),
        ("|key = value", "s/\\(\\w\\+\\) = \\(\\w\\+\\)/\\2 = \\1/", "|value = key"),
        ("|a\nb\nc\nd", "2,3d", "a\n|d"),
        ("|a\nb\nc", "$d", "a\n|b"),
        ("|a\nb\nc", "2", "a\n|b\nc"),
        ("|a\nb\nc", "$", "a\nb\n|c"),
        ("|c\na\nb", "sort", "|a\nb\nc"),
        ("|10\n9\n100", "sort n", "|9\n10\n100"),
        ("|b\na\nb", "sort u", "|a\nb"),
        ("|b\na", "sort!", "|b\na"),
        ("|a\nb\nc", "1m$", "b\nc\n|a"),
        ("|a\nb\nc", "3m0", "|c\na\nb"),
        ("|a\nb", "1t$", "a\nb\n|a"),
        ("|a\nb", "%>", "    |a\n    b"),
        ("|a\nb\nc", "1,2j", "a| b\nc"),
        ("|a\nkeep\nb\nkeep", "g/keep/d", "a\n|b"),
        ("|a\nkeep\nb\nkeep", "v/keep/d", "|keep\nkeep"),
        ("|x1\nx2", "g/x/s/x/y/", "|y1\ny2"),
        ("|a\nb\nc", "g/^/m0", "|c\nb\na"),
        ("|a\nb", "%norm A;", "a;\nb|;"),
        ("|a\nb\nc", "2;+1d", "|a"),
        ("|x\nfind\ny", "/find/d", "x\n|y"),
        ("|hello", "center 11", "   |hello"),
    ],
)
def test_ex_commands(text: str, line: str, want: str) -> None:
    assert ex_run(text, line)[0] == want


def test_ex_visual_range() -> None:
    buf = FakeBuffer("|a\nb\nc")
    eng = Engine()
    for k in keys("Vj:"):
        eng.feed(k, buf)
    assert eng.cmdline == "'<,'>"
    for k in keys("s/$/!/<CR>"):
        eng.feed(k, buf)
    assert buf.shown() == "a!\n|b!\nc"


def test_ex_editor_commands_and_files() -> None:
    _, _, eff = ex_run("|x", "w")
    assert eff.commands == ["file.save"]
    _, _, eff = ex_run("|x", "wq")
    assert eff.commands == ["file.save", "file.close"]
    _, _, eff = ex_run("|x", "qa")
    assert eff.commands == ["file.close_all"]
    _, _, eff = ex_run("|x", "e src/main.py")
    assert eff.open_path == "src/main.py"
    _, _, eff = ex_run("|x", "lsp.rename")
    assert eff.commands == ["lsp.rename"]
    _, _, eff = ex_run("|x", "b 3")
    assert eff.commands == ["view.select_tab:2"]


def test_ex_errors_and_registers() -> None:
    _, _, eff = ex_run("|x", "frobnicate")
    assert "E492" in (eff.message or "")
    _, _, eff = ex_run("|x", "s/zzz/y/")
    assert "E486" in (eff.message or "")
    _, eng, eff = ex_run("|one\ntwo", "d a")
    assert eng.registers.get("a").text == "one\n"
    _, _, eff = ex_run("|x", "reg", eng)
    assert eff.show_text is not None and '"a' in eff.show_text[1]


def test_ex_set_options() -> None:
    _, eng, eff = ex_run("|x", "set noic")
    assert eng.options["ignorecase"] is False
    _, eng, eff = ex_run("|x", "set ic?", eng)
    assert "ignorecase" in (eff.message or "")
    _, _, eff = ex_run("|x", "set bogus")
    assert "E518" in (eff.message or "")


def test_cmdline_editing_history_and_completion() -> None:
    buf = FakeBuffer("|a\nb")
    eng = Engine()
    for k in keys(":2<CR>"):
        eng.feed(k, buf)
    for k in keys(":xyz<C-u>no"):
        eng.feed(k, buf)
    assert eng.cmdline == "no"
    eng.feed("<Tab>", buf)
    assert eng.cmdline in ("normal", "nohlsearch")
    for k in keys("<C-u><Up>"):
        eng.feed(k, buf)
    assert eng.cmdline == "2"
    eng.feed("<Esc>", buf)
    assert eng.mode == "normal"
    eng.feed(":", buf)
    eng.feed("<BS>", buf)  # backspace on an empty line leaves
    assert eng.mode == "normal"


def test_repeat_substitute_with_ampersand() -> None:
    buf = FakeBuffer("|a a\na a")
    eng = Engine()
    for k in keys(":s/a/b/<CR>j&"):
        eng.feed(k, buf)
    assert buf.content == "b a\nb a"


def test_complete_names() -> None:
    assert "substitute" in ex.complete("su")
    assert ex.resolve_name("noh") == "nohlsearch"
    assert ex.resolve_name("n") is None  # too short for normal / nohlsearch


def test_registers_and_search_are_shared_between_buffers() -> None:
    from vim.engine.core import Shared

    shared = Shared()
    one, two = Engine(shared=shared), Engine(shared=shared)
    b1, b2 = FakeBuffer("|alpha"), FakeBuffer("|x alpha")
    for k in keys("yiw"):
        one.feed(k, b1)
    for k in keys("$p"):
        two.feed(k, b2)
    assert b2.content == "x alphaalpha"
    for k in keys("/ph<CR>"):
        one.feed(k, b1)
    two.feed("0", b2)
    two.feed("n", b2)
    assert b2.caret_pos == 4  # "ph" in the other buffer
