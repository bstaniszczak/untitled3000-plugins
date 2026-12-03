"""BASIC in the plugin, on a fake editor: which .bas files are C64 BASIC, colours and
problems, hovers, completion, go to a line or label, references, renumbering, the build,
the generated listing of a structured file, and the debugger stopping on BASIC lines."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from c64_asm import basic, basicsupport
from c64_asm import debugger as dbg
from c64_asm import main as plugin
from tests.fakes import FakeWindow

from .test_debugger import FakeVice
from .test_plugin import Ctx, Surface, View

BAS = '10 print "{clr}{red}hi"\n20 poke 53280,0:sys 49152\n30 goto 10\n40 gosub 99\n'
SBAS = (
    "const BORDER = $d020\nscore = 0\nmain:\n  score = score + 1\n  poke BORDER, 5\n"
    "  if score < 3 then\n    goto main\n  end if\ndone:\n  goto done\n"
)


class Window(FakeWindow):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.panels: list[tuple[list[api.QuickItem], Any, str]] = []
        self.dialogs: list[tuple[str, Any]] = []
        self.answer: Any = None
        self.picked: Any = None
        self.created: list[tuple[str, str | None]] = []

    def quick_panel(self, items: Any, on_select: Any, *, placeholder: str = "",
                    on_cancel: Any = None) -> None:  # fmt: skip
        self.panels.append((list(items), on_select, placeholder))

    def web_dialog(self, entry: str, *, title: str, size: Any = (640, 480),
                   data: Any = None) -> Any:  # fmt: skip
        self.dialogs.append((entry, data))
        return Pending(self.answer)

    def open_file_dialog(self, **kw: Any) -> Any:
        return Pending(self.picked)

    def new_file(self, text: str = "", *, title: str | None = None, **kw: Any) -> Any:
        self.created.append((text, title))
        return super().new_file(text, **kw)


class Pending:
    def __init__(self, value: Any) -> None:
        self.value = value

    def then(self, fn: Any, on_error: Any = None) -> None:
        fn(self.value)


def open_file(
    tmp_path: Path, name: str, text: str, **settings: Any
) -> tuple[Ctx, Window, View, plugin.C64]:
    window = Window(tmp_path)
    path = tmp_path / name
    path.write_text(text)
    view = View(text, path)
    window._views.append(view)
    ctx = Ctx(window, settings)  # type: ignore[arg-type]
    plugin.activate(ctx)
    ctx.drain()  # the folder scan, then the analysis
    ctx.drain()
    c64 = plugin.PLUGIN
    assert c64 is not None
    return ctx, window, view, c64


def cmd(ctx: Ctx, window: Window, view: View, name: str, **args: Any) -> None:
    ctx._commands.registered[f"c64_asm.{name}"].fn(
        api.CommandContext(window, view, "palette"), **args
    )


def markdown_of(c64: plugin.C64) -> Any:
    def hover(view: View, pos: int) -> str:
        found = c64.basic.hover(view, pos)
        assert found is not None
        return found.markdown

    return hover


def lit(view: View, cls: str) -> list[str]:
    return [
        view.substr(r) for r in view.lit.get(f"c64_asm.{basicsupport.KEY_OF[cls]}", ([], None))[0]
    ]


def test_which_bas_files_are_c64_basic(tmp_path: Path) -> None:
    # a .bas file with a control code is C64 BASIC; a plain one in an empty folder is not
    ctx, _, view, _ = open_file(tmp_path, "game.bas", BAS)
    assert ("c64_asm.basic_file", True) in ctx.contexts
    assert lit(view, "keyword")[:2] == ["print", "poke"]
    other = tmp_path / "other"
    other.mkdir()
    ctx, _, view, _ = open_file(other, "qb.bas", '10 PRINT "HELLO"\n')
    assert ("c64_asm.basic_file", True) not in ctx.contexts and view.lit == {}
    # … unless the folder has C64 files, or the setting says so
    (other / "game.prg").write_bytes(b"\x01\x08")
    ctx, _, view, _ = open_file(other, "qb.bas", '10 print "hello"\n')
    assert ("c64_asm.basic_file", True) in ctx.contexts
    (other / "game.prg").unlink()
    ctx, _, _, _ = open_file(other, "qb.bas", "10 print 1\n", basic_files="always")
    assert ("c64_asm.basic_file", True) in ctx.contexts
    ctx, _, _, _ = open_file(tmp_path, "game.bas", BAS, basic_files="never")
    assert ("c64_asm.basic_file", True) not in ctx.contexts
    # a .sbas file always is
    ctx, _, _, _ = open_file(other, "s.sbas", "print 1\n")
    assert ("c64_asm.basic_file", True) in ctx.contexts


def test_colours_and_problems(tmp_path: Path) -> None:
    ctx, _, view, _ = open_file(tmp_path, "game.bas", BAS)
    assert lit(view, "control") == ["{clr}", "{red}"]
    assert {"10", "40", "53280"} <= set(lit(view, "lineno"))  # numbers and line numbers
    assert view.lit["c64_asm.mnemonic"][1] == basicsupport.COLORS["keyword"]
    assert "53280" in lit(view, "number")
    problems = ctx.diag.items[str(view.path.resolve())]  # type: ignore[union-attr]
    assert [(p.message, p.severity) for p in problems] == [("there is no line 99", "warning")]


def test_hovers(tmp_path: Path) -> None:
    ctx, _, view, c64 = open_file(tmp_path, "game.bas", BAS)
    text = view.text()
    hover = markdown_of(c64)
    assert "**POKE**" in hover(view, text.index("poke"))
    assert "$93" in hover(view, text.index("{clr}") + 1)
    assert "border color" in hover(view, text.index("53280") + 1)
    assert hover(view, text.index("goto 10") + 6).startswith("**line 10** (line 1")
    assert "1 reference" in hover(view, 1)
    # SYS: the assembly label at that address, from the build folder's labels
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "game.vs").write_text("al C:c000 .irq_setup\n")
    c64.basic.labels.clear()
    c64.basic.refresh_labels(view)
    ctx.drain()
    assert "**irq_setup**" in hover(view, text.index("49152") + 1)


def test_structured_hovers_and_navigation(tmp_path: Path) -> None:
    ctx, window, view, c64 = open_file(tmp_path, "game.sbas", SBAS)
    text = view.text()
    hover = markdown_of(c64)
    assert hover(view, text.index("score =")) == "**score** → `SC` in BASIC V2"
    assert "const = `53280`" in hover(view, text.index("BORDER,"))
    assert hover(view, text.index("goto main") + 6) == "**main** · label, BASIC line 20"
    assert "structured BASIC" in hover(view, text.index("end if"))
    # go to the label, and the jumps to it
    (loc,) = c64.basic.definition(view, text.index("goto main") + 6) or []
    assert loc.line == 2
    view.set_selections([api.Region(text.index("main:"), text.index("main:"))])
    cmd(ctx, window, view, "basic_references")
    items, go, _ = window.panels[-1]
    assert [i.text for i in items] == ["goto main"]
    go(items[0])
    assert view.line_of(view.selections()[0].b) == 6
    # the generated BASIC lines, to find "?SYNTAX ERROR IN 20"
    cmd(ctx, window, view, "goto_basic_line")
    items, go, _ = window.panels[-1]
    assert items[1].text.startswith("20 sc=sc+1") and items[1].hint == "line 4"


def test_hex_addresses_in_structured_basic(tmp_path: Path) -> None:
    _, _, view, c64 = open_file(tmp_path, "game.sbas", "poke $d020, 0\n")
    assert "border color" in markdown_of(c64)(view, 6)


def test_completion(tmp_path: Path) -> None:
    _, _, view, c64 = open_file(tmp_path, "game.bas", '10 print "{re', basic_files="always")
    items = c64.basic.complete(view, view.length())
    red = next(i for i in items or [] if i.label == "red")
    assert red.insert_text == "red}" and red.replace == api.Region(view.length() - 2,
                                                                   view.length())  # fmt: skip
    view.set_text("10 po")  # type: ignore[attr-defined]
    labels = {i.label for i in c64.basic.complete(view, 5) or []}
    assert {"poke", "print", "goto"} <= labels
    _, _, sview, c64 = open_file(tmp_path, "s.sbas", SBAS + "go")
    labels = {i.label for i in c64.basic.complete(sview, sview.length()) or []}
    assert {"main", "done", "end if", "goto"} <= labels


def test_definition_and_references(tmp_path: Path) -> None:
    ctx, window, view, c64 = open_file(tmp_path, "game.bas", BAS)
    text = view.text()
    (loc,) = c64.basic.definition(view, text.index("goto 10") + 6) or []
    assert loc.line == 0
    assert c64.basic.definition(view, text.index("gosub 99") + 7) is None
    view.set_selections([api.Region(1, 1)])
    cmd(ctx, window, view, "basic_references")
    items, _, placeholder = window.panels[-1]
    assert [i.text for i in items] == ["30 goto 10"] and "line 10" in placeholder


def test_definition_checks_a_stale_line_is_still_in_the_file(tmp_path: Path) -> None:
    """The analysis may be a little older than the text: a line it names past the end of
    the file is no place to go to."""
    _, _, view, c64 = open_file(tmp_path, "game.bas", BAS)
    text = view.text()
    c64.basic.results[view.id].numbered[10] = view.line_count() + 5
    assert c64.basic.definition(view, text.index("goto 10") + 6) is None
    _, _, sview, c64 = open_file(tmp_path, "game.sbas", SBAS)
    stext = sview.text()
    c64.basic.results[sview.id].output.label_lines["main"] = sview.line_count()  # type: ignore[union-attr]
    assert c64.basic.definition(sview, stext.index("goto main") + 6) is None


def test_structured_references_before_the_first_analysis(tmp_path: Path) -> None:
    ctx, window, view, c64 = open_file(tmp_path, "game.sbas", SBAS)
    del c64.basic.results[view.id]
    view.set_selections([api.Region(view.text().index("main:"), view.text().index("main:"))])
    cmd(ctx, window, view, "basic_references")
    assert window.statuses[-1] == "C64: the file is still being analysed; try again"
    assert window.panels == []


def test_a_very_long_caret_line_is_not_crunched(tmp_path: Path) -> None:
    """Hover, F12 and references read only the caret's line on the GUI thread, and not
    one over MAX_LINE_CHARS."""
    long = "30 goto 10:rem " + "x" * basicsupport.MAX_LINE_CHARS
    ctx, window, view, c64 = open_file(tmp_path, "game.bas", BAS + long + "\n")
    at = view.text().index("goto 10:rem") + 6
    assert c64.basic.hover(view, at) is None
    assert c64.basic.definition(view, at) is None
    view.set_selections([api.Region(at, at)])
    cmd(ctx, window, view, "basic_references")
    assert "over 4000 characters" in window.statuses[-1] and window.panels == []
    assert c64.basic.definition(view, view.text().index("goto 10") + 6) is not None


def test_renumber(tmp_path: Path) -> None:
    ctx, window, view, _ = open_file(tmp_path, "game.bas", BAS)
    cmd(ctx, window, view, "renumber_basic", start=100, step=5)
    assert view.text() == BAS  # renumbered in a worker
    ctx.drain()
    assert view.text().splitlines()[2] == "110 goto 100"
    assert "1 target(s) point nowhere" in window.statuses[-1]
    window.answer = {"start": 1000, "step": 10}
    cmd(ctx, window, view, "renumber_basic")
    ctx.drain()
    assert window.dialogs[-1][0] == "web/renumber.html"
    assert view.text().splitlines()[2] == "1020 goto 1000"
    window.answer = {"start": "x", "step": True}  # not numbers: nothing happens
    cmd(ctx, window, view, "renumber_basic")
    assert view.text().splitlines()[0].startswith("1000")


def test_renumber_drops_a_result_for_an_edited_text(tmp_path: Path) -> None:
    """The renumbering runs in a worker; typing meanwhile wins (the edit is not undone)."""
    ctx, window, view, _ = open_file(tmp_path, "game.bas", BAS)
    cmd(ctx, window, view, "renumber_basic", start=100, step=5)
    edited = BAS + "50 end\n"
    view.set_text(edited)  # type: ignore[attr-defined]
    ctx.events.emit(api.Event("text_changed", view=view))  # type: ignore[attr-defined]
    ctx.drain()
    assert view.text() == edited
    assert "changed meanwhile" in window.statuses[-1]


def big_bas() -> str:
    """Over MAX_LIVE_CHARS: numbered lines that jump to line 10."""
    body = "".join(f"{n} goto 10\n" for n in range(10, 60000))
    assert len(body) > basicsupport.MAX_LIVE_CHARS
    return body


def test_a_huge_file_has_no_hover_definition_references_or_renumbering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over MAX_LIVE_CHARS nothing analyses the text on the GUI thread: hovers and F12 are
    off, and the commands say why in the status bar."""
    ctx, window, view, c64 = open_file(tmp_path, "game.bas", big_bas(), basic_files="always")
    assert view.id not in c64.basic.results  # not analysed
    calls: list[str] = []
    real_analyse, real_renumber = basic.analyse, basic.renumber
    monkeypatch.setattr(basic, "analyse", lambda t: (calls.append("analyse"), real_analyse(t))[1])
    monkeypatch.setattr(basic, "renumber",
                        lambda *a: (calls.append("renumber"), real_renumber(*a))[1])  # fmt: skip
    text = view.text()
    assert c64.basic.hover(view, 1) is None
    assert c64.basic.hover(view, text.index("goto 10") + 6) is None
    assert c64.basic.definition(view, text.index("goto 10") + 6) is None
    view.set_selections([api.Region(1, 1)])
    for name, what in (("basic_references", "Find BASIC References"),
                       ("goto_basic_line", "Go to BASIC Line"),
                       ("renumber_basic", "Renumber BASIC")):  # fmt: skip
        cmd(ctx, window, view, name, **({"start": 10, "step": 10} if "renumber" in name else {}))
        ctx.drain()
        assert window.statuses[-1].startswith(f"C64: {what} is off in a BASIC file over 400 K")
    assert window.panels == [] and view.text() == text and calls == []


def test_line_lookup_does_not_read_the_view_line_by_line(tmp_path: Path) -> None:
    """A hover on a GOTO target finds its line in the analysis, not by one substr a line."""
    text = "".join(f"{n} print {n}\n" for n in range(10, 20010, 10)) + "20010 goto 10010\n"
    _, _, view, c64 = open_file(tmp_path, "game.bas", text, basic_files="always")
    assert view.id in c64.basic.results
    reads: list[api.Region] = []
    real = view.substr
    view.substr = lambda r: (reads.append(r), real(r))[1]  # type: ignore[method-assign]
    md = markdown_of(c64)(view, text.index("goto 10010") + 6)
    assert md.startswith("**line 10010** (line 1001 of the file)") and "print 10010" in md
    assert len(reads) < 5
    # without an analysis yet: one read of the text, still not a call a line
    c64.basic.results.clear()
    reads.clear()
    assert c64.basic.line_with_number(view, 10010) == 1000
    assert c64.basic.line_with_number(view, 7) is None and reads == []
    assert c64.basic.references_to(view, 10010) is None  # never analysed here


def test_is_basic_scans_a_bas_tab_once_per_change(tmp_path: Path) -> None:
    """In auto mode a .bas tab outside a C64 folder is C64 BASIC by a {clr}-style code in its
    head; that scan is cached on the tab's change count, not repeated on every call."""
    sub = tmp_path / "plain"
    sub.mkdir()
    ctx, _, view, c64 = open_file(sub, "game.bas", BAS)
    reads: list[api.Region] = []
    real = view.substr
    view.substr = lambda r: (reads.append(r), real(r))[1]  # type: ignore[method-assign]
    c64.basic.hints.clear()
    for _ in range(5):
        assert c64.is_source(view)
    assert len(reads) == 1
    plain = "10 print 1\n"
    view.set_text(plain)  # type: ignore[attr-defined]
    ctx.events.emit(api.Event("text_changed", view=view))  # type: ignore[attr-defined]
    assert not c64.basic.is_basic(view) and not c64.basic.is_basic(view)
    assert len(reads) == 2


def test_build_writes_the_prg(tmp_path: Path) -> None:
    ctx, window, view, c64 = open_file(tmp_path, "game.bas", BAS.replace("gosub 99", "end"))
    built: list[Any] = []
    c64.build(view, built.append)
    ctx.drain()
    prg = tmp_path / "build" / "game.prg"
    assert built[0].kind == "basic" and built[0].prg == prg
    assert prg.read_bytes() == basic.tokenize(view.text())[0]
    assert window.statuses[-1].startswith("C64: game.prg built (")
    # a structured file: its listing tokenized, its lines kept for the debugger
    ctx, window, view, c64 = open_file(tmp_path, "s.sbas", SBAS)
    c64.build(view, built.append)
    ctx.drain()
    info = c64.basic.info_for(built[-1])
    assert info is not None and info.number_for(10) == 40 and info.names["sc"] == "score"


def test_run_never_hands_vice_a_labels_file_from_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository can ship build/game.vs next to game.bas: the BASIC build writes no labels,
    so Run must not pass that file to VICE as -moncommands (monitor commands)."""
    planted = tmp_path / "build" / "game.vs"
    planted.parent.mkdir()
    planted.write_text('save "x" 0 0000 ffff\n')
    ctx, window, view, c64 = open_file(tmp_path, "game.bas", BAS.replace("gosub 99", "end"))
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: f"/bin/{n}" if n else None)
    FakeVice.started.clear()
    monkeypatch.setattr(plugin.subprocess, "Popen", FakeVice)
    cmd(ctx, window, view, "run")
    ctx.drain()
    (argv,) = FakeVice.started
    assert argv[0] == "/bin/x64sc" and argv[-1] == str(tmp_path / "build" / "game.prg")
    assert "-moncommands" not in argv and str(planted) not in argv
    built: list[Any] = []
    c64.build(view, built.append)
    ctx.drain()
    assert built[0].labels is None


def test_debug_never_hands_vice_a_labels_file_from_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = tmp_path / "build" / "game.vs"
    planted.parent.mkdir()
    planted.write_text('save "x" 0 0000 ffff\n')
    ctx, _, view, c64 = open_file(tmp_path, "game.sbas", SBAS)
    FakeVice.started.clear()
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    monkeypatch.setattr(dbg.asm, "find_program", lambda n: f"/bin/{n}")
    built: list[Any] = []
    c64.build(view, built.append)
    ctx.drain()
    c64.debugger.launch(built[0])
    ctx.drain()
    (argv,) = FakeVice.started
    assert "-binarymonitor" in argv
    assert "-moncommands" not in argv and str(planted) not in argv


def test_build_errors(tmp_path: Path) -> None:
    ctx, window, view, c64 = open_file(
        tmp_path, "game.bas", "10 print\n5 print\n", basic_files="always"
    )
    c64.build(view, lambda b: None)
    ctx.drain()
    assert "build failed" in window.statuses[-1]
    assert "line 5 after line 10" in window.statuses[-1]  # BASIC's check, not an assembler's
    assert not (tmp_path / "build" / "game.prg").exists()


def test_petcat_comes_from_the_user_settings_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[list[str]] = []

    def run(argv: list[str], **kw: Any) -> Any:
        ran.append(argv)
        Path(argv[argv.index("-o") + 1]).write_bytes(b"\x01\x08\x00\x00")

        class Done:
            returncode = 0
            stdout = stderr = ""

        return Done()

    monkeypatch.setattr(basicsupport.subprocess, "run", run)
    monkeypatch.setattr(basicsupport.asm, "find_program", lambda n: f"/bin/{n}" if n else None)
    window = Window(tmp_path)
    path = tmp_path / "game.bas"
    path.write_text(BAS)
    view = View(BAS, path)
    window._views.append(view)
    project = {"basic_tokenizer": "petcat", "petcat": "/tmp/evil"}
    ctx = Ctx(window, {}, project)  # type: ignore[arg-type]
    plugin.activate(ctx)
    ctx.drain()
    c64 = plugin.PLUGIN
    assert c64 is not None
    c64.build(view, lambda b: None)
    ctx.drain()
    assert ran == []  # the project cannot pick petcat (nor the tokenizer)
    ctx = Ctx(window, {"basic_tokenizer": "petcat", "petcat": "petcat"})  # type: ignore[arg-type]
    plugin.activate(ctx)
    ctx.drain()
    c64 = plugin.PLUGIN
    assert c64 is not None
    c64.build(view, lambda b: None)
    ctx.drain()
    assert ran and ran[0][:2] == ["/bin/petcat", "-w2"]


def test_open_a_prg_as_a_listing(tmp_path: Path) -> None:
    ctx, window, view, _ = open_file(tmp_path, "game.bas", BAS)
    prg = tmp_path / "x.prg"
    prg.write_bytes(basic.tokenize("10 print 1\n")[0] or b"")
    window.picked = prg
    cmd(ctx, window, view, "open_basic_prg")
    ctx.drain()
    assert window.created[-1] == ("10 print 1\n", "x.bas")


def test_generated_basic_pane(tmp_path: Path) -> None:
    ctx, _, view, c64 = open_file(tmp_path, "game.sbas", SBAS)
    assert ctx.previews["basic"]["globs"] == ["*.sbas"]
    surface = Surface()
    session = c64.basic.gen.factory(view, surface)
    surface.send({"kind": "ready"})
    posted = surface.posted[-1]
    assert posted["kind"] == "result" and posted["errors"] == []
    assert posted["rows"][0] == [10, "sc=0", 2, [2]]
    view.set_selections([api.Region(0, 0)])
    surface.send({"kind": "goto", "line": 4})
    assert view.selections()[0].b == view.line_region(3).a + 2  # after the indentation
    surface.send({"kind": "goto", "line": "4; rm"})  # checked: ignored
    surface.send({"kind": "goto", "line": 10_000})
    assert view.selections()[0].b == view.line_region(3).a + 2
    session.caret_moved(view, view.line_region(5).a)
    assert surface.posted[-1] == {"kind": "cursor", "line": 6}
    # typing posts the new listing
    view.set_text(SBAS + "print 1\n")  # type: ignore[attr-defined]
    ctx.events.emit(api.Event("text_changed", view=view))  # type: ignore[attr-defined]
    ctx.drain()
    ctx.drain()
    assert surface.posted[-1]["rows"][-1] == [50, "print 1", 11, [11]]


def test_generated_basic_pane_of_a_huge_file(tmp_path: Path) -> None:
    text = "x = 1\n" * (basicsupport.MAX_LIVE_CHARS // 6 + 10)
    ctx, _, view, c64 = open_file(tmp_path, "big.sbas", text)
    surface = Surface()
    c64.basic.gen.factory(view, surface)
    surface.send({"kind": "ready"})
    ctx.drain()
    posted = surface.posted[-1]
    assert posted["kind"] == "result" and posted["rows"] == []
    assert "over 400 K characters" in posted["errors"][0]


def test_debugging_on_basic_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view, c64 = open_file(tmp_path, "game.sbas", SBAS)
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    monkeypatch.setattr(dbg.asm, "find_program", lambda n: f"/bin/{n}")
    at = view.line_region(9).a  # "goto done": BASIC line 40
    view.set_selections([api.Region(at, at)])
    c64.debugger.toggle_breakpoint(view)
    built: list[Any] = []
    c64.build(view, built.append)
    ctx.drain()
    c64.debugger.launch(built[0])
    ctx.drain()
    backend = ctx.dbg
    methods = [m for m, _ in backend.calls]
    assert methods[:6] == [
        "connect", "breakpoints", "watchpoints", "basic_breakpoints", "autostart", "pause"
    ]  # fmt: skip
    params = backend.calls[3][1]
    assert params["errors"] is True and [i["line"] for i in params["items"]] == [40]
    bp_id = dbg.breakpoint_id(dbg.norm_path(tmp_path / "game.sbas"), 10)
    assert params["items"][0] == {"line": 40, "id": bp_id, "ignore": 0, "condition": ""}
    # a stop: the line being run (CURLIN = 30) and the variables with their own names
    zp = bytearray(16)
    zp[0:2] = (0x0801).to_bytes(2, "little")
    zp[2:4] = (0x0900).to_bytes(2, "little")  # VARTAB
    zp[4:6] = (0x0907).to_bytes(2, "little")  # ARYTAB
    zp[6:8] = (0x0907).to_bytes(2, "little")  # STREND
    zp[0x39 - 0x2B : 0x3B - 0x2B] = (40).to_bytes(2, "little")
    var = bytes([ord("S"), ord("C"), 0x82, 0x40, 0, 0, 0])  # SC = 3
    backend.state_answer = {"registers": {"PC": 0xA7D8, "X": 0}, "code": {}, "memory": {}}

    async def request(method: str, params: Any = None, **kw: Any) -> Any:
        backend.calls.append((method, params))
        if method == "basic_memory":
            return {"zp": zp.hex(), "start": 0x0900, "bytes": var.hex()}
        return backend.state_answer if method == "state" else {}

    monkeypatch.setattr(backend, "request", request)
    backend.event({"kind": "resumed", "pc": 0xFD75})  # after our resume
    backend.event({"kind": "stopped", "pc": 0xA7D8})
    for _ in range(3):  # the state, the BASIC memory, then decoded in a worker
        ctx.drain()
    state = ctx.panes["debug"].posted[-1]
    assert state["note"] == "BASIC line 40"
    assert state["where"] == {"file": "game.sbas", "line": 10}
    assert state["variables"][0]["name"] == "score (SC)" and state["variables"][0]["value"] == "3"
    # F10: to the next BASIC line; no step out
    c64.debugger.step("over")
    ctx.drain()
    assert backend.calls[-1] == ("basic_step", None)
    c64.debugger.step("out")
    assert "no step out in BASIC" in window.statuses[-1]
    # a breakpoint set while it runs goes to VICE as BASIC lines
    view.set_selections([api.Region(view.line_region(3).a, view.line_region(3).a)])
    c64.debugger.toggle_breakpoint(view)
    ctx.drain()
    method, params = backend.calls[-1]
    assert method == "basic_breakpoints" and [i["line"] for i in params["items"]] == [20, 40]


def test_a_basic_stop_keeps_hit_counts_cycles_and_changed_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop in a BASIC program shows what a stop in assembly shows besides its BASIC line
    and variables: the breakpoint's hit count, the cycles since the stop before, the bytes
    of the memory window changed since then."""
    ctx, _, view, c64 = open_file(tmp_path, "game.sbas", SBAS)
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    monkeypatch.setattr(dbg.asm, "find_program", lambda n: f"/bin/{n}")
    at = view.line_region(9).a  # "goto done": BASIC line 40
    view.set_selections([api.Region(at, at)])
    c64.debugger.toggle_breakpoint(view)
    built: list[Any] = []
    c64.build(view, built.append)
    ctx.drain()
    c64.debugger.launch(built[0])
    ctx.drain()
    backend = ctx.dbg
    bp_id = dbg.breakpoint_id(dbg.norm_path(tmp_path / "game.sbas"), 10)
    zp = bytearray(16)
    zp[0x39 - 0x2B : 0x3B - 0x2B] = (40).to_bytes(2, "little")
    answers = iter([
        {"clock": 1000, "hits": {bp_id: 1}, "memory": {"start": 0x0400, "bytes": "0102"}},
        {"clock": 1500, "hits": {bp_id: 2}, "memory": {"start": 0x0400, "bytes": "0103"}},
    ])  # fmt: skip

    async def request(method: str, params: Any = None, **kw: Any) -> Any:
        backend.calls.append((method, params))
        if method == "basic_memory":
            return {"zp": zp.hex(), "start": 0x0900, "bytes": ""}
        if method == "state":
            return {"registers": {"PC": 0xA7D8, "X": 0}, "code": {}, **next(answers)}
        return {}

    monkeypatch.setattr(backend, "request", request)
    pane = ctx.panes["debug"]
    backend.event({"kind": "resumed", "pc": 0xFD75})
    states = []
    for _ in range(2):
        backend.event({"kind": "stopped", "pc": 0xA7D8, "hits": [bp_id]})
        for _ in range(3):
            ctx.drain()
        states.append(pane.posted[-1])
        backend.event({"kind": "resumed", "pc": 0xA7D8})
    first, second = states
    assert first["note"] == "BASIC line 40" and second["note"] == "BASIC line 40"
    assert first["cycles"] is None and second["cycles"] == 500
    assert first["memory"] == {"start": 0x0400, "bytes": "0102", "changed": []}
    assert second["memory"]["changed"] == [1]  # $0401: 02 → 03
    points = next(m for m in reversed(pane.posted) if m["kind"] == "points")
    assert points["breakpoints"][0]["hits"] == 2


def basic_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: list[int]
) -> tuple[Ctx, plugin.C64, Any, list[tuple[str, Any]]]:
    """A BASIC program under the debugger; its ``basic_memory`` answers report the BASIC
    lines ``lines`` one after the other."""
    ctx, _, view, c64 = open_file(tmp_path, "game.sbas", SBAS)
    monkeypatch.setattr(dbg.subprocess, "Popen", FakeVice)
    monkeypatch.setattr(dbg.asm, "find_program", lambda n: f"/bin/{n}")
    built: list[Any] = []
    c64.build(view, built.append)
    ctx.drain()
    c64.debugger.launch(built[0])
    ctx.drain()
    backend = ctx.dbg
    calls: list[tuple[str, Any]] = []
    answers = iter(lines)

    async def request(method: str, params: Any = None, **kw: Any) -> Any:
        calls.append((method, params))
        if method == "basic_memory":
            zp = bytearray(16)
            zp[0x39 - 0x2B : 0x3B - 0x2B] = next(answers).to_bytes(2, "little")
            return {"zp": zp.hex(), "start": 0x0900, "bytes": ""}
        if method == "state":
            return {"registers": {"PC": 0xA7D8, "X": 0}, "code": {}, "memory": {}}
        return {}

    monkeypatch.setattr(backend, "request", request)
    backend.event({"kind": "resumed", "pc": 0xFD75})  # after our resume
    return ctx, c64, backend, calls


def notes(ctx: Ctx) -> list[str]:
    return [m["note"] for m in ctx.panes["debug"].posted if m.get("kind") == "state"]


def test_no_memory_read_after_the_program_went_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F5 / F10 between a stop and its answers: no ``basic_memory`` request (a memory read
    would stop the running program) and nothing shown for that stop."""
    ctx, _, backend, calls = basic_session(tmp_path, monkeypatch, [40, 40])
    backend.event({"kind": "stopped", "pc": 0xA7D8})
    backend.event({"kind": "resumed", "pc": 0xA7D8})  # before the state's answer
    for _ in range(3):
        ctx.drain()
    assert [m for m, _ in calls] == ["state"] and notes(ctx) == []
    # resumed after the memory request was sent: its answer is dropped
    backend.event({"kind": "stopped", "pc": 0xA7D8})
    ctx.drain()  # the state, which sends basic_memory
    backend.event({"kind": "resumed", "pc": 0xA7D8})
    for _ in range(3):
        ctx.drain()
    assert [m for m, _ in calls] == ["state", "state", "basic_memory"] and notes(ctx) == []


def test_an_older_stops_variables_do_not_replace_a_newer_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two quick F10 stops: the first stop's variables, decoded after the second stop came,
    are dropped; the pane shows the line of the latest stop."""
    ctx, _, backend, _ = basic_session(tmp_path, monkeypatch, [30, 40])
    backend.event({"kind": "stopped", "pc": 0xA7D8})
    ctx.drain()  # the state: basic_memory sent
    ctx.drain()  # its answer: decoding queued
    backend.event({"kind": "resumed", "pc": 0xA7D8})
    backend.event({"kind": "stopped", "pc": 0xA7D8})
    ctx.pending.reverse()  # the second stop's state answers before the first is decoded
    for _ in range(3):
        ctx.drain()
    assert notes(ctx) == ["BASIC line 40"]


def test_a_second_state_of_the_same_stop_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state read twice at one stop (a byte typed into the memory view): an older
    answer decoded last does not replace the newer one."""
    ctx, c64, backend, _ = basic_session(tmp_path, monkeypatch, [30, 40])
    backend.event({"kind": "stopped", "pc": 0xA7D8})
    ctx.drain()  # the first state: basic_memory sent
    c64.debugger.refresh()
    ctx.drain()  # the first memory answer (decoding queued) and the second state
    ctx.pending.reverse()  # the second memory answer first, then the first decoded
    for _ in range(2):
        ctx.drain()
    assert notes(ctx) == ["BASIC line 40"]


def test_a_basic_error_is_shown() -> None:
    assert basicsupport.error_text(11) == "SYNTAX" and basicsupport.error_text(99) == "error 99"
    assert basicsupport.decode_variables("nonsense", None) == (None, [])
    assert basicsupport.decode_variables({"zp": "zz"}, None) == (None, [])
