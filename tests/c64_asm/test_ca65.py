"""ca65 as an assembler dialect: telling it (and the GNU assembler's .s files) apart, its
syntax in the line reader, go to label, the build plan of a pure ca65 program, and the
plugin on a fake editor — a .s file's colours, hover, F12, its build with stand-in tools
and stepping by instructions in an .s file of a C program."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from c64_asm import assemblers as asm
from c64_asm import cc65, csupport, parse
from c64_asm import debugger as dbg
from c64_asm import main as plugin
from tests.fakes import FakeWindow

from .test_csupport import Done, c_build, fake_suite, fake_tools, run
from .test_debugger import FakeVice
from .test_plugin import Ctx, View

CA65 = """\
; a ca65 program
        .importzp ptr1
BORDER  = $d020

.segment "CODE"
.proc main
        ldx #0
@loop:  stx BORDER
        inx
        bne @loop
:       inc $d021
        lda (ptr1),y
        jmp :-
.endproc

.proc other
@loop:  dex
        bne @loop
        beq :+
        nop
:       rts
.endproc
"""
GNU = """\
    .section .text
    .globl main
main:
    mov %eax, %ebx
    ret
"""


# -- telling ca65 apart ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "want"),
    [
        ('.segment "CODE"\n', True),
        ("  .proc main\n  rts\n  .endproc\n", True),
        ("  .import _foo, _bar\n", True),
        ("  .export _nothing\n_nothing: rts\n", True),
        ("buf: .res 10\n", True),
        ("@loop:  dex\n", True),
        (":   inc $d021\n", True),
        ("    bne :-\n", True),
        ('  .import source "lib.asm"\n', False),  # KickAssembler
        ("  .proc main\n  rts\n  .pend\n", False),  # 64tass
        ("  .segment foo\n", False),  # 64tass's .segment: no quotes
        ("!byte 1\n", False),
    ],
)
def test_ca65_syntax(text: str, want: bool) -> None:
    assert asm.looks_like_ca65(text) is want


def test_the_entry_file_is_linked_first(tmp_path: Path) -> None:
    """Without a main.s the edited file comes first (it names the program too)."""
    for name in ("a.s", "b.s", "c.s"):
        (tmp_path / name).write_text("rts\n")
    sources = cc65.asm_sources_for(tmp_path / "b.s")
    assert not isinstance(sources, str)
    out = tmp_path / "build"
    b = cc65.asm_plan(tmp_path / "b.s", sources, suite(tmp_path), cc65.CSettings(), out)
    objects = [a for a in b.steps[-1] if a.endswith(".s.o")]
    assert [Path(o).name for o in objects] == ["b.s.o", "a.s.o", "c.s.o"]
    assert b.prg == out / "b.prg"


KICK = """\
// a KickAssembler file with a label in the root scope
BasicUpstart2(start)
start:
        jsr init
        rts
init: {
@done:  rts
}
"""


def test_a_cheap_local_label_alone_does_not_pick_ca65() -> None:
    """``@name:`` at a line start is ca65's cheap local label, but other assemblers' sources
    may have one: in an .asm file KickAssembler's own syntax wins, and ``@x:`` alone
    does not pick ca65 (whose builds take .s files only)."""
    s = asm.Settings()
    assert asm.detect(KICK, s, {}, suffix=".asm") == "kickass"
    assert asm.detect("@loop:  dex\n  bne @loop\n", s, {}, suffix=".asm") is None
    assert asm.detect("@loop:  dex\n", s, {"acme": "/bin/acme"}, suffix=".asm") == "acme"
    assert asm.detect("@loop:  dex\n", s, {}, suffix=".s") == "ca65"
    # with ca65's own directives it is ca65's, @ labels or not
    assert asm.detect('.segment "CODE"\n@loop: dex\n', s, {}, suffix=".asm") == "ca65"
    assert asm.looks_like_ca65("@loop:  dex\n") and not asm.ca65_directives("@loop:  dex\n")
    # a .s file: still 6502 code, unless the GNU assembler's directives say otherwise
    assert asm.s_file_is_6502("@loop:  dex\n", "auto", False)
    assert not asm.s_file_is_6502("\t.text\n@note: x\n\tbx lr\n", "auto", True)


def test_detect() -> None:
    s = asm.Settings()
    assert asm.detect(CA65, s, {}) == "ca65"
    assert asm.detect('  .import source "x.asm"\n', s, {}) == "kickass"
    assert asm.detect('  .cpu "6502"\n', s, {}) == "64tass"
    # a .s file: ca65 unless its syntax is another assembler's; in a C folder always ca65
    assert asm.detect("  lda #1\n", s, {}, suffix=".s") == "ca65"
    assert asm.detect("  !byte 1\n", s, {}, suffix=".s") == "acme"
    assert asm.detect("  !byte 1\n", s, {}, suffix=".s", c_folder=True) == "ca65"
    assert asm.detect("  lda #1\n", asm.Settings(assembler="ca65"), {}) == "ca65"
    assert asm.detect("  lda #1\n", asm.Settings(assembler="acme"), {}, suffix=".s") == "acme"


@pytest.mark.parametrize(
    ("text", "assembler", "c_folder", "want"),
    [
        (CA65, "auto", False, True),
        ("    lda #1\n    rts\n", "auto", False, False),  # unknown: not decorated
        ("    lda #1\n    rts\n", "auto", True, True),  # 6502 code next to C files
        ("    lda #1\n    rts\n", "ca65", False, True),
        (GNU, "auto", True, False),  # the GNU assembler's, also next to C files
        ("    ldr r0, =1\n    bx lr\n", "auto", True, False),  # no 6502 instruction
        ("  !byte 1\n", "auto", False, True),
    ],
)
def test_which_s_files_are_6502(text: str, assembler: str, c_folder: bool, want: bool) -> None:
    assert asm.s_file_is_6502(text, assembler, c_folder) is want


# -- reading ca65 ---------------------------------------------------------------------------------
def test_ca65_lines() -> None:
    lines, symbols, defined = parse.parse(CA65)
    assert symbols == {"BORDER": 0xD020}
    assert defined["main"] == 5 and defined["@loop"] == 7 and defined["other"] == 15
    assert lines[5].directive is not None and lines[5].label == (6, 10, "main")
    assert lines[13].directive is not None and lines[13].label is None  # .endproc
    assert lines[10].unnamed and lines[10].mnemonic is not None
    assert lines[10].tokens[0] == (0, 1, "label")
    assert lines[11].zero_page and lines[11].mode == "indy"  # (ptr1),y: .importzp
    assert parse.cycles(lines[12], symbols) == parse.Cycles(3, 3, 3, "")  # jmp :-
    assert parse.cycles(lines[9], symbols).low == 2  # type: ignore[union-attr]  # bne @loop


def test_zero_page_and_address_size() -> None:
    src = (
        ".zeropage\nzpv: .res 2\n.code\n  lda zpv\n  lda z:$1234\n  lda a:$12\n"
        '.segment "BSS"\nbig: .res 2\n.code\n  lda big\n  lda #.lobyte($1234)\n'
    )
    lines, _symbols, _ = parse.parse(src)
    modes = [ln.mode for ln in lines if ln.mnemonic is not None]
    assert modes == ["zp", "zp", "abs", "abs", "imm"]
    assert parse.value(".hibyte($1234)", {}) == 0x12 and parse.value(".lobyte($1234)", {}) == 0x34


@pytest.mark.parametrize(
    ("name", "at", "want"),
    [
        ("@loop", 9, 7),  # in main
        ("@loop", 17, 16),  # in other: its own @loop
        (":-", 12, 10),
        (":+", 18, 20),
        (":--", 12, None),
        ("main", 20, 5),
        ("BORDER", 7, 2),
        ("nothing", 7, None),
    ],
)
def test_label_line(name: str, at: int, want: int | None) -> None:
    lines, _, defined = parse.parse(CA65)
    assert parse.label_line(lines, name, at, defined) == want


# -- building a pure ca65 program ----------------------------------------------------------------
def suite(tmp_path: Path) -> cc65.Suite:
    return cc65.Suite("/x/cc65", "/x/ca65", "/x/ld65", tmp_path / "home")


def test_asm_plan(tmp_path: Path) -> None:
    (tmp_path / "irq.s").write_text("rts\n")
    (tmp_path / "main.s").write_text(CA65)
    sources = cc65.asm_sources_for(tmp_path / "irq.s")
    assert sources == [tmp_path / "irq.s", tmp_path / "main.s"]
    assert not isinstance(sources, str)
    out = tmp_path / "build"
    b = cc65.asm_plan(tmp_path / "irq.s", sources, suite(tmp_path), cc65.CSettings(), out)
    assert b.kind == "ca65" and b.prg == out / "main.prg" and b.labels == out / "main.lbl"
    home = tmp_path / "home"
    # main.s first: SYS 2061 enters the first object's CODE
    assert b.steps[0] == [
        "/x/ca65", "-t", "c64", "-g", "--include-dir", str(home / "asminc"),
        "-o", str(out / "obj" / "main.s.o"), str(tmp_path / "main.s"),
    ]  # fmt: skip
    assert b.steps[-1] == [
        "/x/ld65", "-C", str(home / "cfg" / "c64-asm.cfg"), "-u", "__EXEHDR__", "--lib-path",
        str(home / "lib"), "--cfg-path", str(home / "cfg"), "-o", str(out / "main.prg"),
        "--dbgfile", str(out / "main.dbg"), "-Ln", str(out / "main.lbl"), "-m",
        str(out / "main.map"), str(out / "obj" / "main.s.o"), str(out / "obj" / "irq.s.o"),
        str(home / "lib" / "c64.lib"),
    ]  # fmt: skip
    own = cc65.CSettings(ld65_args=["-C", "/cfg/my.cfg"])
    b = cc65.asm_plan(tmp_path / "irq.s", sources, suite(tmp_path), own, out)
    assert not any("c64-asm.cfg" in a for a in b.steps[-1]) and "__EXEHDR__" not in b.steps[-1]
    assert b.steps[-1][b.steps[-1].index("-C") + 1] == "/cfg/my.cfg"
    # ld65 takes one -C / -t: the user's -t replaces the plugin's -C as well
    b = cc65.asm_plan(tmp_path / "irq.s", sources, suite(tmp_path),
                      cc65.CSettings(ld65_args=["-t", "c64"]), out)  # fmt: skip
    assert "-C" not in b.steps[-1]


def test_c_files_and_too_many_sources(tmp_path: Path) -> None:
    assert not cc65.has_c_files(tmp_path)
    (tmp_path / "x.s").write_text("")
    assert not cc65.has_c_files(tmp_path)
    (tmp_path / "main.c").write_text("")
    assert cc65.has_c_files(tmp_path) and not cc65.has_c_files(tmp_path / "nope")
    for n in range(cc65.MAX_SOURCES + 1):
        (tmp_path / f"m{n}.s").write_text("")
    assert isinstance(cc65.asm_sources_for(tmp_path / "x.s"), str)


# -- in the editor --------------------------------------------------------------------------------
def start(
    tmp_path: Path, text: str = CA65, name: str = "game.s", **settings: Any
) -> tuple[Ctx, FakeWindow, View, plugin.C64]:
    window = FakeWindow(tmp_path)
    path = tmp_path / name
    path.write_text(text)
    view = View(text, path)
    window._views.append(view)
    ctx = Ctx(window, settings)
    plugin.activate(ctx)
    assert plugin.PLUGIN is not None
    return ctx, window, view, plugin.PLUGIN


def test_a_ca65_file_is_decorated(tmp_path: Path) -> None:
    ctx, _, view, c64 = start(tmp_path)
    assert ("c64_asm.file", True) in ctx.contexts and c64.is_asm(view)
    labels = [view.substr(r) for r in view.lit["c64_asm.label"][0]]
    assert labels[:4] == ["BORDER", "main", "@loop", ":"]
    marks = view.markers["c64_asm.cycles"]
    assert marks[11].text == "5+" and marks[12].text == "3"
    assert any(i.label == ".endproc" for i in ctx.completions[0][0](view, 0))


def test_gnu_and_plain_s_files(tmp_path: Path) -> None:
    ctx, window, view, c64 = start(tmp_path, GNU, "start.s")
    ctx.drain()  # the folder's C files are looked for in a worker
    assert not c64.is_asm(view) and "c64_asm.label" not in view.lit
    assert c64.hover(view, 3) is None and c64.complete(view, 3) == []
    plain = View("    lda #1\n    rts\n", tmp_path / "plain.s")
    window._views.append(plain)
    c64.decorate(plain)
    assert not c64.is_asm(plain)
    (tmp_path / "main.c").write_text("int main(void) { return 0; }\n")
    c64.c_folders.clear()
    c64.decorate(plain)
    ctx.drain()  # now the folder has C files: its 6502 .s files are ca65's
    assert c64.is_asm(plain) and plain.markers["c64_asm.cycles"][0].text == "2"
    assert not c64.is_asm(view)  # the GNU file still is not


class EditorLinesView(View):
    """Lines as the editor has them: broken at \r\n, \r and \n only, a line's region
    without its line break (a CRLF file on Windows keeps its \r\n in the buffer)."""

    def _line_starts(self) -> list[int]:
        return [0] + [m.end() for m in parse.EOL.finditer(self._text)]

    def line_region(self, line: int) -> api.Region:
        starts = self._line_starts()
        begin = starts[line]
        end = len(self._text) if line + 1 >= len(starts) else starts[line + 1]
        while end > begin and self._text[end - 1] in "\r\n":
            end -= 1
        return api.Region(begin, end)


@pytest.mark.parametrize("eol", ["\r\n", "\r"])
def test_go_to_label_in_a_crlf_file(tmp_path: Path, eol: str) -> None:
    """Positions in a CRLF (or CR) buffer: the label's line is the tab's line; a form feed
    or U+2028 in a comment does not shift the lines (str.splitlines breaks there, the editor
    does not)."""
    text = CA65.replace("; a ca65 program", "; a ca65 program \f page \u2028 two")
    text = text.replace("\n", eol)
    ctx, _, _, c64 = start(tmp_path)
    view = EditorLinesView(text, tmp_path / "crlf.s")
    ctx.window._views.append(view)  # type: ignore[attr-defined]
    [loc] = c64.definition(view, text.index("bne @loop") + 5) or []
    assert (loc.line, loc.column) == (7, 0)
    assert view.substr(view.line_region(loc.line)).startswith("@loop:")
    [loc] = c64.definition(view, text.index("stx BORDER") + 5) or []
    assert loc.line == 2
    h = c64.hover(view, text.index("bne @loop") + 5)
    assert h is not None and "line 8" in h.markdown


def test_hover_and_go_to_label(tmp_path: Path) -> None:
    ctx, _, view, c64 = start(tmp_path)
    text = view.text()
    use = text.index("bne @loop") + 5
    h = c64.hover(view, use)
    assert h is not None and "line 8" in h.markdown
    [loc] = c64.definition(view, use) or []
    assert loc.path == view.path and (loc.line, loc.column) == (7, 0)
    back = text.index("jmp :-") + 5
    [loc] = c64.definition(view, back) or []
    assert loc.line == 10
    ahead = text.index("beq :+") + 5
    [loc] = c64.definition(view, ahead) or []
    assert loc.line == 20
    [loc] = c64.definition(view, text.index("stx BORDER") + 5) or []
    assert loc.line == 2
    assert c64.definition(view, text.index("; a ca65") + 3) is None  # a comment
    assert ctx.definitions == [c64.definition]


def test_build_a_pure_ca65_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "irq.s").write_text("  rts\n")
    ctx, window, view, _c64 = start(tmp_path)
    fake_suite(tmp_path, monkeypatch)
    ran = fake_tools(monkeypatch)
    run(ctx, window, view, "build")  # type: ignore[arg-type]
    ctx.drain()
    assert [Path(a[0]).name for a in ran] == ["ca65", "ca65", "ld65"]
    assert str(tmp_path / "cc65home" / "cfg" / "c64-asm.cfg") in ran[-1]
    assert "__EXEHDR__" in ran[-1]
    assert "C64: game.prg built (2 bytes, ca65)" in window.statuses
    assert sorted(p.name for p in tmp_path.iterdir()) == ["build", "game.s", "irq.s"]


def test_a_ca65_error_becomes_a_diagnostic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view, _c64 = start(tmp_path)
    fake_suite(tmp_path, monkeypatch)
    out = f"{tmp_path / 'game.s'}(7): Error: Unexpected trailing garbage characters\n"
    fake_tools(monkeypatch, {"ca65": Done(1, out)})
    run(ctx, window, view, "build")  # type: ignore[arg-type]
    ctx.drain()
    [diag] = ctx.diag.items[str((tmp_path / "game.s").resolve())]
    assert diag.line == 6 and diag.severity == "error"
    assert "build failed — Unexpected trailing garbage" in window.statuses[-1]


def test_a_s_file_of_a_c_program_builds_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "main.c").write_text("int main(void) { return 0; }\n")
    ctx, window, view, c64 = start(tmp_path, "_f:  rts\n", name="helper.s")
    ctx.drain()
    assert c64.is_asm(view)  # 6502 code in a C folder
    fake_suite(tmp_path, monkeypatch)
    ran = fake_tools(monkeypatch)
    run(ctx, window, view, "build")  # type: ignore[arg-type]
    ctx.drain()
    assert [Path(a[0]).name for a in ran] == ["cc65", "ca65", "ca65", "ld65"]
    assert "C64: main.prg built (2 bytes, cc65)" in window.statuses


def test_stepping_in_an_s_file_of_a_c_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, window, view, c64 = start(tmp_path, "  nop\n  rts\n  rts\n", name="sub.s")
    monkeypatch.setattr(dbg.asm, "find_program", lambda n: f"/bin/{n}")
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    (tmp_path / "game.c").write_text("#include <c64.h>\n" + "\n" * 11)
    c64.c_folders.clear()
    ctx.drain()
    at = view.line_region(1).a  # sub.s line 2, at $082C (test_dbgfile.SMALL)
    view.set_selections([api.Region(at, at)])
    run(ctx, window, view, "toggle_breakpoint")  # type: ignore[arg-type]
    c64.debugger.launch(c_build(tmp_path))
    ctx.drain()
    ctx.drain()
    backend = ctx.dbg
    assert backend.calls[1][0] == "breakpoints"
    assert [i["address"] for i in backend.calls[1][1]["items"]] == [0x82C]
    backend.state_answer = {"registers": {"PC": 0x82C}, "memory": {}, "code": {}}
    backend.event({"kind": "resumed", "pc": 0xFD75})
    backend.event({"kind": "stopped", "pc": 0x82C})
    ctx.drain()
    for command, call in [
        ("step_over", ("step", {"over": True})),  # an .s line: by instructions
        ("step_into", ("step", {"over": False})),
        ("step_out", ("step_out", None)),
    ]:
        run(ctx, window, view, command)  # type: ignore[arg-type]
        ctx.drain()
        assert backend.calls[-1] == call
    backend.event({"kind": "resumed", "pc": 0x82C})
    backend.event({"kind": "stopped", "pc": 0x82A})  # a C line again: by C lines
    ctx.drain()
    run(ctx, window, view, "step_over")  # type: ignore[arg-type]
    ctx.drain()
    assert backend.calls[-1] == ("c_step", {"mode": "over"})
    c64.debugger.stop()
    ctx.drain()


def test_debugging_a_pure_ca65_build_reads_the_debug_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _window, view, c64 = start(tmp_path)
    monkeypatch.setattr(dbg.asm, "find_program", lambda n: f"/bin/{n}")
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    b = c_build(tmp_path)
    c64.debugger.launch(csupport.asm.Build("ca65", [], b.prg, b.labels, None, view.path,
                                           debug_info=b.debug_info))  # fmt: skip
    ctx.drain()
    ctx.drain()
    assert [m for m, _ in ctx.dbg.calls][:2] == ["connect", "breakpoints"]
    assert c64.debugger.session is not None and c64.debugger.session.info is not None
    c64.debugger.stop()
    ctx.drain()


def test_a_new_c_file_makes_the_folder_s_s_files_ca65(tmp_path: Path) -> None:
    ctx, window, view, c64 = start(tmp_path, "    lda #1\n    rts\n", name="plain.s")
    ctx.drain()
    assert not c64.is_asm(view)
    c_view = View("int main(void) { return 0; }\n", tmp_path / "main.c")
    c_view.path.write_text(c_view.text())  # type: ignore[union-attr]
    window._views.append(c_view)
    ctx.events.emit(api.Event("file_saved", view=c_view))  # type: ignore[attr-defined]
    assert c64.is_asm(view) and view.markers["c64_asm.cycles"][0].text == "2"


def test_is_asm_reads_the_tab_again_only_after_a_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """is_asm runs on every caret move, hover and completion: the head of the tab is read
    (and classified) again only after a text_changed event or a change of its length."""
    ctx, _window, view, c64 = start(tmp_path, "    lda #1\n", name="plain.s")
    ctx.drain()
    assert not c64.is_asm(view)
    reads: list[int] = []
    substr = view.substr
    monkeypatch.setattr(view, "substr", lambda r: reads.append(1) or substr(r))
    for _ in range(5):
        assert not c64.is_asm(view)
    assert reads == []
    view.set_text('.segment "CODE"\n')  # ca65's: a different length
    assert c64.is_asm(view) and len(reads) == 1
    view.set_text('.segment "DATA"\n')  # the same length: known after text_changed
    ctx.events.emit(api.Event("text_changed", view=view))  # type: ignore[attr-defined]
    ctx.drain()
    assert c64.is_asm(view)
    assert len(reads) >= 2
    ctx.events.emit(api.Event("file_closed", view=view))  # type: ignore[attr-defined]
    assert view.id in c64.edits  # still open in the window


def test_c_files_made_outside_the_editor_are_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A .c file created or deleted outside the editor: the folder is looked at again (in a
    worker) once C_FOLDER_TTL passed, listed again only when its modification time changed."""
    clock = [1000.0]
    monkeypatch.setattr(plugin.time, "monotonic", lambda: clock[0])
    ctx, _window, view, c64 = start(tmp_path, "    lda #1\n    rts\n", name="plain.s")
    ctx.drain()
    assert not c64.is_asm(view)
    (tmp_path / "main.c").write_text("int main(void) { return 0; }\n")
    assert not c64.is_asm(view)  # not looked at again yet
    ctx.drain()
    assert not c64.is_asm(view)
    clock[0] += plugin.C_FOLDER_TTL + 1
    c64.is_asm(view)  # starts the check in a worker
    ctx.drain()
    assert c64.is_asm(view) and view.markers["c64_asm.cycles"][0].text == "2"
    (tmp_path / "main.c").unlink()
    clock[0] += plugin.C_FOLDER_TTL + 1
    c64.is_asm(view)
    ctx.drain()
    assert not c64.is_asm(view)
    # an unchanged, settled folder is not listed again
    old = 1_000_000_000
    import os

    os.utime(tmp_path, (old, old))
    clock[0] += plugin.C_FOLDER_TTL + 1
    c64.is_asm(view)
    ctx.drain()  # lists it: its time changed
    listed: list[Path] = []
    monkeypatch.setattr(plugin.cc65, "has_c_files", lambda f: listed.append(f) or False)
    clock[0] += plugin.C_FOLDER_TTL + 1
    c64.is_asm(view)
    ctx.drain()
    assert listed == [] and not c64.is_asm(view)


def test_ca65_builds_only_s_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """c64_asm.assembler = ca65 on an .asm / .inc source: a clear error, nothing run."""
    for name in ("game.asm", "macros.inc"):
        ctx, window, view, _c64 = start(tmp_path, CA65, name=name, assembler="ca65")
        fake_suite(tmp_path, monkeypatch)
        ran = fake_tools(monkeypatch)
        run(ctx, window, view, "build")  # type: ignore[arg-type]
        ctx.drain()
        assert ran == []
        assert f"ca65 assembles .s files only: {name} is not one" in window.errors[-1]
