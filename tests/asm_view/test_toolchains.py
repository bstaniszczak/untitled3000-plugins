"""Commands, assembly parsing and compiler messages (no compiler runs here)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asm_view import toolchains as tc

WHICH = {"clang": "/usr/bin/clang", "clang++": "/usr/bin/clang++", "gcc": "/usr/bin/gcc",
         "rustc": "/bin/rustc", "go": "/bin/go"}  # fmt: skip

GCC_X86 = """\
\t.file\t"<stdin>"
\t.text
.Ltext0:
\t.file 0 "/home/u/proj" "<stdin>"
\t.globl\tadd
\t.type\tadd, @function
add:
.LFB0:
\t.file 1 "<stdin>"
\t.loc 1 1 21
\t.cfi_startproc
\t.loc 1 1 29
\tleal\t(%rdi,%rsi), %eax\t# tmp
\t.loc 1 1 34
\tret
\t.cfi_endproc
.LFE0:
\t.section\t.rodata.str1.1,"aMS",@progbits,1
.LC0:
\t.string\t"hi"
\t.section\t.text.startup,"ax",@progbits
main:
\t.file 2 "/usr/include/stdio.h"
\t.loc 2 10 1
\tcall\tputs
\t.loc 1 5 1
.L3:
\tjmp\t.L3
\t.section\t.debug_info,"",@progbits
.Ldebug_info0:
\t.long\t0x84
"""

CLANG_MACHO = """\
\t.section\t__TEXT,__text,regular,pure_instructions
\t.globl\t__ZN1a1fEi                     ; -- Begin function
a::f(int):                              ; @_ZN1a1fEi
Lfunc_begin0:
\t.file\t0 "/p" "-" md5 0x1
\t.file\t1 "<stdin>" md5 0x1
; %bb.0:
\t;DEBUG_VALUE: f:x <- $w0
\t.loc\t1 1 30 prologue_end              ; <stdin>:1:30
\tadd\tw0, w0, w0, lsl #1
Ltmp0:
\t.loc\t1 0 30 is_stmt 0
\tret
LBB0_2:
Lloh0:
\tadrp\tx0, l_.str@PAGE
\t.section\t__TEXT,__cstring,cstring_literals
l_.str:
\t.asciz\t"x"
"""


def test_gcc_x86() -> None:
    rows = tc.parse_gas(GCC_X86, {"<stdin>"})
    assert rows == [
        tc.Row("add:", None, "label"),
        tc.Row("leal (%rdi,%rsi), %eax", 1),
        tc.Row("ret", 1),
        tc.Row("main:", None, "label"),
        tc.Row("call puts", None),  # inlined from a header
        tc.Row(".L3:", None, "label"),
        tc.Row("jmp .L3", 5),
    ]


def test_clang_macho_demangled() -> None:
    rows = tc.parse_gas(CLANG_MACHO, {"<stdin>", "-"})
    assert rows == [
        tc.Row("a::f(int):", None, "label"),
        tc.Row("add w0, w0, w0, lsl #1", 1),
        tc.Row("ret", None),  # line 0: no line
        tc.Row("LBB0_2:", None, "label"),
        tc.Row("adrp x0, l_.str@PAGE", None),
    ]


GO = """\
# command-line-arguments
main.add STEXT nosplit size=4 args=0x10 locals=0x0 funcid=0x0 align=0x0
\t0x0000 00000 (/tmp/asm_view_x/main.go:3)\tTEXT\tmain.add(SB), NOSPLIT|NOFRAME|ABIInternal, $0-16
\t0x0000 00000 (/tmp/asm_view_x/main.go:3)\tFUNCDATA\t$0, gclocals·g2BeySu+wFnoycgXfElmcg==(SB)
\t0x0000 00000 (/tmp/asm_view_x/main.go:4)\tADDQ\tBX, AX
\t0x0003 00003 (/tmp/asm_view_x/main.go:4)\tRET
\t0x0000 48 01 d8 c3                                      H...
main..stmp_0 SRODATA static size=2
\t0x0000 68 69                                            hi
\t0x0000 00000 (/usr/lib/go/src/fmt/print.go:9)\tCALL\tx
"""


def test_go_listing() -> None:
    assert tc.parse_go(GO, "main.go") == [
        tc.Row("main.add:", None, "label"),
        tc.Row("TEXT main.add(SB), NOSPLIT|NOFRAME|ABIInternal, $0-16", 3),
        tc.Row("ADDQ BX, AX", 4),
        tc.Row("RET", 4),
    ]


def test_plan_c_and_cpp(tmp_path: Path) -> None:
    src = tmp_path / "a.c"
    p = tc.plan("c", src, tc.Options(opt="-O1", intel=False), which=WHICH)
    assert isinstance(p, tc.Plan) and p.stdin and p.cwd == str(tmp_path)
    assert p.argv[:3] == ["/usr/bin/clang", "-x", "c"] and p.argv[-1] == "-"
    assert "-O1" in p.argv and "-S" in p.argv and ["-I", str(tmp_path)] == p.argv[3:5]
    assert p.label.startswith("clang -O1")
    p = tc.plan("cpp", src, tc.Options(cxx="g++"), which={"g++": "/usr/bin/g++"})
    assert isinstance(p, tc.Plan) and p.argv[:3] == ["/usr/bin/g++", "-x", "c++"]
    assert tc.plan("c", src, tc.Options(), which={}) == "no C compiler found (setting asm_view.cc)"
    entry = ("/opt/esp/xtensa-esp32-elf-gcc", ["-DX=1", "-I/inc"])
    p = tc.plan("c", src, tc.Options(intel=True), which=WHICH, db_entry=entry)
    assert isinstance(p, tc.Plan) and p.argv[0] == "/opt/esp/xtensa-esp32-elf-gcc"
    assert "-DX=1" in p.argv and "-masm=intel" not in p.argv  # not an x86 target


def test_plan_rust_and_go(tmp_path: Path) -> None:
    p = tc.plan("rust", tmp_path / "lib.rs", tc.Options(opt="-Os", intel=False), which=WHICH)
    assert isinstance(p, tc.Plan) and not p.stdin and p.copy_as == "src.rs"
    assert "opt-level=s" in p.argv and "asm={tmp}/out.s" in p.argv and p.asm_file == "out.s"
    p = tc.plan("go", tmp_path / "m.go", tc.Options(opt="-O0"), which=WHICH)
    assert isinstance(p, tc.Plan) and "-gcflags=-S -N -l" in p.argv and p.output_on_stderr
    assert tc.plan("go", None, tc.Options(), which={}) == "go not found (setting asm_view.go)"


def test_lang_of() -> None:
    assert tc.lang_of(Path("x.CPP"), "cpp") == "cpp" and tc.lang_of(Path("a.rs"), "plain") == "rust"
    assert tc.lang_of(Path("a.h"), "cpp") is None and tc.lang_of(None, "cpp") == "cpp"


def test_compile_commands(tmp_path: Path) -> None:
    (tmp_path / "build").mkdir()
    (tmp_path / "src").mkdir()
    src = tmp_path / "src" / "a.c"
    src.write_text("int x;\n")
    db = tmp_path / "build" / "compile_commands.json"
    db.write_text(json.dumps([
        {"directory": str(tmp_path / "build"), "file": "../src/a.c",
         "command": "/usr/bin/cc -DDEBUG -Iinc -isystem /sys -O3 -g -o a.o -c ../src/a.c -MF a.d"},
        {"directory": str(tmp_path), "file": "other.c", "arguments": ["cc", "other.c"]},
    ]))  # fmt: skip
    assert tc.find_compile_commands(src, tmp_path) == db
    compiler, flags = tc.entry_for(db, src)  # type: ignore[misc]
    assert compiler == "/usr/bin/cc"
    assert flags == ["-DDEBUG", f"-I{tmp_path / 'build' / 'inc'}", "-isystem", "/sys"]
    assert tc.entry_for(db, tmp_path / "nope.c") is None
    assert tc.find_compile_commands(tmp_path / "x" / "y.c", tmp_path / "x") is None


@pytest.mark.parametrize(
    ("lang", "output", "want"),
    [
        ("c", "<stdin>:3:5: error: use of undeclared identifier 'y'\nother.h:1:1: error: x\n",
         [tc.Message(3, 5, "error", "use of undeclared identifier 'y'")]),
        ("cpp", "<stdin>:1:2: warning: unused [-Wunused]\n",
         [tc.Message(1, 2, "warning", "unused [-Wunused]")]),
        ("rust", "error[E0425]: cannot find value `y`\n --> /tmp/a/src.rs:2:5\n  |\n",
         [tc.Message(2, 5, "error", "cannot find value `y`")]),
        ("go", "# command-line-arguments\n/tmp/x/main.go:4:2: undefined: y\n",
         [tc.Message(4, 2, "error", "undefined: y")]),
    ],
)  # fmt: skip
def test_errors(lang: tc.Lang, output: str, want: list[tc.Message]) -> None:
    assert tc.parse_errors(lang, output, {"<stdin>", "src.rs", "main.go"}) == want


CLANG_MSVC = """\
\t.text
\t.def\tadd;
\t.scl\t2;
\t.endef
\t.globl\tadd                             # -- Begin function add
add:                                    # @add
.Lfunc_begin0:
\t.cv_func_id 0
\t.cv_file\t1 "C:\\\\work\\\\<stdin>" "3262FFEE0DBAA3FFFB6F87A5809EA831" 1
\t.cv_loc\t0 1 2 0                         # <stdin>:2:0
\tlea\teax, [rcx + rdx]
\tret
.Ltmp0:
\t.section\t.debug$S,"dr"
\t.long\t4                               # Debug section magic
"""


def test_clang_codeview_on_windows() -> None:
    """clang's default on Windows (the MSVC target): CodeView line info, not DWARF .loc."""
    assert tc.parse_gas(CLANG_MSVC, {"<stdin>", "-"}) == [
        tc.Row("add:", None, "label"),
        tc.Row("lea eax, [rcx + rdx]", 2),
        tc.Row("ret", 2),
    ]
