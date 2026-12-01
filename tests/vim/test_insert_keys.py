"""The Ctrl keys insert mode gives the plugin: CTRL-R {reg}, CTRL-V, CTRL-O, CTRL-W / U / H,
CTRL-T / D, CTRL-E / Y, CTRL-A."""

from __future__ import annotations

import pytest

from tests.vim.test_engine import FakeBuffer
from tests.vim.test_grammar import keys, type_text
from vim.engine.core import Engine


def run(text: str, typed: str, eng: Engine | None = None) -> tuple[str, Engine]:
    """``{abc}`` in ``typed`` is text the editor types in insert mode."""
    buf = FakeBuffer(text)
    eng = eng or Engine()
    i = 0
    while i < len(typed):
        if typed[i] == "{":
            end = typed.index("}", i)
            type_text(buf, typed[i + 1 : end])
            i = end + 1
            continue
        k = keys(typed[i:])[0]
        eng.feed(k, buf)
        i += len(k)
    return buf.shown(), eng


@pytest.mark.parametrize(
    ("text", "typed", "want"),
    [
        ("|one two", "yiwA{ }<C-r>0", "one two one|"),
        ("|one", 'yiwA<C-r>"', "oneone|"),
        ("|x", "a<C-r><Esc>", "x|"),  # Esc cancels the register, insert mode stays
        ("|x", "a<C-v><Tab>", "x\t|"),
        ("|foo bar", "A<C-w>", "foo |"),
        ("|foo bar  ", "A<C-w>", "foo |"),
        ("|foo.bar", "A<C-w>", "foo.|"),
        ("|  foo bar", "A<C-u>", "  |"),
        ("|  foo", "A<C-u><C-u>", "|"),
        ("|ab", "A<C-h>", "a|"),
        ("|a\nb", "jI<C-w>", "a|b"),  # at a line start: joins with the line above
        ("|x", "A<C-t>", "    x|"),
        ("|        x", "A<C-d>", "    x|"),
        ("|\nabc", "i<C-e><C-e>", "ab|\nabc"),
        ("abc\n|", "A<C-y>", "abc\na|"),
    ],
)
def test_insert_keys(text: str, typed: str, want: str) -> None:
    shown, eng = run(text, typed)
    assert eng.mode == "insert"
    assert shown == want


def test_ctrl_a_types_the_last_insert_again() -> None:
    shown, _ = run("|", "i{hi}<Esc>A<C-a>")
    assert shown == "hihi|"


def test_ctrl_r_waits_for_its_key() -> None:
    _, eng = run("|x", "a<C-r>")
    assert eng.context_mode() == "insert_key" and eng.accepts_text()
    _, eng = run("|x", "a<C-r>a")
    assert eng.context_mode() == "insert"


def test_ctrl_o_runs_one_command_then_inserts_again() -> None:
    shown, eng = run("|one two", "A<C-o>0")
    assert eng.mode == "insert" and shown == "|one two"
    shown, eng = run("|one two", "A<C-o>db")
    assert eng.mode == "insert" and shown == "one| "  # the cursor stays on a character
    shown, eng = run("|a", "A<C-o>:s/a/b/<CR>")
    assert eng.mode == "insert" and shown == "|b"


def test_ctrl_o_keeps_the_cursor() -> None:
    _, eng = run("|abc", "A<C-o>")
    assert eng.mode == "normal" and eng.insert_once


def test_unhandled_keys() -> None:
    buf = FakeBuffer("|x")
    eng = Engine()
    eng.feed("a", buf)
    assert not eng.feed("<C-n>", buf).handled
