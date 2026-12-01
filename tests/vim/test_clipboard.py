"""The clipboard registers ``"+`` / ``"*`` and the ``'clipboard'`` option (unnamed,
unnamedplus) on the engine, with a fake system clipboard."""

from __future__ import annotations

import pytest

from tests.vim.test_grammar import run
from vim.engine.core import Engine, Register


class FakeClipboard:
    def __init__(self, text: str | None = None) -> None:
        self.text = text
        self.busy = False

    def get_text(self) -> str | None:
        if self.busy:
            raise OSError("busy")
        return self.text

    def set_text(self, text: str) -> None:
        if self.busy:
            raise OSError("busy")
        self.text = text


def engine(clip: FakeClipboard | None = None, unnamed: str = "") -> Engine:
    eng = Engine()
    eng.registers.clipboard = clip
    eng.registers.unnamed = unnamed
    return eng


@pytest.mark.parametrize("reg", ["+", "*"])
def test_yank_and_put_through_the_clipboard(reg: str) -> None:
    clip = FakeClipboard()
    shown, _, _ = run("|one two", f'"{reg}yiww"{reg}P', engine(clip))
    assert clip.text == "one"
    assert shown == "one on|etwo"


def test_linewise_yank_keeps_its_line_break_and_comes_back_linewise() -> None:
    clip = FakeClipboard()
    shown, _, _ = run("|a\nb", '"+yyj"+p', engine(clip))
    assert clip.text == "a\n"
    assert shown == "a\nb\n|a"


def test_block_comes_back_as_a_block_while_the_clipboard_is_unchanged() -> None:
    clip = FakeClipboard()
    eng = engine(clip)
    run("|ab\ncd", '<C-v>j"+y', eng)
    assert clip.text == "a\nc"
    assert eng.registers.get("+").block


def test_text_from_another_program() -> None:
    clip = FakeClipboard("pasted")
    shown, _, _ = run("|x", '"+p', engine(clip))
    assert shown == "xpaste|d"
    clip.text = "line\n"  # ends with a line break: linewise, as in Vim
    shown, _, _ = run("|x\ny", '"+p', engine(clip))
    assert shown == "x\n|line\ny"


def test_unnamedplus_sends_yanks_and_deletes_and_puts_the_clipboard() -> None:
    clip = FakeClipboard()
    eng = engine(clip, "unnamedplus")
    run("|one two", "yiw", eng)
    assert clip.text == "one"
    assert eng.registers.regs["0"].text == "one"  # the numbered registers still work
    run("|one two", "dw", eng)
    assert clip.text == "one "
    clip.text = "X"
    shown, _, _ = run("|ab", "p", eng)
    assert shown == "a|Xb"


def test_a_named_register_leaves_the_clipboard_alone() -> None:
    clip = FakeClipboard("keep")
    run("|one", '"ayiw', engine(clip, "unnamed"))
    assert clip.text == "keep"


def test_without_the_option_the_clipboard_is_only_used_when_named() -> None:
    clip = FakeClipboard("keep")
    shown, _, _ = run("|one", "yiwP", engine(clip))
    assert clip.text == "keep" and shown == "on|eone"


def test_a_busy_clipboard_falls_back_to_the_register() -> None:
    clip = FakeClipboard()
    clip.busy = True
    shown, eng, _ = run("|one", '"+yiw"+P', engine(clip))
    assert shown == "on|eone"
    assert eng.registers.regs["+"] == Register("one")


def test_no_clipboard_keeps_plus_as_a_plain_register() -> None:
    shown, _, _ = run("|one", '"+yiw"+P', engine(None))
    assert shown == "on|eone"


@pytest.mark.parametrize(
    ("typed", "value"),
    [
        (":set clipboard=unnamedplus<CR>", "unnamedplus"),
        (":set cb=unnamed<CR>", "unnamed"),
        (":set cb=unnamed<CR>:set cb+=unnamedplus<CR>", "unnamed,unnamedplus"),
        (":set cb=unnamed,unnamedplus<CR>:set cb-=unnamed<CR>", "unnamedplus"),
        (":set cb=unnamed<CR>:set cb&<CR>", ""),
        (":set cb=<CR>", ""),
    ],
)
def test_set_clipboard(typed: str, value: str) -> None:
    _, eng, _ = run("|x", typed, engine(FakeClipboard()))
    assert eng.registers.unnamed == value


def test_set_clipboard_errors_and_query() -> None:
    _, eng, _ = run("|x", ":set cb=autoselect<CR>", engine(FakeClipboard()))
    assert eng.registers.unnamed == ""
    _, eng, _ = run("|x", ":set cb=unnamed<CR>", engine(None))
    assert eng.registers.unnamed == ""
    from tests.vim.test_block_replace_format import feed
    from tests.vim.test_engine import FakeBuffer

    eng = engine(FakeClipboard(), "unnamedplus")
    eff = feed(eng, FakeBuffer("|x"), ":set cb?<CR>")
    assert eff.message is not None and "clipboard=unnamedplus" in eff.message


def test_registers_lists_the_clipboard() -> None:
    from tests.vim.test_block_replace_format import feed
    from tests.vim.test_engine import FakeBuffer

    eff = feed(engine(FakeClipboard("from outside")), FakeBuffer("|x"), ":reg<CR>")
    assert eff.show_text is not None and '"+   from outside' in eff.show_text[1]
