"""The real cc65 suite (and VICE) when installed; skipped otherwise (CI has neither): a C
program built into the build folder only, cc65's and ld65's messages on the right C lines,
the check on save, and a debug session — a breakpoint on a C line, stepping over, into and
out by C lines, a global variable read."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from c64_asm import cc65, csupport, dbgfile
from c64_asm.dbg_backend import server

from .test_real_vice import FakeServer, free_port, wait

pytestmark = pytest.mark.skipif(shutil.which("cl65") is None, reason="cc65 is not installed")

MAIN = """\
#include <c64.h>

unsigned char counter;
int total = 5;

extern void __fastcall__ nothing(void);

static void bump(unsigned char n)
{
    counter += n;
    total = total + n;
}

int main(void)
{
    unsigned char i;
    VIC.bordercolor = COLOR_BLUE;
    for (i = 0; i < 3; ++i) {
        bump(i);
    }
    nothing();
    while (1) {
        ++counter;
    }
    return 0;
}
"""
HELPER_S = ".export _nothing\n_nothing:\n    rts\n"


def project(tmp_path: Path) -> Path:
    (tmp_path / "main.c").write_text(MAIN)
    (tmp_path / "helper.s").write_text(HELPER_S)
    return tmp_path


def test_build(tmp_path: Path) -> None:
    src = project(tmp_path)
    build, code, output, messages = csupport.run_build(src / "main.c", cc65.CSettings(),
                                                       src / "build")  # fmt: skip
    assert code == 0, output
    assert not isinstance(build, str) and build.prg.read_bytes()[:2] == b"\x01\x08"
    assert build.debug_info is not None and build.debug_info.exists() and build.labels is not None
    assert build.labels.exists()
    assert "._main" in build.labels.read_text()
    assert messages == []
    # nothing written next to the sources
    assert sorted(p.name for p in src.iterdir()) == ["build", "helper.s", "main.c"]


def test_a_projects_linker_files_are_not_used(tmp_path: Path) -> None:
    """ld65 looks in its working folder (the source's) first for a configuration or library
    given by name: the plugin passes the install's by their full paths."""
    src = project(tmp_path)
    (src / "c64.cfg").write_text("garbage {\n")
    (src / "c64.lib").write_text("garbage\n")
    build, code, output, _ = csupport.run_build(src / "main.c", cc65.CSettings(), src / "build")
    assert code == 0, output
    assert not isinstance(build, str) and build.prg.read_bytes()[:2] == b"\x01\x08"


def test_messages_land_on_c_lines(tmp_path: Path) -> None:
    src = tmp_path
    (src / "main.c").write_text("int main(void)\n{\n    int x;\n    y = 3;\n    return 0;\n}\n")
    _, code, _, messages = csupport.run_build(src / "main.c", cc65.CSettings(), src / "build")
    assert code != 0
    assert ("error", 4) in [(m.severity, m.line) for m in messages]
    assert all(Path(m.path) == src / "main.c" for m in messages)
    # an unresolved external from ld65 goes to the C line calling it
    (src / "main.c").write_text(
        "extern void missing(void);\nint main(void)\n{\n    missing();\n    return 0;\n}\n"
    )
    _, code, _, messages = csupport.run_build(src / "main.c", cc65.CSettings(), src / "build")
    assert code != 0
    hit = [m for m in messages if "Unresolved external '_missing'" in m.text]
    assert hit and Path(hit[0].path) == src / "main.c" and hit[0].line == 4


def test_check_on_save(tmp_path: Path) -> None:
    (tmp_path / "main.c").write_text("int main(void)\n{\n    return nope;\n}\n")
    messages = csupport.check(tmp_path / "main.c", cc65.CSettings())
    assert not isinstance(messages, str), messages
    assert [(m.line, m.severity) for m in messages][:1] == [(3, "error")]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["main.c"]


def test_library_folder_and_headers() -> None:
    suite = cc65.find_suite("cl65")
    assert isinstance(suite, cc65.Suite) and suite.home is not None
    assert (suite.home / "include" / "c64.h").is_file()


@pytest.mark.skipif(shutil.which("clangd") is None, reason="clangd is not installed")
def test_clangd_accepts_the_set_up_files(tmp_path: Path) -> None:
    suite = cc65.find_suite("cl65")
    assert isinstance(suite, cc65.Suite) and suite.home is not None
    (tmp_path / "compile_flags.txt").write_text(cc65.compile_flags(suite.home))
    (tmp_path / ".clangd").write_text(cc65.clangd_config())
    (tmp_path / "main.c").write_text(cc65.STARTER)
    done = subprocess.run(
        [shutil.which("clangd") or "clangd", "--check=main.c"], cwd=tmp_path,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert "All checks completed, 0 errors" in done.stderr, done.stderr[-2000:]


@pytest.mark.skipif(shutil.which("x64sc") is None, reason="VICE is not installed")
@pytest.mark.parametrize("optimize", ["none", "-O"])
def test_debug_a_c_program(tmp_path: Path, optimize: str) -> None:
    src = project(tmp_path)
    build, code, output, _ = csupport.run_build(src / "main.c", cc65.CSettings(optimize=optimize),
                                                src / "build")  # fmt: skip
    assert code == 0 and not isinstance(build, str), output
    assert build.debug_info is not None
    info = dbgfile.read(build.debug_info, src, skip=build.prg.parent / "obj")
    smap = info.source_map()
    main_c = dbgfile.norm(src, "main.c")

    def line_of(pc: int) -> int | None:
        found = smap.nearest_line(pc)
        return found[1] if found and found[0] == main_c else None

    port = free_port()
    vice = subprocess.Popen(
        [shutil.which("x64sc") or "x64sc", "-binarymonitor", "-binarymonitoraddress",
         f"ip4://127.0.0.1:{port}", "+sound", "-warp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    s = FakeServer()
    server.setup(s)
    try:
        s.methods["connect"]({"port": port, "timeout": 20})
        s.methods["lines"](info.line_table())
        bp = smap.address[(main_c, 19)]  # bump(i);
        s.methods["breakpoints"]({"addresses": [bp]})
        s.methods["autostart"]({"path": str(build.prg)})
        s.methods["resume"](None)
        assert wait(lambda: any(e == {"kind": "stopped", "pc": bp} for e in s.events), 30)

        def step(mode: str) -> int | None:
            s.events.clear()
            r = s.methods["c_step"]({"mode": mode})
            assert r["kind"] == "stopped" and s.events == [{"kind": "stopped", "pc": r["pc"]}]
            return line_of(r["pc"])

        assert step("into") == 9  # bump's opening brace
        assert step("over") == 10
        assert step("out") in (18, 19)  # back in main: the for line or the rest of line 19
        s.methods["breakpoints"]({"addresses": []})
        line = step("over")
        while line != 21:  # round the loop until it ends
            assert line in (18, 19)
            line = step("over")
        assert step("over") in (22, 23)  # over the call to the assembly routine
        counter = next(v for v in info.variables if v.name == "counter")
        total = next(v for v in info.variables if v.name == "total")
        st = s.methods["state"]({"variables": [[counter.address, 1], [total.address, 2]]})
        assert bytes.fromhex(st["variables"][1]) == (5 + 0 + 1 + 2).to_bytes(2, "little")
        assert counter.size == 1 and total.size == 2
        s.methods["quit"](None)
        assert vice.wait(10) is not None
    finally:
        if vice.poll() is None:
            vice.terminate()
        time.sleep(0.1)
