"""C files on a fake editor: which files are C64 code, the build with stand-in cc65 / ca65 /
ld65, the check on save, hover and completion from a header index, Set Up C Project, New C
Program, and a C debug session with a stand-in backend."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from c64_asm import assemblers as asm
from c64_asm import cc65, cheaders, csupport
from c64_asm import debugger as dbg
from c64_asm import main as plugin
from tests.fakes import FakeWindow

from .test_cheaders import CHIP_H, IO_H, MACHINE_H
from .test_dbgfile import SMALL
from .test_debugger import FakeVice, Marks
from .test_plugin import Ctx

MAIN_C = "#include <c64.h>\n\nint main(void)\n{\n    VIC.bordercolor = 0xD020;\n    return 0;\n}\n"


class Window(FakeWindow):
    def __init__(self, root: Path | None = None) -> None:
        super().__init__(root)
        self.panels: list[tuple[list[api.QuickItem], Callable[[api.QuickItem], None]]] = []
        self.opened: list[Path] = []

    def quick_panel(
        self,
        items: Sequence[api.QuickItem],
        on_select: Callable[[api.QuickItem], None],
        *,
        placeholder: str = "",
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        self.panels.append((list(items), on_select))

    def open_file(self, path: str | Path, **kw: Any) -> None:
        self.opened.append(Path(path))


def start(
    tmp_path: Path,
    text: str = MAIN_C,
    name: str = "main.c",
    project: dict | None = None,
    **settings: Any,
) -> tuple[Ctx, Window, Marks, plugin.C64]:
    window = Window(tmp_path)
    path = tmp_path / name
    path.write_text(text)
    view = Marks(text, path)
    window._views.append(view)
    ctx = Ctx(window, settings, project)  # type: ignore[arg-type]
    ctx.is_trusted = lambda path=None: True  # type: ignore[attr-defined]  # editor 0.6.0
    plugin.activate(ctx)
    c64 = plugin.PLUGIN
    assert c64 is not None
    return ctx, window, view, c64


def run(ctx: Ctx, window: Window, view: Any, command: str) -> None:
    ctx._commands.registered[f"c64_asm.{command}"].fn(api.CommandContext(window, view, "key"))


# -- which C files --------------------------------------------------------------------------------
def test_a_c64_file_gets_the_keys(tmp_path: Path) -> None:
    ctx, _, view, c64 = start(tmp_path)
    assert ("c64_asm.file", True) in ctx.contexts and c64.c.is_c64(view)
    other = Marks("#include <stdio.h>\nint main(void){return 0;}\n", tmp_path / "plain.c")
    ctx.events.emit(api.Event("file_opened", view=other))  # type: ignore[attr-defined]
    assert ctx.contexts[-1] == ("c64_asm.file", False) and not c64.c.is_c64(other)
    assert c64.c.hover(other, 3) is None and c64.c.complete(other, 3) is None


@pytest.mark.parametrize(("mode", "c64_code", "plain"), [("always", True, True),
                                                         ("never", False, False)])  # fmt: skip
def test_the_c_files_setting(tmp_path: Path, mode: str, c64_code: bool, plain: bool) -> None:
    _, _, view, c64 = start(tmp_path, c_files=mode)
    other = Marks("int x;\n", tmp_path / "plain.c")
    assert c64.c.is_c64(view) is c64_code and c64.c.is_c64(other) is plain


def test_a_folder_set_up_for_cc65_counts(tmp_path: Path) -> None:
    (tmp_path / "compile_flags.txt").write_text("-xc\n-D__CC65__=0x320\n")
    ctx, _, view, c64 = start(tmp_path, text="int helper(void) { return 1; }\n", name="util.c")
    assert not c64.c.is_c64(view)
    ctx.drain()  # the folder is checked in a worker
    assert c64.c.is_c64(view) and ctx.contexts[-1] == ("c64_asm.file", True)


def test_a_parent_folder_set_up_for_cc65_counts(tmp_path: Path) -> None:
    (tmp_path / ".clangd").write_text("# cc65 (__CC65__)\n")
    (tmp_path / "src").mkdir()
    ctx, _, view, c64 = start(tmp_path, text="int helper(void) { return 1; }\n", name="src/u.c")
    ctx.drain()
    assert c64.c.is_c64(view)
    # outside the project folder only the file's own folder counts
    assert csupport.marked(tmp_path / "src", tmp_path)
    assert not csupport.marked(tmp_path / "src", tmp_path / "src")
    assert not csupport.marked(tmp_path / "src")


def test_the_headers_are_read_again_after_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _, _, c64 = start(tmp_path)
    monkeypatch.setattr(csupport.cc65, "find_suite", lambda name, **kw: "cl65 not found")
    c64.c.reset()
    c64.c.ensure_index()
    ctx.drain()
    assert c64.c.index_error == "cl65 not found"
    calls: list[str] = []
    monkeypatch.setattr(csupport.cc65, "find_suite", lambda name, **kw: calls.append(name) or "x")
    c64.c.ensure_index()
    ctx.drain()
    assert calls == []  # not straight away
    c64.c.index_failed -= csupport.INDEX_RETRY
    c64.c.ensure_index()
    ctx.drain()
    assert calls == ["cl65"]


# -- building -------------------------------------------------------------------------------------
class Done:
    def __init__(self, code: int = 0, out: str = "") -> None:
        self.returncode, self.stdout, self.stderr = code, out, ""


def fake_suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    home = tmp_path / "cc65home"
    asked: list[str] = []

    def find(name: str, **kw: Any) -> cc65.Suite:
        asked.append(name)
        return cc65.Suite("/x/cc65", "/x/ca65", "/x/ld65", home)

    monkeypatch.setattr(csupport.cc65, "find_suite", find)
    return asked


def fake_tools(
    monkeypatch: pytest.MonkeyPatch, fail: dict[str, Done] | None = None
) -> list[list[str]]:
    ran: list[list[str]] = []

    def go(argv: list[str], **kw: Any) -> Done:
        ran.append(argv)
        tool = Path(argv[0]).name
        if fail and tool in fail:
            return fail[tool]
        out = Path(argv[argv.index("-o") + 1])
        out.write_bytes(b"\x01\x08" if out.suffix == ".prg" else b"")
        if tool == "ld65":
            for flag in ("--dbgfile", "-Ln", "-m"):
                Path(argv[argv.index(flag) + 1]).write_text("")
        return Done()

    monkeypatch.setattr(csupport.subprocess, "run", go)
    return ran


def test_build_and_run_a_c_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "fast.s").write_text("rts\n")
    ctx, window, view, _ = start(tmp_path, vice="x64sc")
    fake_suite(tmp_path, monkeypatch)
    ran = fake_tools(monkeypatch)
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: f"/bin/{n}")
    started: list[list[str]] = []

    class Popen:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            started.append(argv)

        def poll(self) -> None:
            return None

    monkeypatch.setattr(plugin.subprocess, "Popen", Popen)
    run(ctx, window, view, "run")
    ctx.drain()
    assert [Path(a[0]).name for a in ran] == ["cc65", "ca65", "ca65", "ld65"]
    build = tmp_path / "build"
    assert ran[0][-1] == str(tmp_path / "main.c") and ran[2][-1] == str(tmp_path / "fast.s")
    assert any(s == "C64: main.prg built (2 bytes, cc65)" for s in window.statuses)
    assert started[0][0] == "/bin/x64sc" and started[0][-1] == str(build / "main.prg")
    assert started[0][started[0].index("-moncommands") + 1] == str(build / "main.lbl")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["build", "fast.s", "main.c"]


def test_c_build_errors_become_diagnostics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view, c64 = start(tmp_path)
    fake_suite(tmp_path, monkeypatch)
    out = f"{tmp_path / 'main.c'}(5): Error: Undefined symbol: 'VIX'\n"
    ran = fake_tools(monkeypatch, {"cc65": Done(1, out)})
    run(ctx, window, view, "build")
    ctx.drain()
    assert len(ran) == 1  # the steps stop at the first failure
    (items,) = c64.diagnostics.items.values()  # type: ignore[attr-defined]
    assert items[0].message == "Undefined symbol: 'VIX'" and items[0].line == 4
    assert window.statuses[-1] == "C64: build failed — Undefined symbol: 'VIX'"


def test_c_programs_come_from_the_user_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = {"cl65": "./evil-cl65", "cc65_args": ["--evil"], "ld65_args": ["--worse"]}
    ctx, window, view, _ = start(tmp_path, project=project, cc65_args=["-DMINE"])
    asked = fake_suite(tmp_path, monkeypatch)
    ran = fake_tools(monkeypatch)
    run(ctx, window, view, "build")
    ctx.drain()
    assert set(asked) == {"cl65"} and "-DMINE" in ran[0]  # the build and the header index
    assert not any("--evil" in a or "--worse" in a for a in ran)
    ignored = [s for s in window.statuses if "from the project settings ignored" in s]
    assert len(ignored) == 3


def test_a_symbolic_link_c_output_is_not_written_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "build" / "obj").mkdir(parents=True)
    target = tmp_path / "precious.txt"
    target.write_text("keep")
    try:
        (tmp_path / "build" / "main.dbg").symlink_to(target)
    except OSError:
        pytest.skip("no symbolic links here (Windows without the right)")
    ctx, window, view, _ = start(tmp_path)
    fake_suite(tmp_path, monkeypatch)
    ran = fake_tools(monkeypatch)
    run(ctx, window, view, "build")
    ctx.drain()
    assert ran == [] and "main.dbg is a symbolic link" in window.errors[-1]
    assert target.read_text() == "keep"


def test_a_bad_optimisation_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view, _ = start(tmp_path, cc65_optimize="-O3")
    fake_suite(tmp_path, monkeypatch)
    ran = fake_tools(monkeypatch)
    run(ctx, window, view, "build")
    ctx.drain()
    assert ran == [] and "c64_asm.cc65_optimize" in window.errors[-1]


# -- the check on save --------------------------------------------------------------------------
def test_check_on_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(csupport, "CHECK_DELAY", 0)
    ctx, _, view, c64 = start(tmp_path)
    fake_suite(tmp_path, monkeypatch)
    main = tmp_path / "main.c"
    out = f"{main}(5): Warning: Constant is long\n/usr/include/x.h(1): Error: elsewhere\n"
    ran: list[list[str]] = []
    monkeypatch.setattr(csupport.subprocess, "run",
                        lambda argv, **kw: ran.append(argv) or Done(0, out))  # fmt: skip
    for _ in range(3):  # three saves in a row: one check
        ctx.events.emit(api.Event("file_saved", view=view, path=main))  # type: ignore[attr-defined]
    ctx.drain()  # the waits
    ctx.drain()  # the check
    assert len(ran) == 1 and ran[0][0] == "/x/cc65" and ran[0][-1] == str(main)
    items = c64.diagnostics.items[str(main.resolve())]  # type: ignore[attr-defined]
    assert [(d.message, d.severity, d.line) for d in items] == [("Constant is long", "warning", 4)]


def test_no_check_when_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, view, _ = start(tmp_path, c_check_on_save=False)
    ctx.events.emit(api.Event("file_saved", view=view))  # type: ignore[attr-defined]
    assert not [p for p in ctx.pending if not callable(p.work)]


def save_and_check(ctx: Ctx, view: Any, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Save ``view`` and let the debounced check run; the cc65 runs."""
    monkeypatch.setattr(csupport, "CHECK_DELAY", 0)
    ran: list[list[str]] = []
    monkeypatch.setattr(csupport.subprocess, "run",
                        lambda argv, **kw: ran.append(argv) or Done(0, ""))  # fmt: skip
    ctx.events.emit(api.Event("file_saved", view=view, path=view.path))  # type: ignore[attr-defined]
    ctx.drain()
    ctx.drain()
    return ran


def test_a_project_cannot_turn_the_check_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """c64_asm.c_check_on_save runs cc65 by itself: read from the user settings only (editor
    0.5.0 has no "scope": "machine"), a project's value is ignored."""
    ctx, window, view, _ = start(tmp_path, project={"c_check_on_save": True},
                                 c_check_on_save=False)  # fmt: skip
    fake_suite(tmp_path, monkeypatch)
    assert save_and_check(ctx, view, monkeypatch) == []
    assert any("c64_asm.c_check_on_save from the project" in s for s in window.statuses)


@pytest.mark.parametrize(("trusted", "runs"), [(None, False), (True, True), (False, False)])
def test_the_check_on_save_needs_a_trusted_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trusted: bool | None, runs: bool
) -> None:
    """Like KickAssembler: with ctx.is_trusted (editor 0.6.0) no check in an untrusted
    folder, nor on an older editor (no trust to ask)."""
    ctx, _, view, _ = start(tmp_path)
    asked: list[Any] = []
    if trusted is None:
        ctx.is_trusted = None  # type: ignore[assignment]  # an editor before 0.6.0
    else:
        ctx.is_trusted = lambda path=None: asked.append(path) or trusted  # type: ignore[attr-defined]
    fake_suite(tmp_path, monkeypatch)
    ran = save_and_check(ctx, view, monkeypatch)
    assert bool(ran) is runs
    if trusted is not None:
        assert view.path in asked


def test_the_check_on_save_without_cc65s_library_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No library folder: nothing runs, and why is said once."""
    ctx, window, view, _ = start(tmp_path)
    monkeypatch.setattr(csupport.cc65, "library_home", lambda _exe: None)
    monkeypatch.setattr(csupport.cc65.asm, "find_program", lambda n, **kw: n)
    assert save_and_check(ctx, view, monkeypatch) == []
    assert save_and_check(ctx, view, monkeypatch) == []
    said = [s for s in window.statuses if s.startswith("C64: no cc65 check on save")]
    assert len(said) == 1 and "CC65_HOME" in said[0]


def test_no_c_build_without_cc65s_library_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, window, view, _ = start(tmp_path)
    monkeypatch.setattr(csupport.cc65, "library_home", lambda _exe: None)
    monkeypatch.setattr(csupport.cc65.asm, "find_program", lambda n, **kw: n)
    ran = fake_tools(monkeypatch)
    run(ctx, window, view, "build")
    ctx.drain()
    assert ran == [] and "CC65_HOME" in window.errors[-1] and "c64_asm.cl65" in window.errors[-1]


def test_every_output_is_checked_for_a_link(tmp_path: Path) -> None:
    """An -o in the user's ld65_args (after the plugin's) is checked as well."""
    step = ["/x/ld65", "-o", "/b/a.prg", "-vm", "-o", "/b/other.prg", "x.o"]
    assert csupport._outputs_of(step) == [Path("/b/a.prg"), Path("/b/other.prg")]
    assert csupport._outputs_of(["/x/cc65", "-o"]) == []


# -- hover and completion ------------------------------------------------------------------------
def with_index(c64: plugin.C64) -> None:
    index = cheaders.Index()
    sizes: dict[str, int] = {}
    for name, text in (("machine.h", MACHINE_H), ("_chip.h", CHIP_H), ("io.h", IO_H)):
        cheaders.parse_header(text, name, index, sizes)
    c64.c.index = index


def test_hover(tmp_path: Path) -> None:
    text = (
        '#include <c64.h>\nvoid f(void) {\n    CHIP.ctrl = COLOR_NAVY;\n    say("x");\n'
        "    POKE(0xD020, 1); /* COLOR_BLUE */\n}\n"
    )
    ctx, _, view, c64 = start(tmp_path, text=text)
    hover = ctx.hovers[1]
    assert hover(view, text.index("ctrl")) is None  # no index yet: it is being read
    with_index(c64)
    h = hover(view, text.index("ctrl") + 1)
    assert h.markdown.startswith("**CHIP.ctrl** · $D004 · 53252")
    assert "struct __chip: Control register" in h.markdown and "VIC-II: sprite 2 X" in h.markdown
    assert view.substr(h.region) == "CHIP.ctrl"
    h = hover(view, text.index("CHIP") + 1)
    assert "`struct __chip` at $D000" in h.markdown
    assert view.substr(h.region) == "CHIP"
    h = hover(view, text.index("COLOR_NAVY") + 2)
    assert "#define COLOR_NAVY COLOR_BLUE" in h.markdown and "As a colour: blue" in h.markdown
    h = hover(view, text.index("say") + 1)
    assert "void __fastcall__ say" in h.markdown and "*io.h* (cc65)" in h.markdown
    h = hover(view, text.index("0xD020") + 3)
    assert "$D020 · 53280" in h.markdown and "border color" in h.markdown
    assert hover(view, text.index("COLOR_BLUE */")) is None  # in a comment


def test_completion(tmp_path: Path) -> None:
    text = "#include <c64.h>\nvoid f(void) {\n    CHIP.c\n    COL\n    waitr\n}\n"
    ctx, _, view, c64 = start(tmp_path, text=text)
    complete, kwargs = ctx.completions[1]
    assert kwargs["trigger_characters"] == ["."]
    with_index(c64)
    pos = text.index("CHIP.c") + 6
    items = complete(view, pos)
    assert [(i.label, i.detail) for i in items] == [("ctrl", "$D004"), ("colors", "$D007")]
    assert items[0].replace == api.Region(pos - 1, pos)
    pos = text.index("COL") + 3
    labels = [i.label for i in complete(view, pos)]
    assert labels == ["COLOR_BLACK", "COLOR_BLUE", "COLOR_NAVY"]
    pos = text.index("waitr") + 5
    (snippet,) = complete(view, pos)
    assert snippet.kind == "snippet" and "VIC.rasterline" in (snippet.insert_text or "")
    # a member of the user's own struct: nothing from the headers
    pos = text.index("}")
    view.insert(pos, "s.co")
    assert complete(view, pos + 4) == []


# -- Set Up C Project / New C Program --------------------------------------------------------------
def test_set_up_c_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view, c64 = start(tmp_path, text="int x;\n", name="util.c")
    fake_suite(tmp_path, monkeypatch)
    monkeypatch.setattr(csupport, "cc65_version", lambda exe: 0x320)
    run(ctx, window, view, "setup_c_project")
    ctx.drain()  # find cc65, make the text
    ctx.drain()  # write it
    flags = (tmp_path / "compile_flags.txt").read_text()
    assert f"-isystem{tmp_path / 'cc65home' / 'include'}" in flags and "-D__CC65__=0x320" in flags
    assert "-ferror-limit=0" in flags
    clangd = (tmp_path / ".clangd").read_text()
    assert "array_incomplete_or_sizeless_type" in clangd and csupport.cc65.MARKER in clangd
    assert c64.c.is_c64(view) and "compile_flags.txt, .clangd written" in window.statuses[-1]
    # again: the same text, nothing asked
    run(ctx, window, view, "setup_c_project")
    ctx.drain()
    assert window.panels == [] and "already set up" in window.statuses[-1]
    # another file there: asked first; keeping it writes nothing
    (tmp_path / "compile_flags.txt").write_text("-DMINE\n")
    run(ctx, window, view, "setup_c_project")
    ctx.drain()
    items, choose = window.panels[-1]
    choose(items[1])
    ctx.drain()
    assert (tmp_path / "compile_flags.txt").read_text() == "-DMINE\n"
    choose(items[0])
    ctx.drain()
    assert (tmp_path / "compile_flags.txt").read_text() == flags
    # one file missing, the other different: keeping writes only the missing one
    (tmp_path / ".clangd").unlink()
    (tmp_path / "compile_flags.txt").write_text("-DMINE\n")
    run(ctx, window, view, "setup_c_project")
    ctx.drain()
    items, choose = window.panels[-1]
    assert items[0].text == "Replace compile_flags.txt"
    choose(items[1])
    ctx.drain()
    assert (tmp_path / "compile_flags.txt").read_text() == "-DMINE\n"
    assert (tmp_path / ".clangd").read_text() == clangd


def test_set_up_refuses_a_symbolic_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep")
    try:
        (tmp_path / "compile_flags.txt").symlink_to(target)
    except OSError:
        pytest.skip("no symbolic links here (Windows without the right)")
    ctx, window, view, _ = start(tmp_path)
    fake_suite(tmp_path, monkeypatch)
    monkeypatch.setattr(csupport, "cc65_version", lambda exe: None)
    run(ctx, window, view, "setup_c_project")
    ctx.drain()
    assert "symbolic link" in window.errors[-1] and target.read_text() == "keep"


def test_new_c_program(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    ctx, window, view, _ = start(tmp_path, text="int x;\n", name="other.c")
    window._root = proj
    run(ctx, window, view, "new_c_program")
    ctx.drain()
    assert (proj / "main.c").read_text() == cc65.STARTER and window.opened == [proj / "main.c"]
    (proj / "main.c").write_text("mine\n")
    run(ctx, window, view, "new_c_program")
    ctx.drain()
    assert (proj / "main.c").read_text() == "mine\n"  # never replaced
    assert window._views[-1].text() == cc65.STARTER and "exists" in window.statuses[-1]


# -- debugging C ----------------------------------------------------------------------------------
def c_build(tmp_path: Path) -> asm.Build:
    out = tmp_path / "build"
    (out / "obj").mkdir(parents=True, exist_ok=True)
    (out / "obj" / "game.c.s").write_text("\n" * 30)
    (out / "game.prg").write_bytes(b"\x01\x08")
    (out / "game.lbl").write_text("al C:0810 ._f\n")
    (out / "game.dbg").write_text(SMALL)
    (tmp_path / "sub.s").write_text("\n" * 3)
    return asm.Build("cc65", [], out / "game.prg", out / "game.lbl", None, tmp_path / "game.c",
                     debug_info=out / "game.dbg")  # fmt: skip


def test_a_c_debug_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _, view, c64 = start(tmp_path, text="#include <c64.h>\n" + "\n" * 11, name="game.c")
    monkeypatch.setattr(dbg.asm, "find_program", lambda n: f"/bin/{n}")
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    at = view.line_region(8).a  # line 9: two pieces, the first at $081F
    view.set_selections([api.Region(at, at)])
    c64.debugger.toggle_breakpoint(view)
    c64.debugger.launch(c_build(tmp_path))
    ctx.drain()  # the debug file, read in a worker
    ctx.drain()  # connect, breakpoints, watchpoints, lines, autostart, pause, resume
    backend = ctx.dbg
    assert [m for m, _ in backend.calls] == [
        "connect", "breakpoints", "watchpoints", "lines", "autostart", "pause", "resume",
    ]  # fmt: skip
    assert [i["address"] for i in backend.calls[1][1]["items"]] == [0x81F]
    assert [0x829, 0x82C, 4] in backend.calls[3][1]["ranges"]
    backend.state_answer = {
        "registers": {"PC": 0x82A, "A": 0, "X": 0, "Y": 0, "SP": 0xF0, "FL": 0},
        "memory": {"start": 0x0400, "bytes": "20"},
        "code": {"start": 0x82A, "bytes": "eaea"},
        "variables": ["0800", "05", "4849"],
    }
    backend.event({"kind": "resumed", "pc": 0xFD75})
    backend.event({"kind": "stopped", "pc": 0x82A})
    ctx.drain()
    state_call = backend.calls[-1]
    assert state_call[0] == "state" and state_call[1]["variables"] == [
        [0x900, 2], [0xA00, 1], [0xA01, 2],
    ]  # fmt: skip
    state = ctx.panes["debug"].posted[-1]
    assert state["where"] == {"file": "game.c", "line": 9}
    assert [(v["name"], v["value"]) for v in state["variables"]] == [
        ("total", "8 ($0008)"), ("counter", "5 ($05)"), ("buf", "18760 ($4948)"),
    ]  # fmt: skip
    assert view.marks[dbg.PC_KEY] == [8]
    # F10 / F11 / Shift+F11 step by C lines, Ctrl+F11 by an instruction
    for command, call in [
        ("step_over", ("c_step", {"mode": "over"})),
        ("step_into", ("c_step", {"mode": "into"})),
        ("step_out", ("c_step", {"mode": "out"})),
        ("step_instruction", ("step", {"over": False})),
    ]:
        run(ctx, ctx.window, view, command)  # type: ignore[arg-type]
        ctx.drain()
        assert backend.calls[-1] == call
    ctx.panes["debug"].send({"kind": "instruction"})
    ctx.drain()
    assert backend.calls[-1] == ("step", {"over": False})
    c64.debugger.stop()
    ctx.drain()


def test_a_missing_debug_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, window, _, c64 = start(tmp_path, name="game.c")
    b = c_build(tmp_path)
    os.remove(b.debug_info)  # type: ignore[arg-type]
    c64.debugger.launch(b)
    assert "no debug file" in window.errors[-1] and c64.debugger.session is None
