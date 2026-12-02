"""The editor side on a fake editor, with the real index behind a stand-in backend."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from untitled3000 import api

from code_peek import main as plugin
from code_peek.peek_backend import server
from tests.fakes import FakeContext, FakeView, FakeWindow


class Backend(api.Backend):
    """Answers with the real handlers, in-process."""

    def __init__(self) -> None:
        self.h = server.Handlers()
        self.calls: list[tuple[str, Any]] = []

    @property
    def name(self) -> str:
        return "index"

    @property
    def state(self) -> Any:
        return "running"

    async def request(self, method: str, params: Any = None, **kw: Any) -> Any:
        self.calls.append((method, params))
        return getattr(self.h, method)(params)

    def notify(self, method: str, params: Any = None) -> None: ...

    def on_notification(self, method: str, fn: Any) -> api.Disposable:
        return api.Disposable()

    def on_state(self, fn: Any) -> api.Disposable:
        return api.Disposable()

    def cancel_all(self) -> None: ...

    async def stop(self) -> None: ...

    def local_path(self, remote: str) -> Path | None:
        return None

    def remote_path(self, local: Path | str) -> str | None:
        return None


class Surface(api.WebSurface):
    def __init__(self) -> None:
        self.posted: list[Any] = []
        self.handlers: list[Any] = []
        self.shown = True
        self.focused = 0

    @property
    def id(self) -> str:
        return "code_peek.peek"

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
        return self.shown

    def on_blob(self, handler: Any) -> api.Disposable:
        return api.Disposable()

    def on_visible(self, handler: Any) -> api.Disposable:
        return api.Disposable()


class Window(FakeWindow):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.opened: list[tuple[Path, int | None]] = []

    def open_file(
        self, path: Any, *, line: int | None = None, column: int = 0, then: Any = None
    ) -> None:
        self.opened.append((Path(path), line))


class Ctx(FakeContext):
    def __init__(self, window: Window, settings: dict | None = None) -> None:
        super().__init__("code_peek", window, settings)
        self.surface = Surface()
        self.index = Backend()
        self.hovers: list[Any] = []
        self.definitions: list[Any] = []
        self.executed: list[tuple[str, Any]] = []
        self._commands.execute = lambda cid, args=None: self.executed.append((cid, args)) or True  # type: ignore[method-assign]

    def web_pane(self, pane_id: str, **kwargs: Any) -> api.WebSurface:
        return self.surface

    def backend(self, name: str = "main", **kwargs: Any) -> api.Backend:
        return self.index

    def hover_provider(self, fn: Any, **kwargs: Any) -> api.Disposable:
        self.hovers.append((fn, kwargs))
        return api.Disposable()

    def definition_provider(self, fn: Any, **kwargs: Any) -> api.Disposable:
        self.definitions.append((fn, kwargs))
        return api.Disposable()


class View(FakeView):
    """``locked``: like the editor's control off the GUI thread — any read fails."""

    def __init__(self, text: str, path: Path, root: Path | None) -> None:
        super().__init__(text, path=path, syntax="python")
        self._root = root
        self.locked = False

    def _check(self) -> None:
        if self.locked:
            raise AssertionError("the view was read off the GUI thread")

    @property
    def project_root(self) -> Path | None:
        self._check()
        return self._root

    @property
    def path(self) -> Path | None:
        self._check()
        return super().path

    def text(self) -> str:
        self._check()
        return super().text()

    def substr(self, region: api.Region) -> str:
        self._check()
        return super().substr(region)

    def length(self) -> int:
        self._check()
        return super().length()


def run_provider(view: View, result: Any) -> Any:
    """Run what a provider returned the way the editor does: its coroutine on a loop, with
    the view out of reach."""
    if result is None:
        return None
    view.locked = True
    try:
        return asyncio.run(result)
    finally:
        view.locked = False


def start(tmp_path: Path, **settings: Any) -> tuple[Ctx, Window, View]:
    (tmp_path / "shapes.py").write_text(
        'class Shape:\n    """A shape."""\n    def area(self):\n        return 0\n'
    )
    text = "from shapes import Shape\n\nclass Square(Shape):\n    side = 1\n"
    path = tmp_path / "square.py"
    path.write_text(text)
    window = Window(tmp_path)
    view = View(text, path, tmp_path)
    window._views.append(view)
    ctx = Ctx(window, settings)
    plugin.activate(ctx)
    return ctx, window, view


def settle(ctx: Ctx) -> None:
    """Run the queued work and what it queues (the debounce, then the request)."""
    while ctx.pending:
        ctx.drain()


def caret(view: View, ctx: Ctx, pos: int, *, wait: bool = True) -> None:
    view.set_selections([api.Region(pos, pos)])
    ctx.events.emit(api.Event("caret_moved", view=view, pos=pos))  # type: ignore[attr-defined]
    if wait:
        settle(ctx)


def test_word_at() -> None:
    assert plugin.word_at("a.Shape(x)", 4) == "Shape" and plugin.word_at("a.Shape(x)", 7) == "Shape"
    assert plugin.word_at("  ", 1) is None


def test_registration(tmp_path: Path) -> None:
    ctx, _, _ = start(tmp_path)
    assert ctx.hovers[0][1]["globs"] == plugin.GLOBS and "syntaxes" not in ctx.hovers[0][1]
    assert {"code_peek.toggle_pane", "code_peek.peek"} <= set(ctx._commands.registered)


def test_pane_follows_the_caret(tmp_path: Path) -> None:
    ctx, window, view = start(tmp_path)
    caret(view, ctx, view.text().index("Shape):"))
    msg = ctx.surface.posted[-1]
    assert msg["kind"] == "peek" and msg["type"]["name"] == "Shape"
    assert (
        "return 0" not in msg["type"]["skeleton"] and msg["type"]["subtypes"][0]["name"] == "Square"
    )
    caret(view, ctx, view.text().index("side"))  # not a type name: the type around the caret
    assert ctx.surface.posted[-1]["type"]["name"] == "Square"
    n = len(ctx.index.calls)
    caret(view, ctx, view.text().index("side") + 1)  # same word, same text: no new request
    assert len(ctx.index.calls) == n
    ctx.surface.send({"kind": "open", "path": str(tmp_path / "shapes.py"), "line": 2})
    assert window.opened == [(tmp_path / "shapes.py", 2)]


def test_hidden_pane_does_nothing(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    ctx.surface.shown = False
    caret(view, ctx, 3)
    assert ctx.index.calls == []


def test_follow_off_and_the_peek_command(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path, follow_caret=False)
    caret(view, ctx, 3)
    assert ctx.index.calls == []
    at = view.text().index("Shape):")
    view.set_selections([api.Region(at, at)])
    cmd = ctx._commands.registered["code_peek.peek"].fn
    cmd(api.CommandContext(ctx.window, view, "palette"))
    ctx.drain()
    assert ctx.surface.focused == 1 and ctx.surface.posted[-1]["type"]["name"] == "Shape"


def test_hover_and_definition(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    pos = view.text().index("Shape):")
    hover = run_provider(view, ctx.hovers[0][0](view, pos))  # the view is locked meanwhile
    assert hover is not None and hover.markdown.startswith("**class Shape** · `shapes.py:1`")
    assert "```python" in hover.markdown and '"""A shape."""' in hover.markdown
    locs = run_provider(view, ctx.definitions[0][0](view, pos))
    assert locs is not None and len(locs) == 1
    assert (locs[0].path.name, locs[0].line, locs[0].title) == ("shapes.py", 0, "class Shape")
    assert run_provider(view, ctx.hovers[0][0](view, view.text().index("side"))) is None
    assert ctx.index.calls[0][1]["text"] == view.text()  # the unsaved text, read beforehand


def test_settings_turn_hover_and_definitions_off(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path, hover=False, definitions=False)
    pos = view.text().index("Shape):")
    assert ctx.hovers[0][0](view, pos) is None
    assert ctx.definitions[0][0](view, pos) is None


def test_the_pane_reads_the_view_before_its_request(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    caret(view, ctx, view.text().index("Shape):"), wait=False)
    ctx.drain()  # the debounce: the request is queued now
    view.locked = True
    ctx.drain()  # the request runs without touching the view
    view.locked = False
    assert ctx.surface.posted[-1]["type"]["name"] == "Shape"


def test_caret_moves_are_debounced(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    for pos in (3, 10, view.text().index("Shape):")):
        caret(view, ctx, pos, wait=False)
    settle(ctx)
    assert len(ctx.index.calls) == 1 and ctx.index.calls[0][1]["name"] == "Shape"


def test_a_tab_switch_drops_the_old_tabs_debounce(tmp_path: Path) -> None:
    ctx, window, view = start(tmp_path)
    caret(view, ctx, view.text().index("Shape):"), wait=False)  # the debounce is waiting
    other_text = "class Circle:\n    r = 1\n"
    other_path = tmp_path / "circle.py"
    other_path.write_text(other_text)
    other = View(other_text, other_path, tmp_path)
    other.set_selections([api.Region(other_text.index("Circle"), other_text.index("Circle"))])
    window._views.append(other)  # within the 150 ms: the new tab is the active one
    ctx.events.emit(api.Event("view_activated", view=other))  # type: ignore[attr-defined]
    settle(ctx)
    assert [p["path"] for _, p in ctx.index.calls] == [str(other_path)]
    assert ctx.surface.posted[-1]["type"]["name"] == "Circle"


def test_a_debounce_for_a_tab_no_longer_active_does_nothing(tmp_path: Path) -> None:
    ctx, window, view = start(tmp_path)
    caret(view, ctx, view.text().index("Shape):"), wait=False)
    window._views.append(View("x = 1\n", tmp_path / "x.py", tmp_path))  # no event seen
    settle(ctx)
    assert ctx.index.calls == []


def test_an_edit_asks_again_for_the_same_word(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    at = view.text().index("Shape):")
    caret(view, ctx, at)
    n = len(ctx.index.calls)
    ctx.events.emit(api.Event("text_changed", view=view))  # type: ignore[attr-defined]
    settle(ctx)
    assert len(ctx.index.calls) == n + 1


def test_a_big_buffer_is_not_sent(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(plugin, "MAX_OVERLAY", 10)
    ctx, _, view = start(tmp_path)
    caret(view, ctx, view.text().index("side"))
    method, params = ctx.index.calls[-1]
    assert method == "peek" and params["text"] is None
    assert ctx.surface.posted[-1]["type"]["name"] == "Square"  # from the saved file


def test_a_bad_max_files_falls_back_to_the_default(tmp_path: Path) -> None:
    for bad in ("many", -3, True, None):
        ctx, _, view = start(tmp_path, max_files=bad)
        caret(view, ctx, view.text().index("Shape):"))
        assert ctx.index.calls[-1][1]["max_files"] == 5000
    ctx, _, view = start(tmp_path, max_files=7)
    caret(view, ctx, view.text().index("Shape):"))
    assert ctx.index.calls[-1][1]["max_files"] == 7


def test_no_project_indexes_the_folder_only(tmp_path: Path) -> None:
    ctx, _, _ = start(tmp_path)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "deep.py").write_text("class Deep:\n    pass\n")
    text = "Shape\nDeep\n"
    loose = View(text, tmp_path / "loose.py", None)
    find = ctx.hovers[0][0]
    assert ctx.index.calls == [] and run_provider(loose, find(loose, 1)) is not None
    assert ctx.index.calls[-1][1]["root"] is None
    assert run_provider(loose, find(loose, text.index("Deep"))) is None  # not in subfolders


def test_hover_fence_outlasts_backticks_in_the_source() -> None:
    t = {
        "path": "/p/a.py",
        "kind": "class",
        "name": "A",
        "line": 0,
        "lang": "python",
        "skeleton": 'class A:\n    doc = """```x``` and ````y````"""',
    }
    md = plugin.hover_markdown(t, 0, None)
    lines = md.splitlines()
    assert lines[2] == "`````python" and lines[-1] == "`````"
    assert plugin.fence_for(["no ticks"]) == "```"


def test_toggle_command(tmp_path: Path) -> None:
    ctx, _, view = start(tmp_path)
    ctx._commands.registered["code_peek.toggle_pane"].fn(
        api.CommandContext(ctx.window, view, "palette")
    )
    assert ctx.executed == [("plugins.toggle_pane", {"pane": "code_peek.peek"})]
