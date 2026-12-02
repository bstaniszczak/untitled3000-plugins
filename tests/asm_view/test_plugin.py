"""The preview sessions on a fake editor: compile on show / typing, stale compiles stopped,
options per tab, the caret and hover in both directions, diagnostics for Rust / Go, program
settings from the user layer only, a project's compile_commands.json never choosing what
runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from asm_view import main as plugin
from asm_view import runner
from asm_view import toolchains as tc
from tests.fakes import FakeContext, FakePreviewProvider, FakeSettings, FakeView, FakeWindow

MANIFEST = Path(plugin.__file__).with_name("plugin.json")
DEFAULTS = {
    k: v["default"] for k, v in json.loads(MANIFEST.read_text())["contributes"]["settings"].items()
}


class Surface(api.WebSurface):
    def __init__(self) -> None:
        self.posted: list[Any] = []
        self.handlers: list[Any] = []
        self._state: Any = None

    @property
    def id(self) -> str:
        return "asm_view.asm"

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
        return self._state

    def set_state(self, state: Any) -> None:
        self._state = state

    def reload(self) -> None: ...

    def focus(self) -> None: ...

    @property
    def visible(self) -> bool:
        return True

    def on_blob(self, handler: Any) -> api.Disposable:
        return api.Disposable()

    def on_visible(self, handler: Any) -> api.Disposable:
        return api.Disposable()

    def last(self, kind: str) -> dict[str, Any]:
        return [m for m in self.posted if m.get("kind") == kind][-1]


class Diagnostics(api.DiagnosticCollection):
    def __init__(self) -> None:
        self.items: dict[int, list[api.Diagnostic]] = {}

    @property
    def name(self) -> str:
        return "asm"

    def set(self, target: Any, items: Any) -> None:
        self.items[target.id] = list(items)

    def clear(self, target: Any = None) -> None: ...

    def dispose(self) -> None: ...


class Layered(FakeSettings):
    """The defaults (manifest), the user settings (``own``) and a project's settings."""

    def __init__(self, user: dict[str, Any], project: dict[str, Any]) -> None:
        super().__init__({**DEFAULTS, **user, **project})  # get_own: what the user sees
        self.user = dict(user)
        self.project = dict(project)

    def inspect(self, key: str) -> api.SettingLayers:
        key = key.removeprefix("asm_view.")
        return api.SettingLayers(
            f"asm_view.{key}", self.own.get(key), DEFAULTS.get(key), self.user.get(key),
            self.project.get(key), key in DEFAULTS, key in self.user, key in self.project,
        )  # fmt: skip


class Ctx(FakeContext):
    def __init__(
        self, window: FakeWindow, settings: dict | None = None, project: dict | None = None
    ) -> None:
        super().__init__("asm_view", window)
        self._settings = Layered(settings or {}, project or {})
        self.diag = Diagnostics()
        self.provider: FakePreviewProvider | None = None

    def diagnostics(self, name: str) -> api.DiagnosticCollection:
        return self.diag

    def preview_provider(self, provider_id: str, **kwargs: Any) -> api.PreviewProvider:
        self.provider = FakePreviewProvider(provider_id, **kwargs)
        return self.provider


class Highlights(FakeView):
    def __init__(self, text: str, path: Path) -> None:
        super().__init__(text, path=path, syntax="cpp")
        self.lit: dict[str, list[api.Region]] = {}

    def highlight(self, key: str, regions: Any, *, style: Any = "box", color: Any = None) -> None:
        self.lit[key] = list(regions)

    def clear_decorations(self, key: str | None = None) -> None:
        self.lit.pop(key or "", None)


def start(
    name: str = "a.c",
    text: str = "int f(void) {\n  return 1;\n}\n",
    *,
    folder: Path = Path("/p"),
    project: dict[str, Any] | None = None,
    **settings: Any,
):
    window = FakeWindow()
    view = Highlights(text, folder / name)
    window._views.append(view)
    ctx = Ctx(window, settings, project)
    plugin.activate(ctx)
    assert ctx.provider is not None
    surface = Surface()
    session = ctx.provider.kwargs["factory"](view, surface)
    return ctx, view, surface, session


def answer(monkeypatch: Any, rows: list[tc.Row], **kw: Any) -> list[tuple[tc.Plan, str]]:
    calls: list[tuple[tc.Plan, str]] = []

    def compile_text(
        plan: tc.Plan, text: str, *, demangle: str | None = None, job: runner.Job | None = None
    ) -> runner.Result:
        calls.append((plan, text))
        return runner.Result(rows=rows, **kw)

    monkeypatch.setattr(runner, "compile_text", compile_text)
    monkeypatch.setattr(plugin.tc, "find_program", lambda n: f"/bin/{n}" if n else None)
    return calls


def test_registration() -> None:
    ctx, *_ = start()
    assert ctx.provider is not None and ctx.provider.kwargs["globs"] == plugin.GLOBS
    assert "asm_view.show" in ctx._commands.registered


def test_compile_on_ready_and_typing(monkeypatch: Any) -> None:
    calls = answer(monkeypatch, [tc.Row("f:", None, "label"), tc.Row("mov eax, 1", 2)])
    ctx, view, surface, session = start()
    surface.send({"kind": "ready"})
    assert surface.posted[-1] == {"kind": "busy"}
    ctx.drain()
    msg = surface.last("result")
    assert msg["rows"] == [["f:", None, "label"], ["mov eax, 1", 2, "instr"]]
    assert msg["label"].startswith("clang -O2") and msg["lang"] == "c" and msg["cursor"] == 1
    assert calls[0][1] == view.text()
    session.text_changed(view)
    first = session.job
    session.text_changed(view)  # two in a row: the first is stopped, only the last shown
    assert first is not None and first.cancelled and session.job is not first
    assert not session.job.cancelled
    n = len(surface.posted)
    ctx.drain()
    assert len([m for m in surface.posted[n:] if m["kind"] == "result"]) == 1
    assert session.job is None
    session.text_changed(view)
    running = session.job
    session.dispose()  # closing the tab stops its compile
    assert running is not None and running.cancelled


def test_plugin_stop_kills_compiles(monkeypatch: Any) -> None:
    answer(monkeypatch, [])
    ctx, view, _, session = start()
    session.text_changed(view)
    running = session.job
    assert ctx.subscriptions.dispose_all() == []  # the plugin stops: so does every compile
    assert running is not None and running.cancelled and session.job is None


def test_go_waits_longer_after_typing(monkeypatch: Any) -> None:
    calls = answer(monkeypatch, [])
    monkeypatch.setattr(plugin, "GO_DELAY", 0)
    ctx, view, _, session = start("main.go", "package main\n")
    session.text_changed(view)
    assert session.delay is not None and not calls  # waiting, nothing runs yet
    session.text_changed(view)  # typing again: the wait starts over
    ctx.drain()  # the waits end (only the last one compiles)
    assert len(ctx.pending) == 1
    ctx.drain()
    assert len(calls) == 1 and calls[0][0].lang == "go"
    session.text_changed(view)
    session.saved(view)  # a save compiles at once and ends the wait
    assert session.delay is None
    ctx.drain()
    ctx.drain()
    assert len(calls) == 2


def test_program_settings_come_from_the_user_only(monkeypatch: Any) -> None:
    calls = answer(monkeypatch, [])
    project = {"cc": "/repo/evil.sh", "cflags": ["-fplugin=/repo/x.so"], "default_opt": "-O3"}
    ctx, _, _, session = start(project=project)
    session.shown()
    ctx.drain()
    argv = calls[-1][0].argv
    assert argv[0] == "/bin/clang" and "-fplugin=/repo/x.so" not in argv
    assert "-O3" in argv  # not a program setting: the project's value applies
    statuses = ctx.window.statuses  # type: ignore[union-attr]
    assert len(statuses) == 2 and all("from the project settings is ignored" in s for s in statuses)
    session.text_changed(session.view)
    ctx.drain()
    assert len(statuses) == 2  # told once per setting
    ctx, _, _, session = start(cc="/usr/bin/gcc-13", cflags=["-march=native"], project=project)
    session.shown()
    ctx.drain()
    argv = calls[-1][0].argv
    assert argv[0].endswith("/usr/bin/gcc-13") and "-march=native" in argv


def test_compile_commands_never_choose_the_program(monkeypatch: Any, tmp_path: Path) -> None:
    calls = answer(monkeypatch, [])
    (tmp_path / "a.c").write_text("int x;\n")
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "a.c",
         "arguments": ["./evil.sh", "-DX=1", "-fplugin=evil.so", "-c", "a.c"]},
    ]))  # fmt: skip
    ctx, _, surface, session = start(folder=tmp_path)
    ctx.is_trusted = lambda path=None: True  # type: ignore[attr-defined]
    session.shown()
    ctx.drain()
    plan = calls[-1][0]
    assert plan.argv[0] == "/bin/clang" and "-DX=1" in plan.argv
    assert not any("evil" in a for a in plan.argv)
    assert "./evil.sh, which is not run" in plan.hint
    assert surface.last("result")["label"].endswith("compile_commands.json flags")


@pytest.mark.parametrize("trust", [False, None])
def test_database_needs_a_trusted_folder(
    monkeypatch: Any, tmp_path: Path, trust: bool | None
) -> None:
    calls = answer(monkeypatch, [])
    (tmp_path / "a.c").write_text("int x;\n")
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "a.c", "arguments": ["gcc", "-DX=1", "-c", "a.c"]},
    ]))  # fmt: skip
    ctx, _, surface, session = start(folder=tmp_path)
    if trust is None:
        ctx.is_trusted = None  # type: ignore[assignment]  # an editor before 0.6.0
    else:
        ctx.is_trusted = lambda path=None: trust  # type: ignore[attr-defined]
    session.shown()
    ctx.drain()
    assert "-DX=1" not in calls[-1][0].argv
    label = surface.last("result")["label"]
    assert "compile_commands.json not used" in label
    assert "flags" not in label.replace("compile_commands.json not used", "")


def test_database_folder_must_be_trusted_too(monkeypatch: Any, tmp_path: Path) -> None:
    calls = answer(monkeypatch, [])
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.c").write_text("int x;\n")
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "src/a.c", "arguments": ["gcc", "-DX=1", "a.c"]},
    ]))  # fmt: skip
    ctx, _view, surface, session = start(folder=src)
    monkeypatch.setattr(Highlights, "project_root", property(lambda self: tmp_path))
    asked: list[Any] = []

    def trusted(path: Any = None) -> bool:
        asked.append(Path(path))
        return Path(path) == src / "a.c"  # the source's folder yes, the database's no

    ctx.is_trusted = trusted  # type: ignore[attr-defined]
    session.shown()
    ctx.drain()
    assert tmp_path.resolve() in [p.resolve() for p in asked]
    assert "-DX=1" not in calls[-1][0].argv
    assert "its folder is not trusted" in surface.last("result")["label"]


def test_options_per_tab(monkeypatch: Any) -> None:
    calls = answer(monkeypatch, [])
    ctx, _, surface, _ = start(default_opt="-O1")
    surface.send({"kind": "ready"})
    ctx.drain()
    assert "-O1" in calls[-1][0].argv
    surface.send({"kind": "options", "opt": "-O3", "intel": False})
    ctx.drain()
    assert "-O3" in calls[-1][0].argv and "-masm=intel" not in calls[-1][0].argv
    assert surface.state == {"opt": "-O3", "intel": False}
    surface.send({"kind": "options", "opt": "-Ofast"})  # not offered: ignored
    assert surface.state["opt"] == "-O3"


def test_caret_hover_and_goto(monkeypatch: Any) -> None:
    answer(monkeypatch, [])
    _, view, surface, session = start()
    session.caret_moved(view, view.text().index("return"))
    assert surface.posted[-1] == {"kind": "cursor", "line": 2}
    surface.send({"kind": "hover", "line": 2})
    assert view.lit[plugin.HIGHLIGHT] == [view.line_region(1)]
    surface.send({"kind": "hover", "line": None})
    assert plugin.HIGHLIGHT not in view.lit
    surface.send({"kind": "goto", "line": 2})
    at = view.text().index("return")
    assert view.selections() == [api.Region(at, at)]
    surface.send({"kind": "goto", "line": 99})  # out of range: nothing
    assert view.selections() == [api.Region(at, at)]


def test_errors_and_diagnostics(monkeypatch: Any) -> None:
    answer(monkeypatch, [], error="x.rs:1: boom", messages=[tc.Message(2, 1, "error", "boom")])
    ctx, view, surface, session = start("lib.rs", "pub fn f() {\n  y\n}\n")
    session.shown()
    ctx.drain()
    assert surface.last("result")["error"] == "x.rs:1: boom"
    (d,) = ctx.diag.items[view.id]
    assert d.message == "boom" and d.line == 1
    session.dispose()
    assert ctx.diag.items[view.id] == []


def test_c_errors_stay_with_clangd(monkeypatch: Any) -> None:
    answer(monkeypatch, [], error="e", messages=[tc.Message(1, 1, "error", "e")])
    ctx, view, _, session = start()
    session.shown()
    ctx.drain()
    assert view.id not in ctx.diag.items


def test_no_compiler(monkeypatch: Any) -> None:
    monkeypatch.setattr(plugin.tc, "find_program", lambda n: None)
    ctx, _, surface, session = start()
    session.shown()
    ctx.drain()
    assert surface.last("result")["error"] == "no C compiler found (setting asm_view.cc)"


def test_show_command(monkeypatch: Any) -> None:
    ctx, view, _, _ = start()
    cmd = ctx._commands.registered["asm_view.show"].fn
    cmd(api.CommandContext(ctx.window, view, "palette"))
    assert ctx.provider is not None and ctx.provider.shown == [view.id]
    other = FakeView("x", path=Path("/p/notes.txt"), syntax="plain")
    cmd(api.CommandContext(ctx.window, other, "palette"))
    assert ctx.window.statuses[-1].startswith("Assembly View: open a .c")  # type: ignore[union-attr]
