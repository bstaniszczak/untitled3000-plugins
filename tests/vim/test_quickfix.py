""":make / :grep and the quickfix list (``vim/engine/quickfix.py``): reading the output, and
walking it with :cnext … (the glue runs the command; a fake result comes back here)."""

from __future__ import annotations

import os

import pytest

from tests.vim.test_block_replace_format import feed
from tests.vim.test_engine import FakeBuffer
from vim.engine import quickfix
from vim.engine.core import Effects, Engine
from vim.engine.ex import Shell

BASE = os.path.abspath("proj")


@pytest.mark.parametrize(
    ("line", "want"),
    [
        ("src/a.c:12:5: error: oops", ("src/a.c", 12, 5, "error: oops", "error")),
        ("src/a.c:3:1: warning: unused x", ("src/a.c", 3, 1, "warning: unused x", "warning")),
        ("a.py:7:80: E501 line too long", ("a.py", 7, 80, "E501 line too long", "error")),
        ("b.txt:4:hello there", ("b.txt", 4, 0, "hello there", "error")),
        ("lib.cs(10,4): error CS1002: x", ("lib.cs", 10, 4, "error CS1002: x", "error")),
        ('  File "t.py", line 9, in main', ("t.py", 9, 0, "Traceback: in main", "error")),
        ("x.c:2:1: note: declared here", ("x.c", 2, 1, "note: declared here", "info")),
    ],
)
def test_formats(line: str, want: tuple[str, int, int, str, str]) -> None:
    (e,) = quickfix.parse(line, BASE)
    path = os.path.normpath(os.path.join(BASE, want[0]))
    assert (e.path, e.line, e.col, e.text, e.kind) == (path, *want[1:])


def test_noise_is_skipped_and_absolute_paths_stay() -> None:
    absolute = os.path.abspath("/abs/f.c")  # D:\\abs\\f.c on Windows
    out = f"make: *** [all] Error 1\ngcc -o a a.c\n\n{absolute}:1:2: error: x\nhttps://x.y:80: no\n"
    entries = quickfix.parse(out, BASE)
    assert [(e.path, e.line) for e in entries] == [(absolute, 1)]


def test_windows_drive_letters() -> None:
    (e,) = quickfix.parse(r"C:\src\a.c:3:4: error: x", None)
    assert (e.path, e.line, e.col) == (r"C:\src\a.c", 3, 4)


def test_grep_entries_are_info() -> None:
    entries = quickfix.parse("a.py:3:5:def foo():\nb.py:9:1:foo()\n", BASE, grep=True)
    assert [e.kind for e in entries] == ["info", "info"]
    assert entries[0].text == "def foo():"


def test_command() -> None:
    assert quickfix.command("make", "test") == "make test"
    assert quickfix.command("make", "") == "make"
    assert quickfix.command("rg --vimgrep $* src", "foo") == "rg --vimgrep foo src"


def run_make(eng: Engine, buf: FakeBuffer, typed: str, output: str, status: int = 1) -> Effects:
    eff = feed(eng, buf, typed)
    assert eff.shell is not None
    req = Shell(**{**eff.shell.__dict__, "cwd": BASE})
    return eng.finish_shell(buf, req, status, output)


OUT = "a.c:1:2: error: one\na.c:5:1: warning: two\nb.c:3:4: error: three\n"


def test_make_fills_the_list_and_goes_to_the_first() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    eff = feed(eng, buf, ":make all<CR>")
    assert eff.shell is not None and eff.shell.kind == "make" and eff.shell.command == "make all"
    eff = run_make(eng, buf, ":make<CR>", OUT)
    assert eff.quickfix and eff.goto == (os.path.join(BASE, "a.c"), 0, 1)
    assert eff.message == "(1 of 3): error: one"


def test_make_bang_does_not_jump_and_no_errors() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    eff = run_make(eng, buf, ":make!<CR>", OUT)
    assert eff.goto is None and eff.message and "3 entries" in eff.message
    eff = run_make(eng, buf, ":make<CR>", "all good\n", status=0)
    assert eff.quickfix and eff.message == "make: no errors" and eng.shared.quickfix == []
    eff = run_make(eng, buf, ":make<CR>", "boom\n", status=2)
    assert eff.message == "shell returned 2: boom"


def test_walking_the_list() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    run_make(eng, buf, ":make<CR>", OUT)
    b = os.path.join(BASE, "b.c")
    assert feed(eng, buf, ":cn<CR>").message == "(2 of 3): warning: two"
    eff = feed(eng, buf, ":cnext<CR>")
    assert eff.goto == (b, 2, 3)
    assert feed(eng, buf, ":cn<CR>").message == "E553: No more items"
    assert feed(eng, buf, ":cp<CR>").message == "(2 of 3): warning: two"
    assert feed(eng, buf, ":cfirst<CR>").message == "(1 of 3): error: one"
    assert feed(eng, buf, ":clast<CR>").message == "(3 of 3): error: three"
    assert feed(eng, buf, ":cc 2<CR>").message == "(2 of 3): warning: two"
    assert feed(eng, buf, ":cc<CR>").message == "(2 of 3): warning: two"
    eff = feed(eng, buf, ":clist<CR>")
    assert eff.show_text is not None and ">  2 " in eff.show_text[1]
    assert feed(eng, buf, ":copen<CR>").commands == ["view.show_problems"]


def test_empty_list_and_grep() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    assert feed(eng, buf, ":cn<CR>").message == "E42: No Errors"
    assert feed(eng, buf, ":cwindow<CR>").commands == []
    assert feed(eng, buf, ":grep<CR>").message == "E471: Argument required"
    eng.shared.grepprg = "rg --vimgrep $*"
    eff = run_make(eng, buf, ":grep foo<CR>", "", status=1)
    assert eff.message == "E480: No match: foo"
    eff = feed(eng, buf, ":grep foo<CR>")
    assert eff.shell is not None and eff.shell.command == "rg --vimgrep foo"


def test_set_makeprg_and_grepprg() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    feed(eng, buf, ":set makeprg=cargo\\ build<CR>")
    assert eng.shared.makeprg == "cargo build"
    assert feed(eng, buf, ":set mp?<CR>").message == "  makeprg=cargo build"
    feed(eng, buf, ":set mp&<CR>")
    assert eng.shared.makeprg == "make"
    feed(eng, buf, ":set gp=git\\ grep\\ -n<CR>")
    assert eng.shared.grepprg == "git grep -n"


def test_set_grepprg_default_is_the_glues() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    eng.shared.prg_defaults["grepprg"] = "'/opt/rg' --vimgrep $*"
    feed(eng, buf, ":set gp=ack<CR>")
    feed(eng, buf, ":set gp&<CR>")
    assert eng.shared.grepprg == "'/opt/rg' --vimgrep $*"


def test_default_grepprg_uses_the_quoted_path() -> None:
    assert quickfix.grepprg("'/usr/bin/rg'") == "'/usr/bin/rg' --vimgrep $*"
    assert quickfix.grepprg('"C:\\Program Files\\rg.exe"', None) == (
        '"C:\\Program Files\\rg.exe" --vimgrep $*'
    )
    assert quickfix.grepprg(None, "/bin/grep") == "/bin/grep -rn $* ."
    assert quickfix.grepprg(None, None) == ""  # not a bare grep (a grep.bat in the project)


def test_default_makeprg_uses_the_quoted_path() -> None:
    assert quickfix.makeprg("'/usr/bin/make'") == "'/usr/bin/make'"
    assert quickfix.makeprg('"C:\\tools\\make.exe"') == '"C:\\tools\\make.exe"'
    assert quickfix.makeprg(None) == ""  # not a bare make (a make.bat in the project)


def test_no_make_or_grep_program_found() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    eng.shared.prg_defaults.update(makeprg="", grepprg="")
    eng.shared.makeprg = eng.shared.grepprg = ""
    eff = feed(eng, buf, ":make<CR>")
    assert eff.shell is None
    assert eff.message == "E35: no make program found (:set makeprg=… or the setting vim.makeprg)"
    eff = feed(eng, buf, ":grep foo<CR>")
    assert eff.shell is None
    assert eff.message == "E35: no grep program found (:set grepprg=… or the setting vim.grepprg)"
    feed(eng, buf, ":set mp=cargo\\ build<CR>")  # :set still works without the default
    eff = feed(eng, buf, ":make<CR>")
    assert eff.shell is not None and eff.shell.command == "cargo build"


def test_set_empty_makeprg_then_back_to_the_default() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    eng.shared.prg_defaults["makeprg"] = eng.shared.makeprg = "'/usr/bin/make'"
    feed(eng, buf, ":set mp=<CR>")  # as in Vim: empty for the session
    assert eng.shared.makeprg == ""
    assert feed(eng, buf, ":set mp?<CR>").message == "  makeprg="
    eff = feed(eng, buf, ":make<CR>")
    assert eff.shell is None
    assert eff.message == "E35: 'makeprg' is empty (:set makeprg& for the default)"
    feed(eng, buf, ":set mp&<CR>")
    assert eng.shared.makeprg == "'/usr/bin/make'"


def test_grep_byte_columns_become_character_columns() -> None:
    # rg --vimgrep: the column is a byte offset; "zażółć " is 7 characters, 11 bytes
    (e,) = quickfix.parse("a.txt:1:12:zażółć foo\n", BASE, grep=True)
    assert e.col == 8 and e.text == "zażółć foo"
    (e,) = quickfix.parse("a.txt:2:7:  ąę foo\n", BASE, grep=True)  # leading blanks count
    assert e.col == 5
    (e,) = quickfix.parse("a.txt:3:5:abc foo\n", BASE, grep=True)
    assert e.col == 5
    (e,) = quickfix.parse("a.c:1:12: error: zażółć\n", BASE)  # :make keeps the column
    assert e.col == 12
    assert quickfix.char_column("😀x", 5) == 2


def test_entry_limit_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quickfix, "MAX_ENTRIES", 3)
    out = "".join(f"a.c:{i}:1: error: e{i}\n" for i in range(1, 6))
    entries, cut = quickfix.read(out, BASE)
    assert len(entries) == 3 and cut
    entries, cut = quickfix.read(out + "noise\n", BASE)
    assert cut
    entries, cut = quickfix.read("".join(out.splitlines(True)[:3]) + "noise\n", BASE)
    assert len(entries) == 3 and not cut
    eng, buf = Engine(), FakeBuffer("|x")
    eff = run_make(eng, buf, ":make<CR>", out)
    assert eff.message == "(1 of 3): error: e1 (the list was cut at 3 entries)"
    eff = run_make(eng, buf, ":make!<CR>", out)
    assert (
        eff.message == "3 entries in the quickfix list (:cc to go) (the list was cut at 3 entries)"
    )


def test_truncated_output_is_reported() -> None:
    eng, buf = Engine(), FakeBuffer("|x")
    eff = feed(eng, buf, ":make<CR>")
    assert eff.shell is not None
    req = Shell(**{**eff.shell.__dict__, "cwd": BASE, "truncated": True})
    eff = eng.finish_shell(buf, req, 1, OUT)
    assert eff.message == "(1 of 3): error: one (the output was too long: only its start was read)"
