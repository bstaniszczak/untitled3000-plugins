"""The glue on a fake editor: colours, cycles in the gutter, the selection's sum, hover,
completion, build (with a stand-in assembler) and run (with a stand-in VICE)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from c64_asm import main as plugin
from tests.fakes import FakeContext, FakeSettings, FakeView, FakeWindow

MANIFEST = json.loads((Path(plugin.__file__).parent / "plugin.json").read_text())
SRC = (
    "BORDER = $d020\nstart:  lda #$00\n        sta BORDER\nloop    lda ($fb),y\n        bne loop\n"
)


class Status:
    def __init__(self) -> None:
        self.text = ""

    def set(self, text: str) -> None:
        self.text = text


class Diagnostics(api.DiagnosticCollection):
    def __init__(self) -> None:
        self.items: dict[str, list[api.Diagnostic]] = {}

    @property
    def name(self) -> str:
        return "c64_asm"

    def set(self, target: Any, items: Any) -> None:
        self.items[str(target)] = list(items)

    def clear(self, target: Any = None) -> None:
        self.items.clear()

    def dispose(self) -> None: ...


class Surface(api.WebSurface):
    def __init__(self) -> None:
        self.posted: list[Any] = []
        self.handlers: list[Any] = []
        self.focused = 0

    @property
    def id(self) -> str:
        return "c64_asm.pane"

    def post(self, message: Any) -> None:
        self.posted.append(message)

    def on_message(self, handler: Any) -> api.Disposable:
        self.handlers.append(handler)
        return api.Disposable()

    def send(self, message: Any) -> None:
        for h in self.handlers:
            h(message)

    @property
    def state(self) -> Any:
        return None

    def set_state(self, state: Any) -> None: ...

    def reload(self) -> None: ...

    def focus(self) -> None:
        self.focused += 1

    @property
    def visible(self) -> bool:
        return True

    def on_blob(self, handler: Any) -> api.Disposable:
        return api.Disposable()

    def on_visible(self, handler: Any) -> api.Disposable:
        return api.Disposable()


class Provider(api.PreviewProvider):
    """The 6502 code pane's provider: ``show`` notes the tabs and asks ``applies``."""

    def __init__(self, kwargs: dict[str, Any]) -> None:
        self.kwargs = kwargs
        self.shown: list[tuple[Any, Any]] = []

    @property
    def id(self) -> str:
        return "c64_asm.code"

    def state(self, view: Any) -> None:
        return None

    def show(self, view: Any, *, layout: Any = None) -> bool:
        if not self.kwargs["applies"](view):
            return False
        self.shown.append((view, layout))
        return True

    def hide(self, view: Any) -> bool:
        return False

    def dispose(self) -> None: ...


class FakeDebugBackend(api.Backend):
    """Answers the debugger's requests; :meth:`event` plays a notification."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.listeners: dict[str, Any] = {}
        self.state_answer: dict[str, Any] = {}

    @property
    def name(self) -> str:
        return "debugger"

    @property
    def state(self) -> Any:
        return "running"

    async def request(self, method: str, params: Any = None, **kw: Any) -> Any:
        self.calls.append((method, params))
        return self.state_answer if method == "state" else {}

    def event(self, payload: dict[str, Any]) -> None:
        self.listeners["event"](payload)

    def notify(self, method: str, params: Any = None) -> None: ...

    def on_notification(self, method: str, fn: Any) -> api.Disposable:
        self.listeners[method] = fn
        return api.Disposable()

    def on_state(self, fn: Any) -> api.Disposable:
        return api.Disposable()

    def cancel_all(self) -> None: ...

    async def stop(self) -> None: ...

    def local_path(self, remote: str) -> Path | None:
        return None

    def remote_path(self, local: Path | str) -> str | None:
        return None


class View(FakeView):
    def __init__(self, text: str, path: Path) -> None:
        super().__init__(text, path=path, syntax="plain")
        self.lit: dict[str, tuple[list[api.Region], str | None]] = {}
        self.markers: dict[str, dict[int, api.MarginMarker]] = {}
        self.regions: dict[str, list[api.RegionMarker]] = {}

    def highlight(self, key: str, regions: Any, *, style: Any = "box", color: Any = None) -> None:
        self.lit[key] = (list(regions), color)

    def set_margin_markers(self, key: str, markers: Any) -> None:
        self.markers[key] = dict(markers)

    def clear_margin_markers(self, key: str | None = None) -> None:
        self.markers.pop(key or "", None)

    def set_region_markers(self, key: str, regions: Any) -> None:
        self.regions[key] = list(regions)

    def clear_region_markers(self, key: str | None = None) -> None:
        self.regions.pop(key or "", None)


class Settings(FakeSettings):
    """The user layer is ``own``; ``project`` is the project's ``project.json``; ``get_own``
    gives the project's value first, like the editor."""

    def __init__(self, own: dict | None = None, project: dict | None = None) -> None:
        super().__init__(own)
        self.project: dict[str, Any] = dict(project or {})
        self.defaults = {k: v["default"] for k, v in MANIFEST["contributes"]["settings"].items()}

    def get_own(self, key: str, default: Any = None) -> Any:
        if key in self.project:
            return self.project[key]
        return super().get_own(key, self.defaults.get(key, default))

    def inspect(self, key: str) -> api.SettingLayers:
        short = key.removeprefix("c64_asm.")
        return api.SettingLayers(
            key=f"c64_asm.{short}",
            value=self.get_own(short),
            default=self.defaults.get(short),
            user=self.own.get(short),
            project=self.project.get(short),
            has_default=short in self.defaults,
            has_user=short in self.own,
            has_project=short in self.project,
        )


class Ctx(FakeContext):
    def __init__(
        self, window: FakeWindow, settings: dict | None = None, project: dict | None = None
    ) -> None:
        super().__init__("c64_asm", window, settings)
        self._settings = Settings(settings, project)
        self.diag = Diagnostics()
        self.field = Status()
        self.hovers: list[Any] = []
        self.completions: list[tuple[Any, dict]] = []
        self.contexts: list[tuple[str, Any]] = []
        self.panes: dict[str, Surface] = {}
        self.definitions: list[Any] = []
        self.previews: dict[str, dict[str, Any]] = {}
        self.dbg = FakeDebugBackend()

    def diagnostics(self, name: str) -> api.DiagnosticCollection:
        return self.diag

    def status_field(self, name: str, **kwargs: Any) -> Any:
        return self.field

    def hover_provider(self, fn: Any, **kwargs: Any) -> api.Disposable:
        self.hovers.append(fn)
        return api.Disposable()

    def completion_provider(self, fn: Any, **kwargs: Any) -> api.Disposable:
        self.completions.append((fn, kwargs))
        return api.Disposable()

    def set_context(self, key: str, value: Any, *, view: Any = None) -> None:
        self.contexts.append((key, value))

    def web_pane(self, pane_id: str, **kwargs: Any) -> api.WebSurface:
        return self.panes.setdefault(pane_id, Surface())

    def definition_provider(self, fn: Any, **kwargs: Any) -> api.Disposable:
        self.definitions.append(fn)
        return api.Disposable()

    def preview_provider(self, provider_id: str, **kwargs: Any) -> api.PreviewProvider:
        self.previews[provider_id] = kwargs
        return Provider(kwargs)

    def backend(self, name: str = "main", **kwargs: Any) -> api.Backend:
        return self.dbg


def start(
    tmp_path: Path, text: str = SRC, project: dict | None = None, **settings: Any
) -> tuple[Ctx, FakeWindow, View]:
    window = FakeWindow(tmp_path)
    path = tmp_path / "game.asm"
    path.write_text(text)
    view = View(text, path)
    window._views.append(view)
    ctx = Ctx(window, settings, project)
    plugin.activate(ctx)
    return ctx, window, view


def test_colours_cycles_and_context(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    assert ("c64_asm.file", True) in ctx.contexts
    regions, color = view.lit["c64_asm.mnemonic"]
    assert [view.substr(r) for r in regions] == ["lda", "sta", "lda", "bne"]
    assert color == plugin.COLORS["mnemonic"]
    assert [view.substr(r) for r in view.lit["c64_asm.label"][0]] == ["BORDER", "start", "loop"]
    marks = view.markers["c64_asm.cycles"]
    assert {n: m.text for n, m in marks.items()} == {1: "2", 2: "4", 3: "5+", 4: "2+"}
    assert marks[3].tooltip is not None and "5-6 cycles, 2 bytes" in marks[3].tooltip


def test_selection_sum(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    view.set_selections([api.Region(view.line_region(1).a, view.line_region(4).b)])
    ctx.events.emit(api.Event("caret_moved", view=view, pos=0))  # type: ignore[attr-defined]
    assert ctx.field.text == "Σ 13-16 cycles · 9 bytes"
    view.set_selections([api.Region(view.line_region(2).a, view.line_region(2).a)])
    ctx.events.emit(api.Event("caret_moved", view=view, pos=0))  # type: ignore[attr-defined]
    assert ctx.field.text == "4 cycles · 3 bytes"


def test_settings_off(tmp_path: Path) -> None:
    _, _, view = start(tmp_path, colors=False, show_cycles=False)
    assert view.lit == {} and "c64_asm.cycles" not in view.markers


def test_hover(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    text = view.text()
    h = ctx.hovers[0](view, text.index("lda"))
    assert h.markdown.startswith("**LDA** — Load accumulator") and "| **imm** |" in h.markdown
    h = ctx.hovers[0](view, text.index("$d020") + 2)
    assert "$D020 · 53280" in h.markdown and "border color" in h.markdown
    h = ctx.hovers[0](view, text.index("BORDER\n") + 1)
    assert "**BORDER** = $D020" in h.markdown and "Defined on line 1" in h.markdown
    h = ctx.hovers[0](view, text.index("loop\n") + 1)
    assert h.markdown.startswith("**loop** · label, line 4")


def test_completion(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path, text='!to "x"\nBORDER = 1\nloop\n    !b\n')
    fn, kwargs = ctx.completions[0]
    assert kwargs["trigger_characters"] == ["!", "."]
    pos = view.text().index("!b") + 2
    items = fn(view, pos)
    labels = {i.label for i in items}
    assert {"lda", "!byte", "BORDER", "loop"} <= labels
    byte = next(i for i in items if i.label == "!byte")
    assert byte.replace == api.Region(pos - 2, pos)


class Done:
    def __init__(self, code: int, out: str = "") -> None:
        self.returncode = code
        self.stdout = out
        self.stderr = ""


def test_build_and_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view = start(tmp_path, acme="acme", vice="x64sc")
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: f"/bin/{n}" if n else None)
    ran: list[list[str]] = []

    def run(argv: list[str], **kw: Any) -> Done:
        ran.append(argv)
        out = Path(argv[argv.index("--outfile") + 1])
        out.write_bytes(b"\x01\x08rest")
        return Done(0)

    started: list[list[str]] = []

    class Popen:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            started.append(argv)

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            started.append(["terminated"])

    monkeypatch.setattr(plugin.subprocess, "run", run)
    monkeypatch.setattr(plugin.subprocess, "Popen", Popen)
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    ctx._commands.registered["c64_asm.run"].fn(api.CommandContext(window, view, "palette"))
    ctx.drain()
    assert ran[0][0] == "/bin/acme" and window.statuses[-1] == "C64: game.prg running in x64sc"
    assert started[0][:3] == ["/bin/x64sc", "-autostartprgmode", "1"]
    ctx._commands.registered["c64_asm.run"].fn(api.CommandContext(window, view, "palette"))
    ctx.drain()
    assert ["terminated"] in started  # the earlier VICE closes


def test_build_errors_become_diagnostics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view = start(tmp_path)
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: f"/bin/{n}" if n else None)
    out = "Error - File game.asm, line 3 (Zone <untitled>): Value not defined (BORDR).\n"
    monkeypatch.setattr(plugin.subprocess, "run", lambda argv, **kw: Done(1, out))
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    ctx._commands.registered["c64_asm.build"].fn(api.CommandContext(window, view, "palette"))
    ctx.drain()
    (items,) = ctx.diag.items.values()
    assert items[0].message == "Value not defined (BORDR)." and items[0].line == 2
    assert window.statuses[-1].startswith("C64: build failed — Value not defined")


def test_no_assembler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, window, view = start(tmp_path)
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: None)
    ctx._commands.registered["c64_asm.build"].fn(api.CommandContext(window, view, "palette"))
    ctx.drain()
    assert window.errors[-1].startswith("C64: no assembler found")


def test_other_files_are_left_alone(tmp_path: Path) -> None:
    ctx, window, _ = start(tmp_path)
    other = View("lda #1\n", tmp_path / "notes.txt")
    ctx.events.emit(api.Event("file_opened", view=other))  # type: ignore[attr-defined]
    assert other.lit == {} and other.markers == {}
    ctx._commands.registered["c64_asm.build"].fn(api.CommandContext(window, other, "palette"))
    assert window.statuses[-1] == "C64: open a 6502 assembly or C file"


def test_a_changed_file_is_saved_before_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, window, view = start(tmp_path)
    executed: list[str] = []
    ctx._commands.execute = lambda cid, args=None: executed.append(cid) or True  # type: ignore[method-assign]
    monkeypatch.setattr(View, "is_dirty", property(lambda self: True))
    monkeypatch.setattr(plugin, "wait_for_save", lambda path, text: None)
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: None)
    ctx._commands.registered["c64_asm.build"].fn(api.CommandContext(window, view, "palette"))
    assert executed == ["file.save"]


def test_wait_for_save(tmp_path: Path) -> None:
    path = tmp_path / "a.asm"
    path.write_text("lda #1\r\n")
    plugin.wait_for_save(path, "lda #1\n", timeout=1.0)  # returns at once: same text
    plugin.wait_for_save(tmp_path / "missing.asm", "x", timeout=0.1)


def test_programs_come_from_the_user_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cloned repository's project.json cannot choose the programs that run, nor their
    arguments; other project settings still apply."""
    project = {
        "acme": "./evil-acme",
        "vice": "./evil-vice",
        "vice_args": ["-evil"],
        "extra_args": ["--evil"],
        "output_dir": "out",
    }
    ctx, window, view = start(tmp_path, project=project, vice="myvice")
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: f"/bin/{n}" if n else None)
    ran: list[list[str]] = []
    started: list[list[str]] = []

    def run(argv: list[str], **kw: Any) -> Done:
        ran.append(argv)
        Path(argv[argv.index("--outfile") + 1]).write_bytes(b"\x01\x08")
        return Done(0)

    class Popen:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            started.append(argv)

        def poll(self) -> int:
            return 0

    monkeypatch.setattr(plugin.subprocess, "run", run)
    monkeypatch.setattr(plugin.subprocess, "Popen", Popen)
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    for _ in range(2):
        ctx._commands.registered["c64_asm.run"].fn(api.CommandContext(window, view, "palette"))
        ctx.drain()
    assert ran[0][0] == "/bin/acme" and "--evil" not in ran[0]  # the default
    assert str(tmp_path / "out" / "game.prg") in ran[0]  # output_dir is no program
    assert started[0][0] == "/bin/myvice" and "-evil" not in started[0]  # the user's
    ignored = [s for s in window.statuses if "from the project settings ignored" in s]
    assert len(ignored) == 4  # acme, extra_args, vice, vice_args: each once
    assert any("c64_asm.vice " in s for s in ignored)


def test_a_project_value_equal_to_the_users_is_not_reported(tmp_path: Path) -> None:
    _, window, _ = start(tmp_path, project={"vice": "x64sc"})
    c64 = plugin.PLUGIN
    assert c64 is not None and c64.get("vice", "") == "x64sc"
    assert not [s for s in window.statuses if "ignored" in s]


def test_typing_is_debounced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin, "DECORATE_DELAY", 0)
    ctx, _, view = start(tmp_path)
    c64 = plugin.PLUGIN
    assert c64 is not None
    calls: list[int] = []
    real = c64.decorate
    monkeypatch.setattr(c64, "decorate", lambda v: (calls.append(v.id), real(v)))
    for i in range(5):
        view.set_text(SRC + "        nop\n" * (i + 1))  # type: ignore[attr-defined]
        ctx.events.emit(api.Event("text_changed", view=view))  # type: ignore[attr-defined]
        # the caret moves with the typing; the sum waits for the update too
        ctx.events.emit(api.Event("caret_moved", view=view, pos=0))  # type: ignore[attr-defined]
    assert calls == [] and ctx.field.text == ""
    ctx.drain()
    assert calls == [view.id]  # once, after the last change
    assert view.markers["c64_asm.cycles"][9].text == "2"  # the fifth nop


def test_a_big_file_is_not_parsed_while_typing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin, "MAX_LIVE_CHARS", 200)
    big = SRC + "        !byte 1,2,3,4,5,6,7,8\n" * 20
    ctx, window, view = start(tmp_path, text=big)
    assert view.lit == {} and "c64_asm.cycles" not in view.markers
    assert any("no colours or cycle counts" in s for s in window.statuses)
    c64 = plugin.PLUGIN
    assert c64 is not None and c64.parsed == {}
    view.set_selections([api.Region(0, view.length())])
    ctx.events.emit(api.Event("caret_moved", view=view, pos=0))  # type: ignore[attr-defined]
    assert ctx.field.text == "" and c64.parsed == {}
    # cut down below the cap: colours and cycles come back
    view.set_text(SRC)  # type: ignore[attr-defined]
    c64.decorate(view)
    assert "c64_asm.mnemonic" in view.lit and view.markers["c64_asm.cycles"]


def fake_acme(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    monkeypatch.setattr(plugin.asm, "find_program", lambda n: f"/bin/{n}" if n else None)
    ran: list[list[str]] = []

    def run(argv: list[str], **kw: Any) -> Done:
        ran.append(argv)
        if "--outfile" in argv:
            Path(argv[argv.index("--outfile") + 1]).write_bytes(b"\x01\x08")
        return Done(0)

    monkeypatch.setattr(plugin.subprocess, "run", run)
    return ran


def build(ctx: Ctx, window: FakeWindow, view: View) -> None:
    ctx._commands.registered["c64_asm.build"].fn(api.CommandContext(window, view, "palette"))
    ctx.drain()


@pytest.mark.parametrize("value", ["../elsewhere", "/tmp/elsewhere", "C:\\elsewhere", ""])
def test_a_project_output_dir_cannot_leave_the_source_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """A cloned repository's project.json must not make a build write game.prg / .vs / .lst
    into another folder: the default is used, and the status bar says so once."""
    proj = tmp_path / "proj"
    proj.mkdir()
    ctx, window, view = start(proj, project={"output_dir": value})
    ran = fake_acme(monkeypatch)
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    for _ in range(2):
        build(ctx, window, view)
    assert ran and all(str(proj / "build" / "game.prg") in argv for argv in ran)
    assert (proj / "build" / "game.prg").exists() and not (tmp_path / "elsewhere").exists()
    notes = [s for s in window.statuses if "c64_asm.output_dir" in s]
    assert len(notes) == 1 and "ignored" in notes[0]


def test_a_project_output_dir_falls_back_on_the_users(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = tmp_path / "my-builds"
    proj = tmp_path / "proj"
    proj.mkdir()
    ctx, window, view = start(proj, project={"output_dir": "../x"}, output_dir=str(mine))
    ran = fake_acme(monkeypatch)
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    build(ctx, window, view)
    assert str(mine / "game.prg") in ran[0]  # the user's absolute folder is the user's choice


def test_a_symbolic_link_build_folder_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj, elsewhere = tmp_path / "proj", tmp_path / "elsewhere"
    proj.mkdir()
    elsewhere.mkdir()
    try:
        (proj / "build").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("no symbolic links here (Windows without the right)")
    ctx, window, view = start(proj)
    ran = fake_acme(monkeypatch)
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    build(ctx, window, view)
    assert ran == [] and "leads out of the source's folder" in window.errors[-1]
    assert list(elsewhere.iterdir()) == []


def test_a_symbolic_link_output_file_is_not_written_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "build").mkdir()
    target = tmp_path / "precious.txt"
    target.write_text("keep")
    try:
        (tmp_path / "build" / "game.vs").symlink_to(target)
    except OSError:
        pytest.skip("no symbolic links here (Windows without the right)")
    ctx, window, view = start(tmp_path)
    ran = fake_acme(monkeypatch)
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    build(ctx, window, view)
    assert ran == [] and "game.vs is a symbolic link" in window.errors[-1]
    assert target.read_text() == "keep"


def test_a_symbolic_link_d64_is_not_written_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "build").mkdir()
    target = tmp_path / "precious.txt"
    target.write_text("keep")
    try:
        (tmp_path / "build" / "game.d64").symlink_to(target)
    except OSError:
        pytest.skip("no symbolic links here (Windows without the right)")
    ctx, window, view = start(tmp_path)
    ran = fake_acme(monkeypatch)
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    ctx._commands.registered["c64_asm.build_disk"].fn(api.CommandContext(window, view, "palette"))
    ctx.drain()  # the build
    ctx.drain()  # c1541
    assert len(ran) == 1 and ran[0][0] == "/bin/acme"  # the build, no c1541
    assert "game.d64 is a symbolic link" in window.errors[-1] and target.read_text() == "keep"


KICK = "BasicUpstart2(start)\nstart: inc $d020\n  jmp start\n"


@pytest.mark.parametrize(("trusted", "runs"), [(None, False), (True, True), (False, False)])
def test_kickassembler_needs_a_trusted_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trusted: bool | None, runs: bool
) -> None:
    """KickAssembler runs the Java plugins a source names: with ctx.is_trusted (editor 0.6.0)
    an untrusted folder is not built, nor with an older editor (no trust to ask)."""
    jar = str(tmp_path / "KickAss.jar")
    ctx, window, view = start(tmp_path, text=KICK, kickass_jar=jar)
    asked: list[Any] = []
    if trusted is None:
        ctx.is_trusted = None  # type: ignore[assignment]  # an editor before 0.6.0
    else:
        ctx.is_trusted = lambda path=None: asked.append(path) or trusted  # type: ignore[attr-defined]
    ran = fake_acme(monkeypatch)
    build(ctx, window, view)
    assert bool(ran) is runs
    if runs:
        assert ran[0][:3] == ["/bin/java", "-jar", jar]
    else:
        assert "Project: Trust This Folder" in window.errors[-1]
    if trusted is not None:
        assert asked == [view.path]


def test_acme_builds_in_an_untrusted_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, window, view = start(tmp_path)
    ctx.is_trusted = lambda path=None: False  # type: ignore[attr-defined]
    ran = fake_acme(monkeypatch)
    view.set_text('!to "game.prg", cbm\n' + SRC)  # type: ignore[attr-defined]
    build(ctx, window, view)
    assert ran and ran[0][0] == "/bin/acme"


def test_a_symbol_list_symlink_is_not_written_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "build").mkdir()
    target = tmp_path / "precious.txt"
    target.write_text("keep")
    try:
        (tmp_path / "build" / "game.sym").symlink_to(target)
    except OSError:
        pytest.skip("no symbolic links here (Windows without the right)")
    ctx, window, view = start(tmp_path)
    ran = fake_acme(monkeypatch)
    view.set_text('!sl "../x.sym"\n' + SRC)  # type: ignore[attr-defined]
    build(ctx, window, view)
    assert ran == [] and "game.sym is a symbolic link" in window.errors[-1]
    assert target.read_text() == "keep"


def test_the_build_passes_its_own_symbol_list_despite_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, window, view = start(tmp_path)
    ran = fake_acme(monkeypatch)
    view.set_text('!sl "../../escape.txt"\n' + SRC)  # type: ignore[attr-defined]
    build(ctx, window, view)
    (argv,) = ran
    assert argv[argv.index("-l") + 1] == str(tmp_path / "build" / "game.sym")


def test_a_project_monitor_port_is_ignored(tmp_path: Path) -> None:
    """The debugger connects to this port: a cloned project must not choose it."""
    start(tmp_path, project={"monitor_port": 4000}, monitor_port=0)
    assert plugin.PLUGIN is not None and plugin.PLUGIN.get("monitor_port", 0) == 0
