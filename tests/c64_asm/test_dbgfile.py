"""ld65's debug file: a small hand-written one (CI has no cc65), and the one the real cl65
writes when cc65 is installed."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from c64_asm import dbgfile

# game.c: f() on lines 3-5 at $0810-$0818, main() on lines 8-10 (line 9 in two pieces),
# sub.s line 2; obj/game.c.s is the build's generated assembly, runtime/popa.s a library
# module (not on disk); variables total (DATA, 2 bytes by its span), counter (BSS, 1) and
# buf (BSS, no span: up to the next label, a function static L0005)
SMALL = """\
version\tmajor=2,minor=0
info\tcsym=0,file=4,lib=0,line=9,mod=2,scope=3,seg=3,span=12,sym=7,type=0
file\tid=0,name="game.c",size=100,mtime=0x0,mod=0
file\tid=1,name="build/obj/game.c.s",size=100,mtime=0x0,mod=0
file\tid=2,name="runtime/popa.s",size=10,mtime=0x0,mod=0
file\tid=3,name="sub.s",size=10,mtime=0x0,mod=1
seg\tid=0,name="CODE",start=0x000810,size=0x0020,addrsize=absolute,type=ro
seg\tid=1,name="DATA",start=0x000900,size=0x0003,addrsize=absolute,type=rw
seg\tid=2,name="BSS",start=0x000A00,size=0x0005,addrsize=absolute,type=rw
span\tid=0,seg=0,start=0,size=3
span\tid=1,seg=0,start=3,size=5
span\tid=2,seg=0,start=8,size=1
span\tid=3,seg=0,start=9,size=6
span\tid=4,seg=0,start=15,size=4
span\tid=5,seg=0,start=25,size=3
span\tid=6,seg=0,start=19,size=6
span\tid=7,seg=0,start=28,size=1
span\tid=8,seg=1,start=0,size=2,type=1
span\tid=9,seg=2,start=0,size=1
span\tid=11,seg=0,start=3,size=2
span\tid=12,seg=0,start=0,size=9
line\tid=0,file=0,line=3,type=1,span=0
line\tid=1,file=0,line=4,type=1,span=1
line\tid=2,file=0,line=5,type=1,span=2
line\tid=3,file=0,line=8,type=1,span=3
line\tid=4,file=0,line=9,type=1,span=4+5
line\tid=5,file=0,line=10,type=1,span=6
line\tid=6,file=3,line=2,span=7
line\tid=7,file=1,line=20,span=11
line\tid=8,file=2,line=5,span=7
line\tid=9,file=0,line=11
scope\tid=0,name="",mod=0,size=28,span=12
scope\tid=1,name="_f",mod=0,type=scope,size=9,parent=0,sym=0,span=12
scope\tid=2,name="_main",mod=0,type=scope,size=19,parent=0,sym=1
sym\tid=0,name="_f",addrsize=absolute,size=9,scope=0,def=1,val=0x810,seg=0,type=lab
sym\tid=1,name="_main",addrsize=absolute,size=19,scope=0,def=2,val=0x819,seg=0,type=lab
sym\tid=2,name="_total",addrsize=absolute,scope=0,def=3,val=0x900,seg=1,type=lab
sym\tid=3,name="_counter",addrsize=absolute,scope=0,def=4,val=0xA00,seg=2,type=lab
sym\tid=4,name="_buf",addrsize=absolute,scope=0,def=5,val=0xA01,seg=2,type=lab
sym\tid=5,name="L0005",addrsize=absolute,scope=2,def=6,val=0xA03,seg=2,type=lab
sym\tid=6,name="sp",addrsize=zeropage,scope=0,def=7,type=imp
csym\tid=0,name="f",scope=1,type=0,sc=ext,sym=0
future\tid=0,something="new"
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "game.c").write_text("\n" * 12)
    (tmp_path / "sub.s").write_text("\n" * 3)
    (tmp_path / "build" / "obj").mkdir(parents=True)
    (tmp_path / "build" / "obj" / "game.c.s").write_text("\n" * 30)
    (tmp_path / "build" / "game.dbg").write_text(SMALL)
    return tmp_path


def test_lines_functions_and_variables(project: Path) -> None:
    info = dbgfile.read(project / "build" / "game.dbg", project, skip=project / "build" / "obj")
    game = dbgfile.norm(project, "game.c")
    sub = dbgfile.norm(project, "sub.s")
    assert info.c_lines[(game, 3)] == [(0x810, 0x813)]
    assert info.c_lines[(game, 9)] == [(0x81F, 0x823), (0x829, 0x82C)]
    assert (game, 11) not in info.c_lines  # no span: no code
    # the generated assembly (under skip) and the library module (not on disk) stay out
    assert list(info.asm_lines) == [(sub, 2)]
    assert [(f.name, f.start, f.end) for f in info.functions] == [
        ("f", 0x810, 0x819),
        ("main", 0x819, 0x82C),  # no span: the label's size
    ]
    assert [(v.name, v.address, v.size, v.segment) for v in info.variables] == [
        ("total", 0x900, 2, "DATA"),
        ("counter", 0xA00, 1, "BSS"),
        ("buf", 0xA01, 2, "BSS"),
    ]


def test_source_map(project: Path) -> None:
    info = dbgfile.read(project / "build" / "game.dbg", project, skip=project / "build" / "obj")
    smap = info.source_map()
    game = dbgfile.norm(project, "game.c")
    assert smap.address[(game, 9)] == 0x81F  # a breakpoint goes on the first address
    assert smap.nearest_line(0x82A) == (game, 9)  # inside the second piece
    assert smap.nearest_line(0x815) == (game, 4)
    assert smap.nearest_line(0x82C) == (dbgfile.norm(project, "sub.s"), 2)
    assert smap.nearest_line(0x900) is None  # exact: no looking back into the code
    table = info.line_table()
    assert [0x81F, 0x823, 4] in table["ranges"] and [0x829, 0x82C, 4] in table["ranges"]
    assert 0x829 in table["starts"] and table["functions"] == [[0x810, 0x819], [0x819, 0x82C]]


def test_without_skip_the_generated_lines_count(project: Path) -> None:
    info = dbgfile.read(project / "build" / "game.dbg", project)
    gen = dbgfile.norm(project, "build/obj/game.c.s")
    assert info.asm_lines[(gen, 20)] == [(0x813, 0x815)]
    # a C line wins over an assembly line for the same address
    assert info.source_map().nearest_line(0x813) == (dbgfile.norm(project, "game.c"), 4)


def test_a_huge_debug_file_is_refused(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dbgfile, "MAX_DBG", 100)
    with pytest.raises(ValueError, match="over the"):
        dbgfile.read(project / "build" / "game.dbg", project)


def test_inside() -> None:
    assert dbgfile.inside(os.path.join("a", "b", "c"), os.path.join("a", "b"))
    assert not dbgfile.inside(os.path.join("a", "bc"), os.path.join("a", "b"))
    assert not dbgfile.inside("x", None)
    assert not dbgfile.inside(os.path.abspath("x"), "relative")  # commonpath refuses: no error


def test_garbage_is_skipped(tmp_path: Path) -> None:
    info = dbgfile.parse("nonsense\nline\tid=x\nspan\tid=1,seg=9,start=0,size=1\n", tmp_path)
    assert info.c_lines == {} and info.variables == [] and info.functions == []


def test_format_value() -> None:
    assert dbgfile.format_value(b"\x05") == "5 ($05)"
    assert dbgfile.format_value(b"\xff") == "255 ($FF), signed -1"
    assert dbgfile.format_value(b"\x08\x00") == "8 ($0008)"
    assert dbgfile.format_value(b"\x03\x00\x00\x00") == "03 00 00 00 (as a long: 3)"
    assert dbgfile.format_value(b"HI\x00") == '48 49 00  "HI."'
    assert dbgfile.format_value(bytes(20)).count("00") == 16
    assert dbgfile.format_value(b"") == ""


C_SRC = """\
unsigned char counter;
int total = 5;

static void bump(unsigned char n)
{
    counter += n;
    total = total + n;
}

int main(void)
{
    unsigned char i;
    for (i = 0; i < 3; ++i) {
        bump(i);
    }
    return 0;
}
"""


@pytest.mark.skipif(shutil.which("cl65") is None, reason="cc65 is not installed")
def test_the_real_debug_file(tmp_path: Path) -> None:
    src = tmp_path / "main.c"
    src.write_text(C_SRC)
    out = tmp_path / "out"
    out.mkdir()
    # cl65 writes its temporary main.s next to main.c: fine in this throwaway folder
    subprocess.run(
        [shutil.which("cl65") or "cl65", "-t", "c64", "-g", "-Wl", f"--dbgfile,{out / 'm.dbg'}",
         "-o", str(out / "m.prg"), str(src)],
        check=True, capture_output=True, cwd=tmp_path, timeout=60, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    info = dbgfile.read(out / "m.dbg", tmp_path)
    main_c = dbgfile.norm(tmp_path, "main.c")
    lines = {line for path, line in info.c_lines if path == main_c}
    assert {6, 7, 13, 14} <= lines
    assert {f.name for f in info.functions} == {"bump", "main"}
    assert {v.name: v.size for v in info.variables} == {"counter": 1, "total": 2}
    smap = info.source_map()
    assert smap.nearest_line(smap.address[(main_c, 14)]) == (main_c, 14)


def test_ids_with_non_ascii_digits() -> None:
    """``"²".isdigit()`` is true and ``int("²")`` raises: such an id is skipped."""
    assert dbgfile._ids("1+²+3") == [1, 3]
    assert dbgfile._ids("٣") == []
