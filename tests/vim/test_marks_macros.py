"""Marks, the jumplist, the changelist and macros on the engine."""

from __future__ import annotations

import pytest

from tests.vim.test_engine import FakeBuffer
from tests.vim.test_grammar import keys, run, type_text
from vim.engine import marks as mk
from vim.engine.core import Effects, Engine, Shared


def feed(eng: Engine, buf: FakeBuffer, typed: str) -> Effects:
    eff = Effects()
    for k in keys(typed):
        eff = eng.feed(k, buf)
    return eff


# -- marks ------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "typed", "want"),
    [
        ("  a|bc\nx\ny", "majj'a", "  |abc\nx\ny"),  # ' goes to the first non-blank
        ("  a|bc\nx\ny", "majj`a", "  a|bc\nx\ny"),  # ` to the exact position
        ("|a\nb\nc\nd", "majjd'a", "|d"),  # d'a: linewise
        ("ab|cdef", "ma$d`a", "ab|f"),  # d`a: exclusive (from the cursor back to the mark)
        ("|a\nb\nc", "jjy'aP", "a\nb\n|c"),  # an unset mark: y fails, P has nothing
        ("|a\nb\nc", "Gk''", "|a\nb\nc"),  # '' back to before the latest jump (G)
        ("|one\ntwo\nthree", "/three<CR>``", "|one\ntwo\nthree"),
        ("|a\nb\nc\nd", "jmxggVj<Esc>G'<", "|a\nb\nc\nd"),
        ("|a\nb\nc\nd", "Vj<Esc>G'>", "a\n|b\nc\nd"),
    ],
)
def test_mark_motions(text: str, typed: str, want: str) -> None:
    assert run(text, typed)[0] == want


def test_unset_mark_message() -> None:
    buf = FakeBuffer("|a")
    eff = feed(Engine(), buf, "'z")
    assert "E20" in (eff.message or "")


def test_marks_move_with_edits() -> None:
    buf = FakeBuffer("a\nb\n|c\nd")
    eng = Engine()
    feed(eng, buf, "mcggOnew<Esc>")  # O opens a line above line 0: c moves down
    assert eng.marks.local["c"] == (3, 0)
    feed(eng, buf, "ggdd")  # deleting a line above moves it up again
    assert eng.marks.local["c"] == (2, 0)
    feed(eng, buf, "'cdd")  # deleting its own line deletes the mark
    assert "c" not in eng.marks.local


def test_marks_move_with_typed_inserts() -> None:
    buf = FakeBuffer("|a\nb\nc")
    eng = Engine()
    feed(eng, buf, "jjmzggI")
    type_text(buf, "x\ny\n")  # the editor typed two line breaks
    feed(eng, buf, "<Esc>")
    assert eng.marks.local["z"] == (4, 0)


def test_dot_and_caret_marks_and_changelist() -> None:
    buf = FakeBuffer("|aaa\nbbb\nccc\nddd")
    eng = Engine()
    feed(eng, buf, "x")
    feed(eng, buf, "Gx")
    feed(eng, buf, "kkA")
    type_text(buf, "!")
    feed(eng, buf, "<Esc>")
    assert eng.marks.local["^"] == (1, 4)  # where insert mode was left: after the "!"
    feed(eng, buf, "gg`.")
    assert buf.caret_pos == buf.line_start(1) + 3  # the "!" just typed
    feed(eng, buf, "g;")
    assert eng.pos(buf, buf.caret_pos)[0] == 1  # like Vim: the first g; is the newest change
    feed(eng, buf, "g;")
    assert eng.pos(buf, buf.caret_pos)[0] == 3  # x on the last line
    feed(eng, buf, "g;")
    assert eng.pos(buf, buf.caret_pos)[0] == 0
    eff = feed(eng, buf, "g;")
    assert "E662" in (eff.message or "")
    feed(eng, buf, "g,")
    assert eng.pos(buf, buf.caret_pos)[0] == 3


def test_bracket_marks_after_put() -> None:
    buf = FakeBuffer("|a\nb")
    eng = Engine()
    feed(eng, buf, "yjGp")
    assert eng.marks.local["["] == (2, 0) and eng.marks.local["]"][0] == 3


def test_global_marks_jump_between_buffers() -> None:
    shared = Shared()
    one, two = Engine(shared=shared), Engine(shared=shared)
    one.buffer_key, two.buffer_key = "/p/one.py", "/p/two.py"
    b1, b2 = FakeBuffer("x\n  |here"), FakeBuffer("|other")
    feed(one, b1, "mA")
    eff = feed(two, b2, "'A")
    assert eff.goto == ("/p/one.py", 1, -1)  # another file: the glue opens it
    eff = feed(one, b1, "gg`A")
    assert eff.goto is None and b1.shown() == "x\n  |here"
    one.set_buffer_key("/p/renamed.py")
    assert shared.global_marks["A"][0] == "/p/renamed.py"


def test_jumplist_ctrl_o_ctrl_i() -> None:
    buf = FakeBuffer("|1\n2\n3\n4\n5")
    eng = Engine()
    feed(eng, buf, "3G")  # jump from 1
    feed(eng, buf, "5G")  # jump from 3
    feed(eng, buf, "<C-o>")
    assert eng.pos(buf, buf.caret_pos)[0] == 2
    feed(eng, buf, "<C-o>")
    assert eng.pos(buf, buf.caret_pos)[0] == 0
    feed(eng, buf, "<Tab>")
    assert eng.pos(buf, buf.caret_pos)[0] == 2
    feed(eng, buf, "<C-i>")
    assert eng.pos(buf, buf.caret_pos)[0] == 4
    feed(eng, buf, "<C-i>")  # at the newest end: nothing
    assert eng.pos(buf, buf.caret_pos)[0] == 4


def test_jumplist_between_buffers() -> None:
    shared = Shared()
    one, two = Engine(shared=shared), Engine(shared=shared)
    one.buffer_key, two.buffer_key = "/a", "/b"
    b1, b2 = FakeBuffer("|1\n2\n3"), FakeBuffer("|x\ny")
    feed(one, b1, "G")
    eff = feed(two, b2, "<C-o>")
    assert eff.goto == ("/a", 0, 0)


@pytest.mark.parametrize(
    ("text", "line", "want"),
    [
        ("|a\nb\nc\nd", "'a,'bd", "|d"),  # with ma on line 1 and mb on line 3 below
        ("|a\nb\nc\nd", "'a,'bs/$/!/", "a!\nb!\n|c!\nd"),
    ],
)
def test_marks_in_ex_ranges(text: str, line: str, want: str) -> None:
    buf = FakeBuffer(text)
    eng = Engine()
    feed(eng, buf, "majjmbgg")
    for k in [":", *line, "<CR>"]:
        eng.feed(k, buf)
    assert buf.shown() == want


def test_ex_mark_marks_delmarks() -> None:
    buf = FakeBuffer("|a\nb\nc")
    eng = Engine()
    for k in [":", *"3ka", "<CR>", ":", *"mark B", "<CR>"]:
        eng.feed(k, buf)
    assert eng.marks.local["a"] == (2, 0)
    assert eng.shared.global_marks["B"][1] == (0, 0)
    effs = [eng.feed(k, buf) for k in [":", *"marks", "<CR>"]]
    assert effs[-1].show_text is not None
    title, text = effs[-1].show_text
    assert title == "Vim marks" and " a      3" in text and " B      1" in text
    for k in [":", *"delm a B", "<CR>"]:
        eng.feed(k, buf)
    assert "a" not in eng.marks.local and "B" not in eng.shared.global_marks
    effs = [eng.feed(k, buf) for k in [":", *"marks a", "<CR>"]]
    assert "E283" in (effs[-1].message or "")


def test_ex_line_jump_goes_to_the_jumplist() -> None:
    buf = FakeBuffer("|1\n2\n3")
    eng = Engine()
    for k in [":", "3", "<CR>"]:
        eng.feed(k, buf)
    feed(eng, buf, "''")
    assert buf.shown() == "|1\n2\n3"
    effs = [eng.feed(k, buf) for k in [":", *"jumps", "<CR>"]]
    assert effs[-1].show_text is not None and effs[-1].show_text[0] == "Vim jumps"


def test_shift_rules() -> None:
    whole = mk.Edit(2, 4, -2, True)  # lines 2 and 3 deleted
    assert mk.shift((1, 5), whole) == (1, 5)
    assert mk.shift((2, 0), whole) is None
    assert mk.shift((4, 1), whole) == (2, 1)
    join = mk.Edit(0, 1, -1, False)  # J: line 1 joined onto 0
    assert mk.shift((1, 3), join) == (0, 3)
    assert mk.shift((5, 0), join) == (4, 0)


# -- macros -----------------------------------------------------------------------------------
def test_record_and_replay_normal_commands() -> None:
    buf = FakeBuffer("|a1\na2\na3\na4")
    eng = Engine()
    feed(eng, buf, "qaxjq")
    assert eng.registers.get("a").text == "xj"
    assert eng.recording is None
    feed(eng, buf, "@a")
    feed(eng, buf, "@@")
    assert buf.content == "1\n2\n3\na4"


def test_macro_with_count_and_insert_text() -> None:
    buf = FakeBuffer("|x\nx\nx")
    eng = Engine()
    feed(eng, buf, "qqA")
    type_text(buf, ";")
    feed(eng, buf, "<Esc>jq")
    assert eng.registers.get("q").text == "A;<Esc>j"
    feed(eng, buf, "2@q")
    assert buf.content == "x;\nx;\nx;"


def test_macro_records_search_and_cmdline() -> None:
    buf = FakeBuffer("|foo bar\nfoo baz")
    eng = Engine()
    feed(eng, buf, "qw/foo<CR>")
    for k in [":", *"s/foo/X/", "<CR>"]:
        eng.feed(k, buf)
    feed(eng, buf, "q")
    assert eng.registers.get("w").text == "/foo<CR>:s/foo/X/<CR>"
    assert buf.content == "foo bar\nX baz"
    feed(eng, buf, "@w")
    assert buf.content == "X bar\nX baz"


def test_append_to_a_macro_and_text_notation() -> None:
    buf = FakeBuffer("|abc")
    eng = Engine()
    feed(eng, buf, "qaxqqAxq")
    assert eng.registers.get("a").text == "xx"
    assert mk.text_to_keys("i<lt>b><Esc>\n") == ["i", "<", "b", ">", "<Esc>", "<CR>"]
    assert mk.keys_to_text(["i", "<", "<Esc>"]) == "i<lt><Esc>"


def test_at_colon_repeats_the_last_command_line() -> None:
    buf = FakeBuffer("|a\na\na")
    eng = Engine()
    for k in [":", *"s/a/b/", "<CR>"]:
        eng.feed(k, buf)
    feed(eng, buf, "j@:")
    assert buf.content == "b\nb\na"


def test_recursive_macro_stops() -> None:
    buf = FakeBuffer("|abc")
    eng = Engine()
    eng.registers.regs["r"] = __import__("vim.engine.core", fromlist=["Register"]).Register("@r")
    eff = feed(eng, buf, "@r")
    assert eff is not None  # no RecursionError


def test_q_messages_and_bad_register() -> None:
    eng = Engine()
    buf = FakeBuffer("|a")
    eff = feed(eng, buf, "q!")
    assert "E354" in (eff.message or "")
    eff = feed(eng, buf, "@@")
    assert "E748" in (eff.message or "")
