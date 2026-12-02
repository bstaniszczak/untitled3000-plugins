"""The 6502 code pane's worker side: cc65's assembly read into rows with their C lines,
cycles and bytes per instruction, sums per C line and function, cc65's runtime routines,
the command line, and a compile that is cancelled, times out or fails (a stand-in cc65)."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

from c64_asm import cgen

# cc65 2.18's output for a small file (trimmed): two functions, a loop, a header's line
GEN = """\
\t.fopt\t\tcompiler,"cc65 v 2.18 - N/A"
\t.importzp\tsp, sreg, regsave, regbank
\t.importzp\ttmp1, tmp2, tmp3, tmp4, ptr1, ptr2, ptr3, ptr4
\t.macpack\tlongbranch
\t.dbg\t\tfile, "/tmp/x/t.c", 274, 1796195864
\t.import\t\t_cputs
\t.export\t\t_main

.segment\t"RODATA"

L0019:
\t.byte\t$48,$49,$00

.segment\t"BSS"

_n:
\t.res\t1,$00

; ---------------------------------------------------------------
.segment\t"CODE"

.proc\t_add: near

\t.dbg\tfunc, "add", "00", extern, "_add"

.segment\t"CODE"

\t.dbg\tline, "/tmp/x/t.c", 5
\tjsr     pushax
\tldy     #$02
\tadc     (sp),y
\tjmp     incsp4
\t.dbg\tline

.endproc

.proc\t_main: near

.segment\t"CODE"

\t.dbg\tline, "/tmp/x/t.c", 10
\tjsr     decsp1
\tlda     #$00
\ttay
L001E:\tsta     (sp),y
\tcmp     #$0A
\tbcs     L001F
\t.dbg\tline, "/tmp/x/t.c", 11
\tlda     (sp),y
\tsta     $D020
\tlda     tmp1
\t.dbg\tline, "/usr/share/cc65/include/c64.h", 99
\tnop
\t.dbg\tline, "/tmp/x/t.c", 10
\tjmp     L001E
\t.dbg\tline, "/tmp/x/t.c", 14
L001F:\tlda     _n
\tjne     L0020
\tjsr     _cputs
L0020:\tjmp     incsp1
\t.dbg\tline

.endproc
"""


def listing() -> cgen.Listing:
    return cgen.parse_generated(GEN, "/tmp/x/t.c")


def test_rows_know_their_c_lines() -> None:
    rows = listing().rows
    shown = [(r.kind, r.text, r.line) for r in rows]
    assert shown[:6] == [
        ("seg", "RODATA", None), ("label", "L0019:", None), ("data", ".byte $48,$49,$00", None),
        ("seg", "BSS", None), ("label", "_n:", None), ("data", ".res 1,$00", None),
    ]  # fmt: skip
    assert shown[6:9] == [("func", "add", None), ("src", "", 5), ("ins", "jsr pushax", 5)]
    main = [s for s in shown if s[0] in ("src", "func")][2:]
    # a C line's header comes again when its code comes back (the loop's line 10)
    assert [s[2] for s in main] == [None, 10, 11, 10, 14]
    nop = next(r for r in rows if r.text == "nop")
    assert nop.line is None  # a header's line (c64.h): not the file's
    label = next(r for r in rows if r.text == "L001E:")
    assert label.kind == "label" and label.line == 10


def test_cycles_bytes_and_sums() -> None:
    lst = listing()
    by_text = {r.text: r for r in lst.rows if r.kind == "ins"}
    assert cgen.cycles_text(by_text["jsr pushax"].cost) == "6"  # type: ignore[arg-type]
    page = by_text["lda (sp),y"]
    assert page.cost is not None and cgen.cycles_text(page.cost) == "5+"
    assert page.cost == cgen.Sum(5, 6, 2, 2, 1)
    branch = by_text["bcs L001F"]
    assert branch.cost == cgen.Sum(2, 4, 2, 2, 1) and "taken" in branch.note
    assert by_text["lda tmp1"].cost == cgen.Sum(3, 3, 2, 2, 1)  # .importzp: zero page
    assert by_text["sta $D020"].cost == cgen.Sum(4, 4, 3, 3, 1)
    long = by_text["jne L0020"]
    assert long.cost == cgen.Sum(2, 5, 2, 5, 1) and "long branch" in long.note
    # line 11: lda (sp),y 5-6, sta $D020 4, lda tmp1 3
    assert lst.lines[11] == cgen.Sum(12, 13, 7, 7, 3)
    assert lst.lines[11].text() == "12-13 cycles · 7 bytes"
    # line 10 in two pieces: jsr 6, lda 2, tay 2, sta (sp),y 6, cmp 2, bcs 2-4, jmp 3
    assert lst.lines[10] == cgen.Sum(23, 25, 15, 15, 7)
    assert lst.lines[14].text() == "15-18 cycles · 11-14 bytes"  # lda, jne, jsr, jmp
    add, main = lst.functions
    assert (add.name, add.total) == ("add", cgen.Sum(6 + 2 + 5 + 3, 6 + 2 + 6 + 3, 10, 10, 4))
    assert main.name == "main" and lst.rows[main.row].kind == "func"
    assert main.total.count == 7 + 3 + 1 + 4  # the header's nop counts for the function


def test_runtime_routines() -> None:
    rows = {r.text: r for r in listing().rows if r.kind == "ins"}
    assert rows["jsr pushax"].runtime == "pushax"
    assert rows["jmp incsp4"].runtime == "incsp4"
    assert rows["jsr _cputs"].runtime is None  # a C function
    assert rows["jmp L001E"].runtime is None  # a label of the file
    tip = cgen.tooltip(rows["jsr pushax"])
    assert tip.startswith("jsr pushax: 6 cycles, 3 bytes")
    assert "runtime routine pushax: pushes the int in A / X" in tip and "not counted" in tip
    assert "jumps to cc65's runtime routine incsp4" in cgen.tooltip(rows["jmp incsp4"])
    assert "5-6 cycles" in cgen.tooltip(rows["lda (sp),y"])


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("pushax", "pushes the int in A / X"),
        ("incsp2", "drops 2 byte(s)"),
        ("decsp4", "reserves 4 byte(s)"),
        ("booleq", "0 or 1 in A / X (eq)"),
        ("tosmulax", "multiplies"),
        ("mulax10", "by 10"),
        ("aslax3", "left by 3"),
        ("incsp9", None),
        ("somethingelse", None),
    ],
)
def test_runtime_help(name: str, want: str | None) -> None:
    got = cgen.runtime_help(name)
    assert (got is None) if want is None else (got is not None and want in got)


def test_rows_are_capped() -> None:
    lst = cgen.parse_generated(GEN, "/tmp/x/t.c", max_rows=10)
    assert len(lst.rows) == 10 and lst.truncated


def test_same_file() -> None:
    assert cgen.same_file("/tmp/x/t.c", "/tmp/x/t.c")
    assert cgen.same_file("C:\\\\tmp\\\\t.c", "C:\\tmp\\t.c") or sys.platform != "win32"
    assert not cgen.same_file("/tmp/x/u.c", "/tmp/x/t.c")


def test_same_file_takes_a_raw_windows_path() -> None:
    """cc65 writes the file name of ``.dbg line`` as it was given, a Windows path's
    backslashes single: compared as it is first, then unescaped."""
    temp = r"C:\Users\x\AppData\Local\Temp\c64-cview-abc\main.c"
    assert cgen.same_file(temp, temp)  # raw, single backslashes
    assert cgen.same_file(temp.replace("\\", "\\\\"), temp)  # escaped
    assert cgen.dbg_names(temp) == [temp, temp.replace("\\", "")]
    assert cgen.dbg_names("/tmp/x/t.c") == ["/tmp/x/t.c"]
    assert not cgen.same_file(r"C:\Users\x\other.c", temp)
    unc = r"\\server\share\main.c"  # a raw UNC path: its leading \\ is not an escape
    assert cgen.same_file(unc, unc)


def test_c_lines_with_a_raw_windows_path() -> None:
    temp = r"C:\Users\x\AppData\Local\Temp\c64-cview-abc\main.c"
    text = GEN.replace('"/tmp/x/t.c"', '"' + temp + '"')
    assert text != GEN
    want = cgen.parse_generated(GEN, "/tmp/x/t.c")
    got = cgen.parse_generated(text, temp)
    assert [(r.kind, r.text, r.line) for r in got.rows] == [
        (r.kind, r.text, r.line) for r in want.rows
    ]
    assert got.lines and got.lines.keys() == want.lines.keys()


def test_a_labelled_long_branch_has_one_label_row() -> None:
    text = (
        '\t.dbg\tline, "/tmp/x/t.c", 3\n.segment\t"CODE"\n.proc\t_f: near\n'
        "L0003:\tjeq     L0004\n\tlda     #$01\nL0004:\trts\n.endproc\n"
    )
    rows = [(r.kind, r.text) for r in cgen.parse_generated(text, "/tmp/x/t.c").rows]
    assert rows.count(("label", "L0003:")) == 1
    assert ("ins", "jeq L0004") in rows


def test_optimisation_and_command_line(tmp_path: Path) -> None:
    assert cgen.optimize_args("none") == [] and cgen.optimize_args("-Oirs") == ["-Oirs"]
    assert cgen.optimize_args("-O3") is None and cgen.optimize_args("; rm") is None
    argv = cgen.compile_argv("/x/cc65", "-Oi", [tmp_path, tmp_path / "inc"], ["-DX"],
                             tmp_path / "o.s", tmp_path / "t.c")  # fmt: skip
    assert argv == ["/x/cc65", "-t", "c64", "-Oi", "-g", "--include-dir", str(tmp_path),
                    "--include-dir", str(tmp_path / "inc"), "-DX", "-o", str(tmp_path / "o.s"),
                    str(tmp_path / "t.c")]  # fmt: skip
    assert isinstance(cgen.compile_argv("/x/cc65", "-O9", [], [], tmp_path, tmp_path), str)


# -- a stand-in cc65 ------------------------------------------------------------------------------
FAKE_CC65 = """\
import sys, time, pathlib
args = sys.argv[1:]
src = pathlib.Path(args[-1])
out = pathlib.Path(args[args.index("-o") + 1])
text = src.read_text()
if "SLEEP" in text:
    time.sleep(30)
if "BAD" in text:
    sys.stderr.write(f"{src}(2): Error: Undefined symbol: 'BAD'\\n")
    sys.exit(1)
if "WARN" in text:
    sys.stderr.write(f"{src}(1): Warning: something\\n")
name = str(src).replace("\\\\", "\\\\\\\\")
out.write_text('\\t.dbg\\tline, "' + name + '", 1\\n\\tlda #1\\n\\trts\\n')
"""


def fake_cc65(tmp_path: Path) -> list[str]:
    script = tmp_path / "fakecc65.py"
    script.write_text(FAKE_CC65)
    return [sys.executable, str(script)]


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """cc65 is the stand-in script (run by this Python)."""
    argv = fake_cc65(tmp_path)
    real = cgen.compile_argv

    def argv_of(cc65: str, *a: object) -> list[str] | str:
        got = real(cc65, *a)  # type: ignore[arg-type]
        return got if isinstance(got, str) else [*argv, *got[1:]]

    monkeypatch.setattr(cgen, "compile_argv", argv_of)


def compile_with(
    tmp_path: Path, text: str, job: cgen.Job | None = None, timeout: float = cgen.TIMEOUT
) -> cgen.Result:
    return cgen.compile_text("cc65", text, "my game.c", opt="-O", include_dirs=[], extra=[],
                             cwd=tmp_path, job=job or cgen.Job(), timeout=timeout)  # fmt: skip


@pytest.mark.usefixtures("stand_in")
def test_compile_reads_the_assembly(tmp_path: Path) -> None:
    r = compile_with(tmp_path, "int x;\n")
    assert r.error is None and r.listing is not None
    assert [(x.text, x.line) for x in r.listing.rows] == [("lda #1", 1), ("rts", 1)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fakecc65.py"]  # nothing written


@pytest.mark.usefixtures("stand_in")
def test_compile_errors_name_the_file(tmp_path: Path) -> None:
    r = compile_with(tmp_path, "BAD\n")
    assert r.listing is None and r.error == "my game.c(2): Error: Undefined symbol: 'BAD'"
    r = compile_with(tmp_path, "WARN\n")
    assert r.listing is not None and r.messages == "my game.c(1): Warning: something"


@pytest.mark.usefixtures("stand_in")
def test_compile_times_out(tmp_path: Path) -> None:
    started = time.monotonic()
    r = compile_with(tmp_path, "SLEEP\n", timeout=0.5)
    assert r.error is not None and "longer than" in r.error
    assert time.monotonic() - started < 15


@pytest.mark.usefixtures("stand_in")
def test_a_cancelled_compile_is_killed(tmp_path: Path) -> None:
    job = cgen.Job()
    threading.Timer(0.5, job.cancel).start()
    started = time.monotonic()
    r = compile_with(tmp_path, "SLEEP\n", job=job)
    assert r.cancelled and time.monotonic() - started < 15
    assert compile_with(tmp_path, "int x;\n", job=job).cancelled  # nothing starts after


def test_a_huge_buffer_is_not_compiled(tmp_path: Path) -> None:
    r = cgen.compile_text("cc65", "x" * (cgen.MAX_SOURCE + 1), "t.c", opt="-O",
                          include_dirs=[], extra=[], cwd=None, job=cgen.Job())  # fmt: skip
    assert r.error is not None and "over" in r.error
