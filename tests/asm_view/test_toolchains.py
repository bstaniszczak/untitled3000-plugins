"""Commands, assembly parsing and compiler messages (no compiler runs here)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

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
    gcc = str(tmp_path / "esp" / "bin" / "xtensa-esp32-elf-gcc")  # absolute on Windows too
    entry = tc.DbEntry(gcc, tmp_path, ["-DX=1", "-I", "/inc"])
    # the database's compiler runs only when PATH resolves its name to the same file
    which = {**WHICH, "xtensa-esp32-elf-gcc": gcc}
    p = tc.plan("c", src, tc.Options(intel=True), which=which, db_entry=entry)
    assert isinstance(p, tc.Plan) and p.argv[0] == gcc and not p.hint
    assert "-DX=1" in p.argv and "-masm=intel" not in p.argv  # not an x86 target
    p = tc.plan("c", src, tc.Options(), which=WHICH, db_entry=entry)  # not on PATH
    assert isinstance(p, tc.Plan) and p.argv[0] == "/usr/bin/clang" and "-DX=1" in p.argv
    assert "xtensa-esp32-elf-gcc, which is not run" in p.hint and "asm_view.cc" in p.hint
    # the user's setting wins over the database; a missing one is reported, not skipped
    p = tc.plan("c", src, tc.Options(cc="gcc"), which=which, db_entry=entry)
    assert isinstance(p, tc.Plan) and p.argv[0] == "/usr/bin/gcc"
    assert tc.plan("c", src, tc.Options(cc="tcc"), which=WHICH) == (
        "tcc not found (setting asm_view.cc)"
    )


def test_trusted_compiler(tmp_path: Path) -> None:
    real = tmp_path / "bin" / "arm-none-eabi-gcc"
    real.parent.mkdir()
    real.write_text("")
    link = tmp_path / "toolchain" / "arm-none-eabi-gcc"
    link.parent.mkdir()
    linked = True
    try:
        link.symlink_to(real)
    except OSError:  # Windows without the right to make links
        link, linked = real, False
    which = {"arm-none-eabi-gcc": str(real), "gcc": "/usr/bin/gcc", "cc": "/usr/bin/cc"}

    def trusted(compiler: str) -> str | None:
        return tc.trusted_compiler(tc.DbEntry(compiler, tmp_path, []), which)

    assert trusted(str(real)) == str(real)
    assert trusted(str(link)) == str(real)  # the same file through a link
    assert trusted("arm-none-eabi-gcc") == str(real)  # a bare name: PATH decides
    if linked:  # the relative path below exists only through the link
        assert trusted("toolchain/arm-none-eabi-gcc") == str(real)  # relative to "directory"
    assert trusted("./evil.sh") is None and trusted("/abs/evil") is None  # not a compiler
    assert trusted("/tmp/repo/gcc") is None  # a compiler name, but not the one on PATH
    assert trusted("./gcc") is None
    assert trusted("xtensa-esp32-elf-gcc") is None  # not on PATH
    assert tc.compiler_name("C:\\esp\\bin\\Xtensa-ESP32-elf-GCC.EXE") == "Xtensa-ESP32-elf-GCC"
    known = ("gcc", "g++", "cc", "c++", "clang", "clang++", "gcc-13", "clang++-17.0",
             "xtensa-esp32-elf-gcc", "arm-none-eabi-g++", "x86_64-w64-mingw32-gcc")  # fmt: skip
    for name in known:
        assert tc.KNOWN_COMPILER.match(name), name
    for name in ("evil.sh", "sh", "python3", "cl", "gcc-ar", "clang-tidy", "ccache"):
        assert not tc.KNOWN_COMPILER.match(name), name


def test_flags_allow_list(tmp_path: Path) -> None:
    args = [
        "-Iinc", "-I", "/abs", "-isystem", "sys", "-iquote", "q", "-isystem/s2", "-DA=1", "-D",
        "B", "-UC", "-std=c++20", "-target", "armv7-none-eabi", "--target=riscv32",
        "-mcpu=esp32", "-mlongcalls", "-fno-exceptions", "-fvisibility=hidden",
        "-fno-builtin-memcpy", "--sysroot=sr",
        # dropped: output / mode / debug / optimisation / warnings / the file
        "-o", "a.o", "-c", "-S", "-E", "-g", "-O3", "-Wall", "-MD", "-MF", "a.d", "../a.c",
        # dropped: code loading and file writing
        "-fplugin=/x/evil.so", "-fplugin-arg-evil-x=1", "-Xclang", "-load", "-Xclang", "e.so",
        "-wrapper", "/bin/sh", "-B/evil", "-B", "/evil", "-specs=evil.specs", "@args.rsp",
        "-Xpreprocessor", "-x", "-Xassembler", "--defsym", "-save-temps", "-save-temps=obj",
        "-fdump-tree-all", "-fdump-rtl-expand", "-mllvm", "-info-output-file=/x",
        "-include", "evil.h", "-fprofile-generate", "-flto", "-ftime-trace", "--gcc-toolchain=/x",
    ]  # fmt: skip
    # tmp_path / "/abs": "/abs" on POSIX, the drive's \\abs on Windows (not absolute there)
    assert tc.safe_flags(args, tmp_path) == [
        f"-I{tmp_path / 'inc'}", f"-I{tmp_path / '/abs'}", "-isystem",
        str(tmp_path / "sys"), "-iquote", str(tmp_path / "q"), "-isystem", str(tmp_path / "/s2"),
        "-DA=1", "-DB", "-UC",
        "-std=c++20", "--target=armv7-none-eabi", "--target=riscv32", "-mcpu=esp32",
        "-mlongcalls", "-fno-exceptions", "-fvisibility=hidden", "-fno-builtin-memcpy",
        f"--sysroot={tmp_path / 'sr'}",
    ]  # fmt: skip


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
    entry = tc.entry_for(db, src)
    assert entry is not None and entry.compiler == "/usr/bin/cc"
    assert entry.directory == tmp_path / "build"
    build = tmp_path / "build"
    assert entry.flags == ["-DDEBUG", f"-I{build / 'inc'}", "-isystem", str(build / "/sys")]
    assert tc.entry_for(db, tmp_path / "nope.c") is None
    assert tc.find_compile_commands(tmp_path / "x" / "y.c", tmp_path / "x") is None


def test_compile_commands_read_once_and_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "a.c"
    db = tmp_path / "compile_commands.json"
    db.write_text(json.dumps([{"directory": str(tmp_path), "file": "a.c",
                               "arguments": ["cc", "-DONE", "a.c"]}]))  # fmt: skip
    reads: list[Path] = []
    real = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        reads.append(self)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    for _ in range(3):
        entry = tc.entry_for(db, src)
        assert entry is not None and entry.flags == ["-DONE"]
    assert reads == [db]  # unchanged: parsed once
    db.write_text(json.dumps([{"directory": str(tmp_path), "file": "a.c",
                               "arguments": ["cc", "-DTWO=2", "a.c"]}]))  # fmt: skip
    os.utime(db, ns=(1_000_000_000, 1_000_000_000))  # NTFS: 100 ns steps
    entry = tc.entry_for(db, src)
    assert entry is not None and entry.flags == ["-DTWO=2"] and len(reads) == 2
    monkeypatch.setattr(tc, "MAX_DB", 10)
    os.utime(db, ns=(2_000_000_000, 2_000_000_000))
    assert tc.entry_for(db, src) is None  # too large: not read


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


def test_m_flags_are_a_fixed_list() -> None:
    kept = [
        "-m32", "-m64", "-mx32", "-msse4.2", "-mno-sse4.2", "-mavx2", "-mno-avx", "-mavx512f",
        "-mavx512vl", "-mno-avx512bw", "-mamx-tile", "-mfma", "-mbmi2", "-mpopcnt", "-mno-red-zone",
        "-march=armv7e-m", "-mcpu=cortex-m4", "-mtune=generic", "-mfpu=fpv4-sp-d16",
        "-mfloat-abi=hard", "-mthumb", "-marm", "-mabi=ilp32", "-march=rv32imc_zicsr",
        "-mcmodel=medlow", "-mno-relax", "-mlongcalls", "-mtext-section-literals",
        "-mcpu=esp32", "-mfix-esp32-psram-cache-issue", "-mfix-esp32-psram-cache-strategy=memw",
        "-mstrict-align", "-mno-unaligned-access", "-march=native", "-mbranch-protection=standard",
    ]  # fmt: skip
    dropped = [
        "-m", "-mllvm", "-masm=att", "-mno-", "-mno-32", "-mno-64", "-mno-llvm", "-mno-march",
        "-mno-arch=x", "-mfoo", "-mno-foo", "-mno-no-sse", "-mavx512f=1", "-march=", "-march",
        "-mcpu=a b", "-mcpu=$(x)", "-mrecord-mcount", "-mfentry", "-mstack-protector-guard",
        "-mavx512/../x", "-mamx-", "-mlongcalls=1", "-mthumb=1",
    ]  # fmt: skip
    for a in kept:
        assert tc.safe_m_flag(a), a
    for a in dropped:
        assert not tc.safe_m_flag(a), a
    assert tc.safe_flags([*kept, *dropped], Path("/p")) == kept


def test_flags_that_pass_their_argument_on_drop_it() -> None:
    args = ["-mllvm", "-mavx2", "-Xclang", "-msse4.2", "-Xassembler", "-march=x",
            "-Xlinker", "-DX", "-Xpreprocessor", "-Iinc", "-mfma"]  # fmt: skip
    assert tc.safe_flags(args, Path("/p")) == ["-mfma"]


def exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_find_program_never_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "project"
    exe(here / "clang")
    exe(here / "clang.exe")
    good = exe(tmp_path / "bin" / "clang")
    monkeypatch.chdir(here)
    # "", "." and relative entries would mean the current folder (the project)
    path = os.pathsep.join(["", ".", "project", str(tmp_path / "bin")])
    assert tc.find_program("clang", path=path, windows=False) == str(good)
    assert tc.find_program("clang", path=os.pathsep.join(["", "."]), windows=False) is None
    assert tc.find_program("./clang", path=path, windows=False) is None  # relative: never
    assert tc.find_program("project/clang", path=path, windows=False) is None
    assert tc.find_program(str(good), path="", windows=False) == str(good)
    assert tc.find_program(str(tmp_path / "bin" / "nope"), path="", windows=False) is None
    assert tc.find_program("", path=path) is None
    (tmp_path / "bin" / "noexec").write_text("", encoding="utf-8")
    if os.name != "nt":
        assert tc.find_program("noexec", path=path, windows=False) is None


def test_find_program_windows_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe(tmp_path / "cwd" / "gcc.exe")
    monkeypatch.chdir(tmp_path / "cwd")
    bin_ = tmp_path / "bin"
    exe(bin_ / "gcc.exe")
    exe(bin_ / "wrap.bat")
    exe(bin_ / "wrap.cmd")
    exe(bin_ / "old.com")
    path = os.pathsep.join(["", ".", f'"{bin_}"'])  # Windows PATH entries may be quoted
    assert tc.find_program("gcc", path=path, windows=True) == str(bin_ / "gcc.exe")
    assert tc.find_program("gcc.exe", path=path, windows=True) == str(bin_ / "gcc.exe")
    assert tc.find_program("old", path=path, windows=True) == str(bin_ / "old.com")
    assert tc.find_program("wrap", path=path, windows=True) is None  # .bat / .cmd: never
    assert tc.find_program("wrap.cmd", path=path, windows=True) is None
    assert tc.find_program(str(bin_ / "wrap.bat"), path="", windows=True) is None
    assert tc.find_program(str(bin_ / "gcc"), path="", windows=True) == str(bin_ / "gcc.exe")
    assert tc.find_program("sub\\gcc", path=path, windows=True) is None  # relative


def test_flag_values_never_start_with_at(tmp_path: Path) -> None:
    """GCC / clang expand "@file" anywhere in argv, so a separate value after -D / -U /
    -target (or a relative -I made of "@x") must not get through."""
    for args in (["-D", "@x"], ["-U", "@x"], ["-target", "@x"], ["-I", "@x"], ["-I@x"],
                 ["-isystem", "@x"], ["--sysroot", "@x"], ["-D", "-x"]):  # fmt: skip
        assert tc.safe_flags(args, Path(".")) == [], args
    # a relative "directory" becomes absolute: "-I@x" cannot be built from "." + "@x"
    out = tc.safe_flags(["-Iinc", "-I", "sub/x"], Path("."))
    assert all(os.path.isabs(a[2:]) for a in out)
    assert tc.safe_flags(["-D", "A=1", "-U", "B", "-target", "arm-none"], tmp_path) == [
        "-DA=1", "-UB", "--target=arm-none",
    ]  # fmt: skip


def test_depth_and_step_flags_are_dropped(tmp_path: Path) -> None:
    args = ["-ftemplate-depth=99999", "-fconstexpr-depth=99999", "-fconstexpr-steps=999999999"]
    assert tc.safe_flags(args, tmp_path) == []


def test_plan_refuses_an_at_argument(tmp_path: Path) -> None:
    ok = tc.plan("c", tmp_path / "a.c", tc.Options(), which=WHICH)
    assert isinstance(ok, tc.Plan)
    entry = tc.DbEntry("gcc", tmp_path, ["@evil.rsp"])  # never made by safe_flags: the guard
    msg = tc.plan("c", tmp_path / "a.c", tc.Options(), which=WHICH, db_entry=entry)
    assert isinstance(msg, str) and "starts with @" in msg
    msg = tc.plan("c", tmp_path / "a.c", tc.Options(extra=["@x"]), which=WHICH)
    assert isinstance(msg, str) and "starts with @" in msg


def test_database_search_stops_at_the_project(tmp_path: Path) -> None:
    (tmp_path / "compile_commands.json").write_text("[]")
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    src = proj / "src" / "a.c"
    src.write_text("")
    assert tc.find_compile_commands(src, proj) is None  # the one above the project is not used
    assert tc.find_compile_commands(src, None) is None  # no project: the file's folder only
    (proj / "src" / "build").mkdir()
    (proj / "src" / "build" / "compile_commands.json").write_text("[]")
    assert tc.find_compile_commands(src, None) == proj / "src" / "build" / "compile_commands.json"
    (proj / "compile_commands.json").write_text("[]")
    other = tmp_path / "x" / "b.c"
    other.parent.mkdir()
    other.write_text("")
    assert tc.find_compile_commands(other, proj) is None  # outside the project


def test_oversized_database_is_not_read(tmp_path: Path, monkeypatch: Any) -> None:
    assert tc.MAX_DB == 16 * 1024 * 1024
    db = tmp_path / "compile_commands.json"
    db.write_text("[]" + " " * 100)
    monkeypatch.setattr(tc, "MAX_DB", 50)
    assert tc.entry_for(db, tmp_path / "a.c") is None
