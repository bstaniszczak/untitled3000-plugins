"""The preview sessions on a fake editor: compile on show / typing, stale results dropped,
options per tab, the caret and hover in both directions, diagnostics for Rust / Go."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from untitled3000 import api

from asm_view import main as plugin
from asm_view import runner
from asm_view import toolchains as tc
from tests.fakes import FakeContext, FakePreviewProvider, FakeView, FakeWindow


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


class Ctx(FakeContext):
    def __init__(self, window: FakeWindow, settings: dict | None = None) -> None:
        super().__init__("asm_view", window, settings)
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


def start(name: str = "a.c", text: str = "int f(void) {\n  return 1;\n}\n", **settings: Any):
    window = FakeWindow()
    view = Highlights(text, Path("/p") / name)
    window._views.append(view)
    ctx = Ctx(window, settings)
    plugin.activate(ctx)
    assert ctx.provider is not None
    surface = Surface()
    session = ctx.provider.kwargs["factory"](view, surface)
    return ctx, view, surface, session


def answer(monkeypatch: Any, rows: list[tc.Row], **kw: Any) -> list[tuple[tc.Plan, str]]:
    calls: list[tuple[tc.Plan, str]] = []

    def compile_text(plan: tc.Plan, text: str, *, demangle: str | None = None) -> runner.Result:
        calls.append((plan, text))
        return runner.Result(rows=rows, **kw)

    monkeypatch.setattr(runner, "compile_text", compile_text)
    monkeypatch.setattr(plugin.shutil, "which", lambda n: f"/bin/{n}" if n else None)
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
    session.text_changed(view)  # two in a row: only the last result is shown
    n = len(surface.posted)
    ctx.drain()
    assert len([m for m in surface.posted[n:] if m["kind"] == "result"]) == 1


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
    monkeypatch.setattr(plugin.shutil, "which", lambda n: None)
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
