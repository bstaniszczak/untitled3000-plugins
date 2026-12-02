"""C with cc65: finding the suite and its library folder, what a build compiles, the
command lines, the messages of cc65 / ca65 / ld65 and where they go, the files written on
request."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from c64_asm import assemblers as asm
from c64_asm import cc65


def exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def suite_folder(root: Path, *, windows: bool = False) -> Path:
    """A fake install: bin/ with the four programs, share/cc65/include/c64.h."""
    ext = ".exe" if windows else ""
    for name in ("cl65", "cc65", "ca65", "ld65"):
        exe(root / "bin" / f"{name}{ext}")
    (root / "share" / "cc65" / "include").mkdir(parents=True)
    (root / "share" / "cc65" / "include" / "c64.h").write_text("/* c64 */\n")
    return root


def test_find_suite_from_a_full_path(tmp_path: Path) -> None:
    root = suite_folder(tmp_path / "cc65")
    suite = cc65.find_suite(str(root / "bin" / "cl65"), windows=False)
    assert isinstance(suite, cc65.Suite)
    assert suite.cc65 == str(root / "bin" / "cc65") and suite.ld65 == str(root / "bin" / "ld65")
    assert suite.home == root / "share" / "cc65"


def test_find_suite_from_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = suite_folder(tmp_path / "cc65")
    monkeypatch.setenv("PATH", str(root / "bin"))
    suite = cc65.find_suite("cl65", windows=False)
    assert isinstance(suite, cc65.Suite) and suite.ca65 == str(root / "bin" / "ca65")


def test_find_suite_reports_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert "cl65 not found (setting c64_asm.cl65)" in str(cc65.find_suite("cl65", windows=False))
    exe(tmp_path / "cl65")
    assert "cc65 is not next to" in str(cc65.find_suite("cl65", windows=False))
    # a relative name with a folder is never run (it would depend on the current folder)
    assert "not found" in str(cc65.find_suite("bin/cl65", windows=False))


@pytest.mark.skipif(os.name != "nt", reason="Windows' .exe lookup")
def test_find_suite_windows(tmp_path: Path) -> None:  # pragma: no cover - Windows CI
    root = suite_folder(tmp_path / "cc65", windows=True)
    suite = cc65.find_suite(str(root / "bin" / "cl65.exe"))
    assert isinstance(suite, cc65.Suite) and suite.cc65.endswith("cc65.exe")


def test_library_home(tmp_path: Path) -> None:
    root = suite_folder(tmp_path / "brew")
    cl65 = str(root / "bin" / "cl65")
    assert cc65.library_home(cl65, {}) == root / "share" / "cc65"
    # CC65_HOME wins when it is a library folder
    other = tmp_path / "home"
    (other / "include").mkdir(parents=True)
    (other / "include" / "c64.h").write_text("")
    assert cc65.library_home(cl65, {"CC65_HOME": str(other)}) == other
    assert cc65.library_home(cl65, {"CC65_HOME": "relative"}) == root / "share" / "cc65"
    # the Windows snapshot's layout: include\ next to bin\
    snap = tmp_path / "snapshot"
    exe(snap / "bin" / "cl65")
    (snap / "include").mkdir()
    (snap / "include" / "c64.h").write_text("")
    assert cc65.library_home(str(snap / "bin" / "cl65"), {}) == snap


def test_library_home_through_a_symbolic_link(tmp_path: Path) -> None:
    root = suite_folder(tmp_path / "Cellar" / "cc65" / "2.19")
    (tmp_path / "bin").mkdir()
    try:
        (tmp_path / "bin" / "cl65").symlink_to(root / "bin" / "cl65")
    except OSError:
        pytest.skip("no symbolic links here")
    assert cc65.library_home(str(tmp_path / "bin" / "cl65"), {}) == root / "share" / "cc65"


def test_looks_like_cc65() -> None:
    assert cc65.looks_like_cc65("#include <stdio.h>\n#include <c64.h>\nint main(void){}")
    assert cc65.looks_like_cc65('#  include "peekpoke.h"\n')
    assert cc65.looks_like_cc65("#ifdef __CC65__\n#endif\n")
    assert not cc65.looks_like_cc65("#include <conio.h>\n#include <stdio.h>\n")
    assert not cc65.looks_like_cc65("// #include <c64.h> mentioned in a comment line? no\n")


def test_sources_of_a_folder(tmp_path: Path) -> None:
    for name in ("main.c", "util.c", "fast.s", "util.s", "notes.txt", "game.h"):
        (tmp_path / name).write_text("")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "deeper.c").write_text("")
    found = cc65.sources_for(tmp_path / "util.c")
    assert not isinstance(found, str)
    sources, skipped = found
    assert [p.name for p in sources] == ["main.c", "util.c", "fast.s"]
    assert [p.name for p in skipped] == ["util.s"]  # cc65's output of util.c
    assert cc65.program_name(tmp_path / "util.c", sources) == "main"
    # from a header: the folder's program
    found = cc65.sources_for(tmp_path / "game.h")
    assert not isinstance(found, str) and len(found[0]) == 3


def test_a_loose_file_builds_alone(tmp_path: Path) -> None:
    (tmp_path / "demo.c").write_text("")
    found = cc65.sources_for(tmp_path / "demo.c")
    assert not isinstance(found, str)
    assert [p.name for p in found[0]] == ["demo.c"]
    assert cc65.program_name(tmp_path / "demo.c", found[0]) == "demo"
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "x.h").write_text("")
    assert "no .c file" in str(cc65.sources_for(tmp_path / "sub" / "x.h"))
    assert "cannot list" in str(cc65.sources_for(tmp_path / "nowhere" / "x.c"))


def test_too_many_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cc65, "MAX_SOURCES", 2)
    for i in range(3):
        (tmp_path / f"f{i}.c").write_text("")
    assert "over 2 .c / .s files" in str(cc65.sources_for(tmp_path / "f0.c"))


def make_suite(tmp_path: Path) -> cc65.Suite:
    home = tmp_path / "cc65home"
    return cc65.Suite("/x/cc65", "/x/ca65", "/x/ld65", home)


def test_plan(tmp_path: Path) -> None:
    src = tmp_path / "proj"
    src.mkdir()
    main, fast = src / "main.c", src / "fast.s"
    out = src / "build"
    suite = make_suite(tmp_path)
    settings = cc65.CSettings(optimize="-Oi", cc65_args=["-DX=1"], ld65_args=["-vm"])
    b = cc65.plan(main, [main, fast], suite, settings, out)
    assert isinstance(b, asm.Build) and b.kind == "cc65" and b.listing is None
    assert b.prg == out / "main.prg" and b.labels == out / "main.lbl"
    assert b.debug_info == out / "main.dbg" and b.source == main
    home = suite.home
    assert home is not None
    obj = out / "obj"
    assert b.steps[0] == ["/x/cc65", "-t", "c64", "-Oi", "-g", "--include-dir",
                          str(home / "include"), "-DX=1", "-o", str(obj / "main.c.s"),
                          str(main)]  # fmt: skip
    assert b.steps[1] == ["/x/ca65", "-t", "c64", "-g", "--include-dir", str(home / "asminc"),
                          "-o", str(obj / "main.c.o"), str(obj / "main.c.s")]  # fmt: skip
    assert b.steps[2][-3:] == ["-o", str(obj / "fast.s.o"), str(fast)]
    link = b.steps[3]
    # the install's configuration and library by their full paths: ld65 looks in its working
    # folder (the source's) first for ones given by name
    assert link[:3] == ["/x/ld65", "-C", str(home / "cfg" / "c64.cfg")]
    assert link[-1] == str(home / "lib" / "c64.lib") and "-t" not in link
    assert link[link.index("--dbgfile") + 1] == str(out / "main.dbg")
    assert link[link.index("-Ln") + 1] == str(out / "main.lbl")
    assert link[link.index("--lib-path") + 1] == str(home / "lib")
    assert "-vm" in link and str(obj / "main.c.o") in link and str(obj / "fast.s.o") in link
    assert b.argv == b.steps[0]


def test_plan_optimisation(tmp_path: Path) -> None:
    src = tmp_path / "a.c"
    suite = make_suite(tmp_path)
    b = cc65.plan(src, [src], suite, cc65.CSettings(optimize="none"), tmp_path / "b")
    assert isinstance(b, asm.Build) and not any(a.startswith("-O") for a in b.steps[0])
    b = cc65.plan(src, [src], suite, cc65.CSettings(optimize="-Oirs"), tmp_path / "b")
    assert isinstance(b, asm.Build) and "-Oirs" in b.steps[0]
    bad = cc65.plan(src, [src], suite, cc65.CSettings(optimize="-O; rm"), tmp_path / "b")
    assert isinstance(bad, str) and "c64_asm.cc65_optimize" in bad


def test_plan_with_the_users_own_linker_configuration(tmp_path: Path) -> None:
    """ld65 takes one -C / -t: a configuration or target in the user's ld65_args replaces
    the plugin's -C (the library still comes from the install)."""
    src = tmp_path / "a.c"
    suite = make_suite(tmp_path)
    for args in (["-C", "/my/c64-asm.cfg"], ["--config=/my.cfg"], ["-t", "c64"], ["--target=c64"]):
        b = cc65.plan(src, [src], suite, cc65.CSettings(ld65_args=args), tmp_path / "b")
        assert isinstance(b, asm.Build)
        link = b.steps[-1]
        assert link.count("-C") == args.count("-C") and link[-1].endswith("c64.lib")


def test_find_suite_refuses_without_a_library_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without cc65's library folder the tools would run with the project's folder as
    their working folder and pick up its c64.cfg / c64.lib: nothing runs, and the message
    names CC65_HOME and the setting."""
    root = tmp_path / "bare"
    for name in ("cl65", "cc65", "ca65", "ld65"):
        exe(root / "bin" / name)
    # (a CI machine may have /usr/share/cc65: the lookup itself is tested above)
    monkeypatch.setattr(cc65, "library_home", lambda _exe: None)
    found = cc65.find_suite(str(root / "bin" / "cl65"), windows=False)
    assert isinstance(found, str)
    assert "CC65_HOME" in found and "c64_asm.cl65" in found and "nothing is run" in found


OUTPUT_218 = """\
/p/game.c(4): Error: Undefined symbol: 'y'
/p/game.c(7): Warning: 'x' is defined but never used
"""
OUTPUT_NEW = "game.c:12:5: error: ';' expected\ngame.c:3: Warning: Unused parameter\n"
OUTPUT_LD = """\
ld65: Warning: /usr/share/cc65/cfg/c64.cfg(45): Segment 'EXEHDR' does not exist
Unresolved external '_missing' referenced in:
  /p/build/obj/game.c.s(32)
  /p/build/obj/util.c.s(10)
ld65: Error: 1 unresolved external(s) found - cannot create output file
"""


def test_parse_messages() -> None:
    m = cc65.parse_messages(OUTPUT_218)
    assert [(x.path, x.line, x.severity, x.text) for x in m] == [
        ("/p/game.c", 4, "error", "Undefined symbol: 'y'"),
        ("/p/game.c", 7, "warning", "'x' is defined but never used"),
    ]
    m = cc65.parse_messages(OUTPUT_NEW)
    assert [(x.path, x.line, x.col, x.severity) for x in m] == [
        ("game.c", 12, 5, "error"),
        ("game.c", 3, 0, "warning"),
    ]
    m = cc65.parse_messages(OUTPUT_LD)
    assert m[0] == asm.Message("/usr/share/cc65/cfg/c64.cfg", 45, 0, "warning",
                               "Segment 'EXEHDR' does not exist")  # fmt: skip
    assert [(x.path, x.line) for x in m[1:3]] == [
        ("/p/build/obj/game.c.s", 32),
        ("/p/build/obj/util.c.s", 10),
    ]
    assert "Unresolved external '_missing'" in m[1].text
    end = "1 unresolved external(s) found - cannot create output file"
    assert m[3] == asm.Message("", 0, 0, "error", end)
    assert len(cc65.parse_messages("x.c(1): Error: e\n" * 500)) == 200


GENERATED = """\
;
; File generated by cc65
;
\t.dbg\t\tfile, "{c}", 66, 1796193092
.segment\t"CODE"
\t.dbg\tline, "{c}", 2
\tjsr     _missing
\tldx     #$00
\t.dbg\tline
\trts
"""


def test_messages_on_generated_assembly_go_to_the_c_line(tmp_path: Path) -> None:
    src = tmp_path / "game.c"
    src.write_text("extern void missing(void);\nint main(void){ missing(); return 0; }\n")
    obj = tmp_path / "build" / "obj"
    obj.mkdir(parents=True)
    gen = obj / "game.c.s"
    gen.write_text(GENERATED.format(c=src))
    assert cc65.map_generated(gen, 7) == (str(src), 2)
    assert cc65.map_generated(gen, 10) is None  # after ".dbg line": no C line
    assert cc65.map_generated(gen, 3) is None
    messages = [
        asm.Message(str(gen), 7, 0, "error", "Unresolved external '_missing'"),
        asm.Message("", 0, 0, "error", "1 unresolved external(s) found"),
        asm.Message("runtime/popa.s", 5, 0, "warning", "library"),
        asm.Message("game.c", 1, 3, "warning", "relative"),
    ]
    placed = cc65.place_messages(messages, src, obj, tmp_path)
    assert placed[0] == asm.Message(str(src), 2, 0, "error", "Unresolved external '_missing'")
    assert placed[1] == asm.Message(str(src), 1, 0, "error", "1 unresolved external(s) found")
    assert placed[2].path == str(src) and placed[2].text == "runtime/popa.s(5): library"
    assert placed[3] == asm.Message(str(tmp_path / "game.c"), 1, 3, "warning", "relative")


def test_a_huge_generated_file_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gen = tmp_path / "x.c.s"
    gen.write_text(GENERATED.format(c="x.c"))
    monkeypatch.setattr(cc65, "MAX_GENERATED", 10)
    assert cc65.map_generated(gen, 7) is None
    assert cc65.map_generated(tmp_path / "missing.s", 1) is None


def test_compile_flags(tmp_path: Path) -> None:
    text = cc65.compile_flags(tmp_path / "cc65", cc65.version_number("cc65 V2.18 - N/A"))
    lines = text.splitlines()
    assert f"-isystem{tmp_path / 'cc65' / 'include'}" in lines and "-nostdinc" in lines
    assert "-D__CC65__=0x320" in lines and "-D__C64__=1" in lines
    assert "-D__fastcall__=" in lines and cc65.MARKER in text
    assert cc65.version_number("nothing") is None


def test_the_starter_program_is_cc65_code() -> None:
    assert cc65.looks_like_cc65(cc65.STARTER) and "int main(void)" in cc65.STARTER


def test_dbg_file_takes_raw_and_escaped_names(tmp_path: Path) -> None:
    """cc65 writes a ``.dbg line`` file name as it was given (a Windows path's backslashes
    single); an escaped form is read too: the one that names a file there wins."""
    (tmp_path / "main.c").write_text("")
    assert cc65.dbg_file("main.c", tmp_path) == "main.c"
    assert cc65.dbg_file(str(tmp_path / "main.c"), tmp_path) == str(tmp_path / "main.c")
    assert cc65.dbg_file("ma\\in.c", tmp_path) == "main.c"  # unescaped names the file
    assert cc65.dbg_file("C:\\x\\gone.c", tmp_path) == "C:\\x\\gone.c"  # neither: raw
