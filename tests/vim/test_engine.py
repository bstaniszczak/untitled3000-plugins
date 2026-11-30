"""The engine on an in-memory buffer. ``|`` in a text marks the caret."""

from __future__ import annotations

import pytest

from vim.engine.core import Engine
from vim.engine.keys import translate


class FakeBuffer:
    def __init__(self, text: str, eol: str = "\n") -> None:
        self.caret_pos = text.index("|")
        self.content = text.replace("|", "", 1).replace("\n", eol)
        if eol != "\n":  # the caret offset grows by the extra characters before it
            self.caret_pos += text[: text.index("|")].count("\n") * (len(eol) - 1)
        self._eol = eol
        self.selection: tuple[int, int] | None = None

    def _lines(self) -> list[str]:
        return self.content.split(self._eol)

    def line_count(self) -> int:
        return len(self._lines())

    def line(self, n: int) -> str:
        return self._lines()[n]

    def line_start(self, n: int) -> int:
        return sum(len(s) + len(self._eol) for s in self._lines()[:n])

    def line_of(self, pos: int) -> int:
        return self.content[:pos].count(self._eol)

    def length(self) -> int:
        return len(self.content)

    def eol(self) -> str:
        return self._eol

    def text(self) -> str:
        return self.content

    def text_range(self, a: int, b: int) -> str:
        return self.content[a:b]

    def set_selection(self, anchor: int, caret: int) -> None:
        self.selection = (anchor, caret)
        self.caret_pos = caret

    def set_selections(self, ranges: list[tuple[int, int]]) -> None:
        self.selections = list(ranges)

    def visible(self) -> tuple[int, int] | None:
        return None

    def caret(self) -> int:
        return self.caret_pos

    def set_caret(self, pos: int) -> None:
        self.caret_pos = pos

    def replace(self, a: int, b: int, text: str) -> None:
        self.content = self.content[:a] + text + self.content[b:]

    def shown(self) -> str:
        t = self.content[: self.caret_pos] + "|" + self.content[self.caret_pos :]
        return t.replace(self._eol, "\n")


def run(text: str, keys: list[str], eng: Engine | None = None) -> tuple[str, Engine]:
    buf = FakeBuffer(text)
    eng = eng or Engine()
    for k in keys:
        eng.feed(k, buf)
    return buf.shown(), eng


@pytest.mark.parametrize(
    ("text", "keys", "want"),
    [
        ("|abc\ndef", ["l", "l", "l", "l"], "ab|c\ndef"),  # stops on the last char
        ("ab|c\ndef", ["h"], "a|bc\ndef"),
        ("|abc\ndef", ["j"], "abc\n|def"),
        ("abcde|f\nxy\nabcdefgh", ["j", "j"], "abcdef\nxy\nabcde|fgh"),  # curswant kept
        ("|a\nb\nc\nd", ["3", "j"], "a\nb\nc\n|d"),
        ("  ab|c", ["0"], "|  abc"),
        ("  ab|c", ["^"], "  |abc"),
        ("|abc", ["$"], "ab|c"),
        ("|a\nlong line\nb", ["$", "j"], "a\nlong lin|e\nb"),  # $ sticks to the end
        ("x\ny\n  |z", ["g", "g"], "|x\ny\n  z"),
        ("|x\ny\n  z", ["G"], "x\ny\n  |z"),
        ("|x\ny\nz", ["2", "G"], "x\n|y\nz"),
        ("|foo bar.baz", ["w"], "foo |bar.baz"),
        ("|foo bar.baz", ["w", "w"], "foo bar|.baz"),
        ("|foo bar.baz", ["3", "w"], "foo bar.|baz"),
        ("|foo\n\nbar", ["w"], "foo\n|\nbar"),  # empty line is a word
        ("foo bar.ba|z", ["b"], "foo bar.|baz"),
        ("foo |bar", ["b"], "|foo bar"),
        ("|foo bar", ["e"], "fo|o bar"),
        ("fo|o bar", ["e"], "foo ba|r"),
    ],
)
def test_motions(text: str, keys: list[str], want: str) -> None:
    assert run(text, keys)[0] == want


@pytest.mark.parametrize(
    ("text", "keys", "want"),
    [
        ("a|bc", ["x"], "a|c"),
        ("ab|c", ["x"], "a|b"),  # caret back on the new last char
        ("|abcd", ["2", "x"], "|cd"),
        ("ab|c", ["X"], "a|c"),
        ("a|bcd", ["D"], "|a"),
        ("a\n|b\nc", ["d", "d"], "a\n|c"),
        ("a\nb\n|c", ["d", "d"], "a\n|b"),  # last line takes the break before it
        ("|a\nb\nc", ["2", "d", "d"], "|c"),
        ("|only", ["d", "d"], "|"),
        ("|a\n  b", ["J"], "a| b"),
        ("|a\nb", ["d", "d", "p"], "b\n|a"),
        ("|a\nb", ["d", "d", "P"], "|a\nb"),
        ("|ab", ["x", "p"], "b|a"),
    ],
)
def test_edits(text: str, keys: list[str], want: str) -> None:
    assert run(text, keys)[0] == want


def test_crlf_dd() -> None:
    buf = FakeBuffer("a\n|b\nc", eol="\r\n")
    eng = Engine()
    eng.feed("d", buf)
    eng.feed("d", buf)
    assert buf.content == "a\r\nc"


@pytest.mark.parametrize(
    ("text", "keys", "want"),
    [
        ("a|bc", ["i"], "a|bc"),
        ("a|bc", ["a"], "ab|c"),
        ("  a|bc", ["I"], "  |abc"),
        ("a|bc", ["A"], "abc|"),
        ("  a|bc\nx", ["o"], "  abc\n  |\nx"),
        ("x\n  a|bc", ["O"], "x\n  |\n  abc"),
    ],
)
def test_enter_insert(text: str, keys: list[str], want: str) -> None:
    shown, eng = run(text, keys)
    assert shown == want
    assert eng.mode == "insert"


def test_escape_leaves_insert_one_left() -> None:
    buf = FakeBuffer("ab|c")
    eng = Engine()
    eng.feed("a", buf)
    assert eng.mode == "insert"
    eff = eng.feed("<Esc>", buf)
    assert eff.mode == "normal" and eng.mode == "normal"
    assert buf.shown() == "ab|c"


def test_insert_mode_leaves_other_keys_to_the_editor() -> None:
    eng = Engine()
    buf = FakeBuffer("|x")
    eng.feed("i", buf)
    assert not eng.feed("j", buf).handled


def test_undo_redo_run_editor_commands() -> None:
    buf = FakeBuffer("|x")
    eng = Engine()
    assert eng.feed("u", buf).commands == ["editor.undo"]
    eng.feed("2", buf)
    assert eng.feed("<C-r>", buf).commands == ["editor.redo", "editor.redo"]


def test_unknown_key_reports() -> None:
    eff = Engine().feed("Q", FakeBuffer("|x"))
    assert not eff.handled and eff.message


@pytest.mark.parametrize(
    ("key", "mac", "want"),
    [
        ("j", False, "j"),
        ("shift+a", False, "A"),
        ("shift+4", False, "$"),
        ("shift+$", False, "$"),
        ("shift+;", False, ":"),
        ("shift++", False, "+"),
        ("shift+=", False, "+"),
        ("escape", False, "<Esc>"),
        ("ctrl+[", False, "<Esc>"),
        ("ctrl+r", False, "<C-r>"),
        ("super+r", True, "<C-r>"),
        ("ctrl+r", True, None),  # Command+R on macOS is not Vim's
        ("space", False, " "),
        ("enter", False, "<CR>"),
        ("shift+tab", False, "<S-Tab>"),
        ("alt+x", False, None),
        ("f5", False, None),
    ],
)
def test_translate(key: str, mac: bool, want: str | None) -> None:
    assert translate(key, mac=mac) == want
