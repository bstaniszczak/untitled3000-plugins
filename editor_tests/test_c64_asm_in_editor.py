"""C64 Studio inside the real editor (plugin API 1.3): an assembly file gets its context
key (the key map's Ctrl+F5 / Ctrl+Shift+B) and the selection's cycles show in the plugin's
status field.

Run from an editor checkout with API 1.3 (editor 0.5.0); older editors skip it."""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import pump
from untitled3000 import api

pytestmark = pytest.mark.skipif(
    not hasattr(api.PluginContext, "diagnostics"),
    reason="c64_asm needs plugin API 1.3 (editor 0.5.0)",
)

PLUGIN_SRC = Path(__file__).resolve().parent.parent / "c64_asm"
TIMEOUT = 30
SRC = (
    "BORDER = $d020\nstart:  lda #$00\n        sta BORDER\nloop    lda ($fb),y\n        bne loop\n"
)


def focused(frame: Any) -> dict[str, Any]:
    """The window's context keys with the editor focused: the key map's ``editor_focus``
    follows the OS focus, which a test window may not get while another app is in front."""
    return {**frame.context_keys(), "editor_focus": True}


@pytest.fixture
def c64_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    data = home / "data"
    (data / "plugins").mkdir(parents=True)
    shutil.copytree(
        PLUGIN_SRC, data / "plugins" / "c64_asm", ignore=shutil.ignore_patterns("__pycache__")
    )
    (data / "plugins.json").write_text(json.dumps({"c64_asm": {"enabled": True}}))
    return home


@pytest.fixture
def frame(c64_home: Path, u3k: Any) -> Iterator[Any]:
    host = u3k.app.plugins
    host.start(defer=False)
    yield u3k
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def test_cycles_of_the_selection(frame: Any, tmp_path: Path) -> None:
    path = tmp_path / "game.asm"
    path.write_text(SRC)
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.context_keys().get("c64_asm.file") is True, timeout=TIMEOUT)
    start = view.PositionFromLine(1)
    end = view.GetLineEndPosition(4)
    view.SetSelection(start, end)

    def field() -> str:
        return frame.ext.status.text("plugin:c64_asm.cycles")

    assert pump(lambda: field() == "Σ 13-16 cycles · 9 bytes", timeout=TIMEOUT), field()
    # the plugin's Ctrl+F5 / Ctrl+Shift+B win over the editor's defaults in an assembly file
    from untitled3000.core.keymap import KeyResolver

    keys = KeyResolver(frame.app.keymap)
    run = keys.feed("ctrl+f5", focused(frame))
    assert run.binding is not None and run.binding.command == "c64_asm.run"
    build = keys.feed("ctrl+shift+b", focused(frame))
    assert build.binding is not None and build.binding.command == "c64_asm.build"


@pytest.mark.skipif(shutil.which("acme") is None, reason="ACME is not installed")
def test_build_with_acme(frame: Any, tmp_path: Path) -> None:
    path = tmp_path / "border.asm"
    path.write_text('!to "border.prg", cbm\n*= $0801\nstart   inc $d020\n        jmp start\n')
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert frame.run_command("c64_asm.build")
    prg = tmp_path / "build" / "border.prg"
    assert pump(prg.exists, timeout=TIMEOUT)
    assert prg.read_bytes()[:2] == b"\x01\x08"
    pane = frame.problems
    pane.ensure_built()
    view.SetText("*= $0801\nstart   sta BORDR\n")
    assert frame.run_command("c64_asm.build")
    assert pump(
        lambda: [r.message for r in pane.rows] == ["Value not defined (BORDR)."], timeout=TIMEOUT
    )


@pytest.mark.skipif(
    not (shutil.which("acme") and shutil.which("x64sc")), reason="ACME and VICE are not installed"
)
def test_debug_in_vice(frame: Any, tmp_path: Path) -> None:
    src = (
        '!to "multi.prg", cbm\n*= $0801\n'
        "!byte $0c,$08,$0a,$00,$9e,$32,$30,$36,$31,$00,$00,$00\n"
        "start   jsr sub\nloop    inc $d020\n        jmp loop\nsub     lda #1\n        rts\n"
    )
    path = tmp_path / "multi.asm"
    path.write_text(src)
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.context_keys().get("c64_asm.file") is True, timeout=TIMEOUT)
    from untitled3000.core.keymap import KeyResolver

    keys = KeyResolver(frame.app.keymap)
    assert keys.feed("f5", focused(frame)).binding.command == "c64_asm.debug"  # type: ignore[union-attr]
    assert keys.feed("f9", focused(frame)).binding.command == "c64_asm.toggle_breakpoint"  # type: ignore[union-attr]
    plugin = sys.modules["u3k_plugins.c64_asm.main"].PLUGIN
    posted: list[Any] = []
    real = plugin.debugger.pane.post
    plugin.debugger.pane.post = lambda msg: (posted.append(msg), real(msg))
    view.GotoLine(6)  # sub     lda #1
    assert frame.run_command("c64_asm.toggle_breakpoint")
    # the breakpoint is a dot in the plugin gutter column, not a highlight slot
    from untitled3000.ui.plugins import margins

    marks = margins.state(view)
    assert marks is not None and set(marks.marks[("c64_asm", "c64_asm.breakpoints")]) == {6}
    assert frame.run_command("c64_asm.debug")

    def stopped() -> dict[str, Any] | None:
        return next((m for m in reversed(posted) if m.get("kind") == "state"), None)

    try:
        assert pump(lambda: stopped() is not None, timeout=40), posted[-3:]
        state = stopped()
        assert state is not None and state["where"] == {"file": "multi.asm", "line": 7}
        assert state["registers"]["PC"] == 0x0816 and state["code"][0]["text"] == "LDA #$01"
        assert frame.context_keys().get("c64_asm.stopped") is True
        assert keys.feed("f10", focused(frame)).binding.command == "c64_asm.step_over"  # type: ignore[union-attr]
        posted.clear()
        assert frame.run_command("c64_asm.step_into")
        assert pump(lambda: (stopped() or {}).get("registers", {}).get("PC") == 0x0818, timeout=20)
    finally:
        frame.run_command("c64_asm.stop_debug")
    assert pump(lambda: plugin.debugger.session is None, timeout=TIMEOUT)


C_MAIN = """\
#include <c64.h>

unsigned char counter;

static void bump(void)
{
    counter += 2;
}

int main(void)
{
    VIC.bordercolor = COLOR_BLUE;
    bump();
    bump();
    while (1) {
        ++counter;
    }
    return 0;
}
"""


@pytest.mark.skipif(
    not (shutil.which("cl65") and shutil.which("x64sc")), reason="cc65 and VICE are not installed"
)
def test_build_and_debug_c(frame: Any, tmp_path: Path) -> None:
    """A C file (cc65): the C64 keys apply, a hover from the cc65 headers, a breakpoint on a
    C line stops there, F10 steps one C line, the global variable shows in the pane."""
    path = tmp_path / "main.c"
    # "\n" line ends on Windows too: the hover's position below is an offset into C_MAIN
    path.write_text(C_MAIN, encoding="utf-8", newline="\n")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.context_keys().get("c64_asm.file") is True, timeout=TIMEOUT)
    from untitled3000.core.keymap import KeyResolver

    keys = KeyResolver(frame.app.keymap)
    assert keys.feed("f5", focused(frame)).binding.command == "c64_asm.debug"  # type: ignore[union-attr]
    plugin = sys.modules["u3k_plugins.c64_asm.main"].PLUGIN
    # the cc65 headers are read in a worker; then the hover knows VIC.bordercolor
    assert pump(lambda: plugin.c.index is not None, timeout=TIMEOUT), plugin.c.index_error
    api_view = next(v for v in plugin.ctx.window.views() if v.path == path.resolve())
    hover = plugin.c.hover(api_view, C_MAIN.index("bordercolor") + 2)
    assert hover is not None and "$D020" in hover.markdown
    posted: list[Any] = []
    real = plugin.debugger.pane.post
    plugin.debugger.pane.post = lambda msg: (posted.append(msg), real(msg))
    view.GotoLine(12)  # line 13: bump();
    assert frame.run_command("c64_asm.toggle_breakpoint")
    assert frame.run_command("c64_asm.debug")

    def stopped() -> dict[str, Any] | None:
        return next((m for m in reversed(posted) if m.get("kind") == "state"), None)

    try:
        assert pump(lambda: stopped() is not None, timeout=60), posted[-3:]
        state = stopped()
        assert state is not None and state["where"] == {"file": "main.c", "line": 13}
        assert [v["name"] for v in state["variables"]] == ["counter"]
        assert (tmp_path / "build" / "main.prg").exists()
        posted.clear()
        assert frame.run_command("c64_asm.step_over")
        assert pump(lambda: stopped() is not None, timeout=30), posted[-3:]
        state = stopped()
        assert state is not None and state["where"] == {"file": "main.c", "line": 14}
        assert state["variables"][0]["value"].startswith("2 ")
    finally:
        frame.run_command("c64_asm.stop_debug")
    assert pump(lambda: plugin.debugger.session is None, timeout=TIMEOUT)


@pytest.mark.skipif(shutil.which("cl65") is None, reason="cc65 is not installed")
def test_the_6502_code_pane(frame: Any, tmp_path: Path) -> None:
    """C64: Show 6502 Code (Ctrl+K, 6 in a C64 C file): the pane opens next to the file, cc65
    compiles the buffer, the rows know their C lines and cycles, an edit compiles again and
    the pane's optimisation choice applies."""
    path = tmp_path / "main.c"
    path.write_text(C_MAIN, encoding="utf-8", newline="\n")  # the same on Windows
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.context_keys().get("c64_asm.c_file") is True, timeout=TIMEOUT)
    from untitled3000.core.keymap import KeyResolver

    keys = KeyResolver(frame.app.keymap)
    assert keys.feed("ctrl+k", focused(frame)).binding is None  # a chord
    chord = keys.feed("6", focused(frame))
    assert chord.binding is not None and chord.binding.command == "c64_asm.show_c_code"
    plugin = sys.modules["u3k_plugins.c64_asm.main"].PLUGIN
    assert frame.run_command("c64_asm.show_c_code")
    assert pump(lambda: len(plugin.code_view.sessions) == 1, timeout=TIMEOUT)
    (session,) = plugin.code_view.sessions.values()

    def result() -> dict[str, Any] | None:
        return session.last

    assert pump(lambda: result() is not None and result()["rows"], timeout=60), result()
    last = result()
    assert last is not None and last["error"] is None and last["opt"] == "-O"
    border = [r for r in last["rows"] if r[0] == "ins" and "$D020" in r[1].upper()]
    assert border and all(r[2] == 12 for r in border)  # VIC.bordercolor = COLOR_BLUE;
    funcs = [r[1] for r in last["rows"] if r[0] == "func"]
    assert funcs == ["bump", "main"] and "12" in last["lines"]
    src12 = next(r for r in last["rows"] if r[0] == "src" and r[2] == 12)
    assert src12[1] == "VIC.bordercolor = COLOR_BLUE;" and "cycles" in src12[3]
    no_trust = plugin.trusted(path.resolve()) is None  # an editor before 0.6.0
    session.last = None
    view.SetText(C_MAIN.replace("    bump();\n    bump();\n", "    bump();\n    counter = 7;\n"))
    if no_trust:
        # nothing runs by itself without trusted folders: the edit asks for Compile
        assert pump(lambda: result() is not None, timeout=60)
        last = result()
        assert last is not None and last["manual"] and last["rows"] == []
        session.last = None
        session.on_message({"kind": "compile"})  # the Compile button
    assert pump(lambda: result() is not None and result()["rows"], timeout=60), result()
    last = result()
    assert last is not None and any(r[0] == "src" and r[2] == 14 for r in last["rows"])
    session.last = None
    session.on_message({"kind": "options", "opt": "none"})
    assert pump(lambda: result() is not None, timeout=60)
    last = result()
    assert last is not None and last["opt"] == "none" and last["label"] == "cc65 · main.c"


CA65_SRC = """\
; a pure ca65 program
.segment "CODE"
.proc main
        ldx #0
@loop:  stx $d020
        inx
        cpx #3
        bne @loop
:       inc count
        jmp :-
.endproc

.segment "BSS"
count:  .res 1
"""


def test_a_ca65_file(frame: Any, tmp_path: Path) -> None:
    """A ca65 .s file: the C64 keys apply, the selection's cycles, F12 on a cheap local label;
    with cc65 it builds into a .prg with the BASIC header, with VICE too it stops at a
    breakpoint in the .s file."""
    path = tmp_path / "game.s"
    # "\n" line ends on Windows too: the F12 position below is an offset into CA65_SRC
    path.write_text(CA65_SRC, encoding="utf-8", newline="\n")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.context_keys().get("c64_asm.file") is True, timeout=TIMEOUT)
    view.SetSelection(view.PositionFromLine(3), view.GetLineEndPosition(7))

    def field() -> str:
        return frame.ext.status.text("plugin:c64_asm.cycles")

    # ldx #0 2, stx $d020 4, inx 2, cpx #3 2, bne 2-4
    assert pump(lambda: field() == "Σ 12-14 cycles · 10 bytes", timeout=TIMEOUT), field()
    from untitled3000.core.keymap import KeyResolver

    keys = KeyResolver(frame.app.keymap)
    assert keys.feed("f9", focused(frame)).binding.command == "c64_asm.toggle_breakpoint"  # type: ignore[union-attr]
    plugin = sys.modules["u3k_plugins.c64_asm.main"].PLUGIN
    api_view = next(v for v in plugin.ctx.window.views() if v.path == path.resolve())
    [loc] = plugin.definition(api_view, CA65_SRC.index("bne @loop") + 5)
    assert loc.line == 4
    # a CRLF file (as on Windows): the buffer keeps its \r\n, positions come from its text
    crlf = tmp_path / "crlf" / "game.s"
    crlf.parent.mkdir()
    crlf.write_bytes(CA65_SRC.replace("\n", "\r\n").encode())
    frame.open_file(crlf)
    assert pump(lambda: frame.find_view(crlf.resolve()) is not None, timeout=TIMEOUT)
    crlf_view = next(v for v in plugin.ctx.window.views() if v.path == crlf.resolve())
    assert "\r\n" in crlf_view.text()
    [loc] = plugin.definition(crlf_view, crlf_view.text().index("bne @loop") + 5)
    assert (loc.line, loc.column) == (4, 0)
    frame.focus_view(view)
    if not shutil.which("cl65"):
        return
    assert frame.run_command("c64_asm.build")
    prg = tmp_path / "build" / "game.prg"
    assert pump(prg.exists, timeout=TIMEOUT)
    assert prg.read_bytes()[:2] == b"\x01\x08" and b"\x9e2061" in prg.read_bytes()[:16]
    if not shutil.which("x64sc"):
        return
    posted: list[Any] = []
    real = plugin.debugger.pane.post
    plugin.debugger.pane.post = lambda msg: (posted.append(msg), real(msg))
    view.GotoLine(8)  # line 9: ":       inc count"
    assert frame.run_command("c64_asm.toggle_breakpoint")
    assert frame.run_command("c64_asm.debug")

    def stopped() -> dict[str, Any] | None:
        return next((m for m in reversed(posted) if m.get("kind") == "state"), None)

    try:
        assert pump(lambda: stopped() is not None, timeout=60), posted[-3:]
        state = stopped()
        assert state is not None and state["where"] == {"file": "game.s", "line": 9}
        posted.clear()
        assert frame.run_command("c64_asm.step_over")  # by instructions in a .s file
        assert pump(lambda: stopped() is not None, timeout=30), posted[-3:]
        state = stopped()
        assert state is not None and state["where"] == {"file": "game.s", "line": 10}
    finally:
        frame.run_command("c64_asm.stop_debug")
    assert pump(lambda: plugin.debugger.session is None, timeout=TIMEOUT)


BAS = '10 print "{clr}{wht}hello"\n20 poke 53280,0\n30 goto 10\n40 gosub 99\n'
SBAS = """\
const BORDER = $d020
score = 0
main:
  score = score + 1
  poke BORDER, 5
  if score < 3 then
    goto main
  end if
done:
  goto done
"""


def test_a_basic_file(frame: Any, tmp_path: Path) -> None:
    """A C64 BASIC .bas file: the context key, colours, a missing GOTO target in Problems,
    Renumber BASIC as one undoable edit, the build into build/game.prg."""
    path = tmp_path / "game.bas"
    path.write_text(BAS, encoding="utf-8", newline="\n")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.context_keys().get("c64_asm.basic_file") is True, timeout=TIMEOUT)
    plugin = sys.modules["u3k_plugins.c64_asm.main"].PLUGIN
    api_view = next(v for v in plugin.ctx.window.views() if v.path == path.resolve())
    assert pump(lambda: api_view.id in plugin.basic.results, timeout=TIMEOUT)
    pieces = plugin.basic.results[api_view.id].pieces
    assert {kind for *_, kind in pieces} >= {"keyword", "lineno", "control", "string"}
    pane = frame.problems
    pane.ensure_built()
    assert pump(lambda: [r.message for r in pane.rows] == ["there is no line 99"],
                timeout=TIMEOUT)  # fmt: skip
    hover = plugin.basic.hover(api_view, BAS.index("53280") + 1)
    assert hover is not None and "53280" in hover.markdown
    assert frame.run_command("c64_asm.renumber_basic", {"start": 100, "step": 10})
    assert pump(lambda: view.GetText().startswith("100 print"), timeout=TIMEOUT)
    assert "120 goto 100" in view.GetText()
    view.Undo()
    assert view.GetText().replace("\r\n", "\n") == BAS
    view.SetText(BAS.replace("gosub 99", "end"))
    assert frame.run_command("c64_asm.build")
    prg = tmp_path / "build" / "game.prg"
    assert pump(prg.exists, timeout=TIMEOUT)
    assert prg.read_bytes()[:2] == b"\x01\x08" and b"\x97 53280,0" in prg.read_bytes()


def test_a_structured_basic_file(frame: Any, tmp_path: Path) -> None:
    """A .sbas file: the generated BASIC pane, the build; with VICE a breakpoint on a source
    line stops there and the variables show by their long names."""
    path = tmp_path / "game.sbas"
    path.write_text(SBAS, encoding="utf-8", newline="\n")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    frame.focus_view(view)
    assert pump(lambda: frame.context_keys().get("c64_asm.basic_file") is True, timeout=TIMEOUT)
    plugin = sys.modules["u3k_plugins.c64_asm.main"].PLUGIN
    assert frame.run_command("c64_asm.show_generated_basic")
    gen = plugin.basic.gen
    assert pump(lambda: any(s.last for s in gen.sessions.values()), timeout=TIMEOUT)
    last = next(s.last for s in gen.sessions.values() if s.last)
    assert [r[1] for r in last["rows"]][:2] == ["sc=0", "sc=sc+1:poke 53280,5:if(sc<3)=0 then 40"]
    frame.focus_view(view)
    assert frame.run_command("c64_asm.build")
    prg = tmp_path / "build" / "game.prg"
    assert pump(prg.exists, timeout=TIMEOUT)
    assert prg.read_bytes()[:2] == b"\x01\x08"
    if not shutil.which("x64sc"):
        return
    posted: list[Any] = []
    real = plugin.debugger.pane.post
    plugin.debugger.pane.post = lambda msg: (posted.append(msg), real(msg))
    view.GotoLine(9)  # line 10: "goto done", BASIC line 40
    assert frame.run_command("c64_asm.toggle_breakpoint")
    assert frame.run_command("c64_asm.debug")

    def stopped() -> dict[str, Any] | None:
        return next((m for m in reversed(posted) if m.get("kind") == "state"), None)

    try:
        assert pump(lambda: stopped() is not None, timeout=60), posted[-3:]
        state = stopped()
        assert state is not None and state["where"] == {"file": "game.sbas", "line": 10}
        assert state["note"] == "BASIC line 40"
        values = {v["name"]: v["value"] for v in state["variables"]}
        assert values["score (SC)"] == "3"
    finally:
        frame.run_command("c64_asm.stop_debug")
    assert pump(lambda: plugin.debugger.session is None, timeout=TIMEOUT)
