"""The real cc65 suite (and VICE) when installed; skipped otherwise (CI has neither): the 6502
code pane's compile of a C file, a pure ca65 program built and stopped at a breakpoint in
its .s file, and a breakpoint in the .s file of a C program."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from c64_asm import cc65, cgen, csupport, dbgfile
from c64_asm.dbg_backend import server

from .test_real_cc65 import project
from .test_real_vice import FakeServer, free_port, wait

pytestmark = pytest.mark.skipif(shutil.which("cl65") is None, reason="cc65 is not installed")
VICE = shutil.which("x64sc")

C_FILE = """\
#include <c64.h>
#include "local.h"

static unsigned char n;

int main(void)
{
    unsigned char i;
    for (i = 0; i < LIMIT; ++i) {
        VIC.bordercolor = i;
        n += i;
    }
    return n;
}
"""
PURE = """\
; a pure ca65 program: 10 SYS 2061 from cc65's BASIC header
        .importzp ptr1
BORDER  = $d020

.segment "CODE"
.proc main
        ldx #0
@loop:  stx BORDER
        inx
        cpx #3
        bne @loop
        lda #<count
        sta ptr1
:       inc count
        jmp :-
.endproc

.segment "BSS"
count:  .res 1
"""


def suite() -> cc65.Suite:
    found = cc65.find_suite("cl65")
    assert isinstance(found, cc65.Suite) and found.home is not None
    return found


@pytest.mark.parametrize("opt", ["none", "-O", "-Oirs"])
def test_the_pane_compiles_the_buffer(tmp_path: Path, opt: str) -> None:
    (tmp_path / "local.h").write_text("#define LIMIT 10\n")
    s = suite()
    assert s.home is not None
    r = cgen.compile_text(s.cc65, C_FILE, "main.c", opt=opt, include_dirs=[tmp_path,
                          s.home / "include"], extra=[], cwd=tmp_path, job=cgen.Job())  # fmt: skip
    assert r.error is None and r.listing is not None, r.error
    rows = r.listing.rows
    border = [x for x in rows if x.kind == "ins" and "$D020" in x.text.upper()]
    assert border and all(x.line == 10 for x in border)  # VIC.bordercolor = i;
    assert {9, 10, 11} <= set(r.listing.lines) and r.listing.functions[0].name == "main"
    assert r.listing.functions[0].total.count > 5
    assert all(x.cost is not None for x in rows if x.kind == "ins")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["local.h"]  # nothing written


def test_the_pane_shows_cc65_errors(tmp_path: Path) -> None:
    s = suite()
    r = cgen.compile_text(s.cc65, "int main(void)\n{\n    return nope;\n}\n", "main.c", opt="-O",
                          include_dirs=[], extra=[], cwd=tmp_path, job=cgen.Job())  # fmt: skip
    assert r.listing is None and r.error is not None
    assert r.error.startswith("main.c(3): Error:") and str(tmp_path) not in r.error


def build_pure(tmp_path: Path) -> tuple[csupport.asm.Build, Path]:
    (tmp_path / "game.s").write_text(PURE)
    found = csupport.run_asm_build(tmp_path / "game.s", cc65.CSettings(), tmp_path / "build")
    build, code, output, messages = found
    assert code == 0 and not isinstance(build, str), output
    assert messages == [] and build.kind == "ca65"
    return build, tmp_path


def test_build_a_pure_ca65_program(tmp_path: Path) -> None:
    build, src = build_pure(tmp_path)
    prg = build.prg.read_bytes()
    assert prg[:2] == b"\x01\x08" and b"\x9e2061" in prg[:16]  # load address, SYS 2061
    assert sorted(p.name for p in src.iterdir()) == ["build", "game.s"]
    assert build.debug_info is not None
    info = dbgfile.read(build.debug_info, src, skip=build.prg.parent / "obj")
    game = dbgfile.norm(src, "game.s")
    assert info.c_lines == {} and info.source_map().address[(game, 7)] == 0x080D  # ldx #0
    assert [v.name for v in info.variables] == []  # count is not exported


def debug(build: csupport.asm.Build, src: Path, path: str, line: int) -> None:
    """Run ``build`` in VICE and stop at ``path``'s ``line`` (a breakpoint from the debug
    file), then step one instruction."""
    assert build.debug_info is not None
    info = dbgfile.read(build.debug_info, src, skip=build.prg.parent / "obj")
    smap = info.source_map()
    bp = smap.address[(dbgfile.norm(src, path), line)]
    port = free_port()
    vice = subprocess.Popen(
        [VICE or "x64sc", "-binarymonitor", "-binarymonitoraddress", f"ip4://127.0.0.1:{port}",
         "+sound", "-warp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    s = FakeServer()
    server.setup(s)
    try:
        s.methods["connect"]({"port": port, "timeout": 20})
        s.methods["lines"](info.line_table())
        s.methods["breakpoints"]({"addresses": [bp]})
        s.methods["autostart"]({"path": str(build.prg)})
        s.methods["resume"](None)
        assert wait(lambda: any(e == {"kind": "stopped", "pc": bp} for e in s.events), 30)
        where = smap.nearest_line(bp)
        assert where == (dbgfile.norm(src, path), line)
        s.events.clear()
        s.methods["step"]({"over": False})
        assert wait(lambda: any(e.get("kind") == "stopped" for e in s.events), 10)
        s.methods["quit"](None)
        assert vice.wait(10) is not None
    finally:
        if vice.poll() is None:
            vice.terminate()
        time.sleep(0.1)


@pytest.mark.skipif(VICE is None, reason="VICE is not installed")
def test_debug_a_pure_ca65_program(tmp_path: Path) -> None:
    build, src = build_pure(tmp_path)
    debug(build, src, "game.s", 14)  # ":       inc count"


@pytest.mark.skipif(VICE is None, reason="VICE is not installed")
def test_a_breakpoint_in_the_s_file_of_a_c_program(tmp_path: Path) -> None:
    src = project(tmp_path)  # main.c calls nothing() of helper.s
    build, code, output, _ = csupport.run_asm_build(src / "helper.s", cc65.CSettings(),
                                                    src / "build")  # fmt: skip
    assert code == 0 and not isinstance(build, str), output
    assert build.kind == "cc65" and build.prg.name == "main.prg"  # the folder's C program
    debug(build, src, "helper.s", 3)  # "    rts"


IRQ = """\
; an interrupt routine, linked with main.s: not where the program starts
.export irq
.segment "CODE"
.proc irq
        inc $d019
        jmp $ea31
.endproc
"""
MAIN_S = """\
.import irq
.segment "CODE"
.proc main
        lda #2
        sta $d020
        lda #<irq
        rts
.endproc
"""


@pytest.mark.parametrize("edited", ["irq.s", "main.s"])
def test_a_multi_file_program_starts_in_main_s(tmp_path: Path, edited: str) -> None:
    """ld65 puts the first object's CODE right after the BASIC header (SYS 2061 = $080D):
    main.s is linked first whichever file is edited, so the program starts in it."""
    (tmp_path / "irq.s").write_text(IRQ)
    (tmp_path / "main.s").write_text(MAIN_S)
    found = csupport.run_asm_build(tmp_path / edited, cc65.CSettings(), tmp_path / "build")
    build, code, output, _ = found
    assert code == 0 and not isinstance(build, str), output
    assert build.prg.name == "main.prg"
    prg = build.prg.read_bytes()
    assert b"\x9e2061" in prg[:16]
    at = 0x080D - 0x0801 + 2  # the load address takes 2 bytes
    assert prg[at : at + 5] == bytes([0xA9, 0x02, 0x8D, 0x20, 0xD0])  # lda #2 / sta $d020
    assert build.debug_info is not None
    info = dbgfile.read(build.debug_info, tmp_path, skip=build.prg.parent / "obj")
    assert info.source_map().address[(dbgfile.norm(tmp_path, "main.s"), 4)] == 0x080D


def test_without_main_s_the_edited_file_comes_first(tmp_path: Path) -> None:
    (tmp_path / "a.s").write_text(IRQ.replace("irq", "first"))
    (tmp_path / "b.s").write_text(MAIN_S.replace("irq", "first"))
    build, code, output, _ = csupport.run_asm_build(tmp_path / "b.s", cc65.CSettings(),
                                                    tmp_path / "build")  # fmt: skip
    assert code == 0 and not isinstance(build, str), output
    assert build.prg.name == "b.prg"
    prg = build.prg.read_bytes()
    assert prg[0x080D - 0x0801 + 2 :][:2] == bytes([0xA9, 0x02])
