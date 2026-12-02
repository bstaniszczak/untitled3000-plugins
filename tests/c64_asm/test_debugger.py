"""The debugger, sprite editor and disk image glue on a fake editor (a stand-in backend, VICE
and c1541)."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any, ClassVar

import pytest
from untitled3000 import api

from c64_asm import assemblers as asm
from c64_asm import debugger as dbg
from c64_asm import main as plugin
from c64_asm import sprite

from .test_debug_parts import ACME_REPORT, SPRITE_LINES
from .test_plugin import View, start


class Marks(View):
    def __init__(self, text: str, path: Path) -> None:
        super().__init__(text, path)
        self.marks: dict[str, list[int]] = {}

    def mark_lines(self, key: str, lines: Any, *, color: str | None = None) -> None:
        self.marks[key] = list(lines)

    def clear_decorations(self, key: str | None = None) -> None:
        self.marks.pop(key or "", None)


SRC = (
    '!to "multi.prg", cbm\n*= $0801\n!byte 0\nstart   jsr sub\nloop    inc $d020\n'
    "        jmp loop\n"
)


def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Marks, plugin.C64]:
    ctx, window, _ = start(tmp_path)
    window._views.clear()
    path = tmp_path / "multi.asm"
    path.write_text(SRC)
    view = Marks(SRC, path)
    window._views.append(view)
    c64 = plugin.PLUGIN
    assert c64 is not None
    monkeypatch.setattr(dbg.asm, "find_program", lambda n: f"/bin/{n}")
    return ctx, window, view, c64


class FakeVice:
    started: ClassVar[list[list[str]]] = []

    def __init__(self, argv: list[str], **kw: Any) -> None:
        FakeVice.started.append(argv)
        self.alive = True

    def poll(self) -> int | None:
        return None if self.alive else 0

    def terminate(self) -> None:
        self.alive = False


def build_for(tmp_path: Path) -> asm.Build:
    out = tmp_path / "build"
    out.mkdir(exist_ok=True)
    (out / "multi.prg").write_bytes(b"\x01\x08")
    (out / "multi.lst").write_text(ACME_REPORT)
    (out / "multi.vs").write_text("al C:080d .start\n")
    return asm.Build("acme", [], out / "multi.prg", out / "multi.vs", out / "multi.lst",
                     tmp_path / "multi.asm")  # fmt: skip


def caret(view: Marks, line: int) -> None:
    at = view.line_region(line).a
    view.set_selections([api.Region(at, at)])


def test_breakpoints_are_marked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view, _ = setup(tmp_path, monkeypatch)
    caret(view, 4)
    ctx._commands.registered["c64_asm.toggle_breakpoint"].fn(
        api.CommandContext(window, view, "key")
    )
    (dot,) = view.markers[dbg.BP_KEY].values()
    assert list(view.markers[dbg.BP_KEY]) == [4] and dot.icon == "dot"
    assert dot.command == "c64_asm.toggle_breakpoint" and dbg.BP_KEY not in view.marks
    toggle = ctx._commands.registered["c64_asm.toggle_breakpoint"].fn
    toggle(api.CommandContext(window, view, "key"))
    assert view.markers[dbg.BP_KEY] == {}
    # a click on a dot in the gutter passes its (0-based) line, wherever the caret is
    toggle(api.CommandContext(window, view, "gutter"), line=1)
    assert list(view.markers[dbg.BP_KEY]) == [1]
    toggle(api.CommandContext(window, view, "gutter"), line=1)
    assert view.markers[dbg.BP_KEY] == {}
    toggle(api.CommandContext(window, view, "gutter"), line=999)  # out of range: nothing
    toggle(api.CommandContext(window, view, "gutter"), line=True)  # not a line: the caret's
    assert list(view.markers[dbg.BP_KEY]) == [4]


def test_the_plugin_needs_few_highlight_slots() -> None:
    """The editor has 8 highlight slots shared by all plugins, and a key keeps its slot once
    used. Only the syntax colours and the PC line may take one; everything else uses margin
    or region markers."""
    import ast

    folder = Path(plugin.__file__).parent
    keys: set[str] = set()
    for file in folder.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("highlight", "mark_lines")
                and node.args
            ):
                keys.add(ast.unparse(node.args[0]))
    # BASIC paints with the assembly colour keys (``KEY_COLOR`` has the same names)
    assert keys == {"f'{NAME}.{cls}'", "f'{NAME}.{key}'", "PC_KEY"}
    from c64_asm import basicsupport

    assert set(basicsupport.KEY_COLOR) <= set(plugin.COLORS)
    assert len(plugin.COLORS) + 1 <= 7


def test_a_debug_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, view, c64 = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    FakeVice.started.clear()
    caret(view, 4)  # line 5: loop inc $d020
    c64.debugger.toggle_breakpoint(view)
    c64.debugger.launch(build_for(tmp_path))
    ctx.drain()  # the listing, read in a worker
    ctx.drain()  # connect, breakpoints, autostart, pause, resume
    argv = FakeVice.started[-1]
    assert argv[:3] == ["/bin/x64sc", "-binarymonitor", "-binarymonitoraddress"]
    # a free port picked for this session, and the backend connects to that one
    port = int(argv[3].removeprefix("ip4://127.0.0.1:"))
    assert port > 0 and ctx.dbg.calls[0] == (
        "connect",
        {"host": "127.0.0.1", "port": port, "timeout": 20.0},
    )
    assert "-moncommands" in argv and str(tmp_path / "build" / "multi.prg") not in argv
    assert argv[4:6] == ["+warp", "+autostart-warp"]  # 100 % speed
    backend = ctx.dbg
    assert [m for m, _ in backend.calls] == [
        "connect",
        "breakpoints",
        "autostart",
        "pause",
        "resume",
    ]
    assert backend.calls[1][1] == {"addresses": [0x0810]}
    assert ("c64_asm.debugging", True) in ctx.contexts
    # it stops at the breakpoint
    backend.state_answer = {
        "registers": {"PC": 0x0810, "A": 1, "X": 0, "Y": 0, "SP": 0xF4, "FL": 0x22},
        "memory": {"start": 0x0400, "bytes": "2020"},
        "code": {"start": 0x0810, "bytes": "ee20d04c1008"},
    }
    backend.event({"kind": "resumed", "pc": 0xFD75})  # after our resume
    backend.event({"kind": "stopped", "pc": 0x0810})
    ctx.drain()
    pane = ctx.panes["debug"]
    state = pane.posted[-1]
    assert state["kind"] == "state" and state["where"] == {"file": "multi.asm", "line": 5}
    assert [r["text"] for r in state["code"]] == ["INC $d020", "JMP $0810"]
    assert state["code"][0]["line"] == 5
    assert view.marks[dbg.PC_KEY] == [4] and ("c64_asm.stopped", True) in ctx.contexts
    # buttons
    pane.send({"kind": "step", "over": True})
    pane.send({"kind": "memory", "start": 0xD000})
    ctx.drain()
    assert backend.calls[-2] == ("step", {"over": True})
    assert backend.calls[-1][0] == "state" and backend.calls[-1][1]["memory_start"] == 0xD000
    backend.event({"kind": "resumed", "pc": 0x0813})
    assert dbg.PC_KEY not in view.marks and ("c64_asm.stopped", False) in ctx.contexts
    # a breakpoint set while it runs goes to VICE at once
    caret(view, 3)
    c64.debugger.toggle_breakpoint(view)
    ctx.drain()
    assert backend.calls[-1] == ("breakpoints", {"addresses": [0x080D, 0x0810]})
    # VICE closes
    backend.event({"kind": "closed"})
    assert c64.debugger.session is None and ("c64_asm.debugging", False) in ctx.contexts


def test_stops_before_the_program_starts_are_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _, _, c64 = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    c64.debugger.launch(build_for(tmp_path))
    ctx.drain()  # the listing, read in a worker
    ctx.dbg.event({"kind": "stopped", "pc": 0xFD75})  # connecting stops VICE in the KERNAL
    assert not c64.debugger.session.stopped  # type: ignore[union-attr]
    ctx.drain()  # the start goes on: connect, breakpoints, autostart, pause, resume
    assert c64.debugger.session.armed  # type: ignore[union-attr]
    ctx.dbg.event({"kind": "stopped", "pc": 0xFD70})  # armed, but VICE has not resumed yet
    assert not c64.debugger.session.stopped  # type: ignore[union-attr]


def test_kickassembler_cannot_debug(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, window, _, c64 = setup(tmp_path, monkeypatch)
    b = build_for(tmp_path)
    c64.debugger.launch(asm.Build("kickass", [], b.prg, b.labels, None, b.source))
    assert window.errors[-1].startswith("C64: debugging needs ACME, 64tass or cc65")
    assert c64.debugger.session is None


def test_sprite_editor_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view, _ = setup(tmp_path, monkeypatch)
    text = SRC + "sprite\n" + SPRITE_LINES + "\n"
    view.set_text(text)  # type: ignore[attr-defined]
    a = text.index("        !byte %1111")
    view.set_selections([api.Region(a, len(text))])
    ctx._commands.registered["c64_asm.sprite_editor"].fn(
        api.CommandContext(window, view, "palette")
    )
    pane = ctx.panes["sprite"]
    assert pane.focused == 1 and pane.posted[-1]["kind"] == "sprite"
    data = pane.posted[-1]["bytes"]
    new = [0xFF] * 63
    before = view.text()
    pane.send({"kind": "insert", "bytes": ["x"] * 63})  # not bytes: ignored
    assert view.text() == before
    pane.send({"kind": "insert", "bytes": new, "multi": False})
    assert view.text().endswith(sprite.format_sprite(new, "!byte"))
    inserted = view.text().split("sprite\n", 1)[1]
    assert sprite.sprite_from(inserted) == new and data[0] == 0xF0


def test_build_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, _, c64 = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: f"/bin/{n}")
    ran: list[list[str]] = []

    class Done:
        returncode = 0
        stdout = stderr = ""

    def run(argv: list[str], **kw: Any) -> Done:
        ran.append(argv)
        Path(argv[4]).write_bytes(b"\x00" * 174848)
        return Done()

    monkeypatch.setattr(plugin.subprocess, "run", run)
    c64.make_disk(build_for(tmp_path))
    ctx.drain()
    assert ran[0][:3] == ["/bin/c1541", "-format", "multi,01"]
    assert window.statuses[-1] == 'C64: multi.d64 written; LOAD"multi",8,1'


def test_the_monitor_port() -> None:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        taken = busy.getsockname()[1]
        assert dbg.monitor_port(taken) is None
        free = dbg.monitor_port(0)
        assert free is not None and free != taken
    assert dbg.monitor_port(taken) == taken  # free again


def test_a_busy_monitor_port_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second VICE listening on the configured port: no attaching to it."""
    ctx, window, _, c64 = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    FakeVice.started.clear()
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        ctx.settings.own["monitor_port"] = port
        c64.debugger.launch(build_for(tmp_path))
        ctx.drain()
        ctx.drain()
    assert FakeVice.started == [] and ctx.dbg.calls == []
    assert c64.debugger.session is None
    assert f"port {port} is in use" in window.errors[-1]


def test_a_huge_listing_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, _, c64 = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    monkeypatch.setattr(dbg, "MAX_LISTING", 10)
    FakeVice.started.clear()
    c64.debugger.launch(build_for(tmp_path))
    ctx.drain()
    assert FakeVice.started == [] and c64.debugger.session is None
    assert window.errors[-1].startswith("C64: could not read the listing:")
