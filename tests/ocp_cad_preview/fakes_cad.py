"""In-memory stand-ins for the editor's API 1.2 parts the CAD preview uses: web surfaces
(the 3D page, the panes) and dialogs, preview providers, web panes, context keys, and a
backend that answers like ``ocp_cad_preview/backend/server.py`` (the protocol in its
docstring) from scripted results — the shim is tested without CadQuery."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from untitled3000 import api

from tests.fakes import FakeContext, FakeView, FakeWindow

SAMPLE = Path(__file__).with_name("data") / "sample_model.json"


def sample_model() -> dict[str, Any]:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


class CadView(FakeView):
    """A view that remembers its decorations, line marks and scrolling."""

    def __init__(self, text: str = "", **kwargs: Any) -> None:
        super().__init__(text, **kwargs)
        self.highlights: dict[str, tuple[list[api.Region], str]] = {}
        self.annotations: dict[str, tuple[int, str | None]] = {}
        self.marks: dict[str, list[int]] = {}
        self.scrolled: list[int] = []

    def highlight(
        self,
        key: str,
        regions: Iterable[api.Region],
        *,
        style: api.HighlightStyle = "box",
        color: str | None = None,
    ) -> None:
        self.highlights[key] = (list(regions), style)

    def mark_lines(self, key: str, lines: Iterable[int], *, color: str | None = None) -> None:
        self.marks[key] = list(lines)

    def annotate(self, key: str, line: int, text: str | None) -> None:
        self.annotations[key] = (line, text)

    def clear_decorations(self, key: str | None = None) -> None:
        for d in (self.highlights, self.annotations, self.marks):
            if key is None:
                d.clear()
            else:
                d.pop(key, None)

    def scroll_to_line(self, line: int, *, at: api.ScrollAt = "top") -> None:
        self.scrolled.append(line)

    def caret_line(self) -> int:
        return self.line_of(self.selections()[0].b)


class FakeSurface(api.WebSurface):
    def __init__(self, sid: str = "ocp_cad_preview.viewer.1", *, visible: bool = True) -> None:
        self._id = sid
        self.posted: list[Any] = []
        self.handlers: list[Callable[[Any], None]] = []
        self._state: Any = None
        self.shown = visible
        self.fail_post: BaseException | None = None

    @property
    def id(self) -> str:
        return self._id

    def post(self, message: Any) -> None:
        if self.fail_post is not None:
            raise self.fail_post
        json.dumps(message)  # JSON only, like the editor
        self.posted.append(message)

    def on_message(self, handler: Callable[[Any], None]) -> api.Disposable:
        self.handlers.append(handler)
        return api.Disposable()

    def send(self, message: Any) -> None:
        """The page posts ``message`` (``u3k.post``)."""
        for h in list(self.handlers):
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
        return self.shown

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.posted if isinstance(m, dict) and m.get("kind") == kind]

    def last(self, kind: str) -> dict[str, Any]:
        found = self.of(kind)
        assert found, f"no {kind!r} message in {[m.get('kind') for m in self.posted]}"
        return found[-1]


class FakeDialog(FakeSurface, api.WebDialog):
    def __init__(self, entry: str, title: str, data: Any) -> None:
        super().__init__(f"ocp_cad_preview.dialog.{entry}")
        self.entry = entry
        self.title = title
        self.data = data
        self._done = False
        self._result: Any = None
        self._then: list[Callable[[Any], None]] = []
        self._future: concurrent.futures.Future[Any] = concurrent.futures.Future()

    @property
    def done(self) -> bool:
        return self._done

    def result(self) -> Any:
        if not self._done:
            raise RuntimeError("open")
        return self._result

    def then(self, fn: Callable[[Any], None]) -> None:
        if self._done:
            fn(self._result)
        else:
            self._then.append(fn)

    def close(self, result: Any = None) -> None:
        if self._done:
            return
        self._done, self._result = True, result
        self._future.set_result(result)
        for fn in self._then:
            fn(result)

    def future(self) -> concurrent.futures.Future[Any]:
        return self._future


class ScriptedBackend(api.Backend):
    """Answers each method with the next scripted result (a value, an exception, or a
    callable of the params); ``run`` by default: the sample model, objects ``/plate`` and
    ``/pin`` (show_object lines 5 and 6)."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, Any, float | None]] = []
        self.answers: dict[str, list[Any]] = {}
        self.progress: list[Any] = []  # streamed before a run's result
        self.stopped = 0
        self.cancelled = 0
        self.runs = 0
        self._state: api.BackendState = "stopped"
        self.state_handlers: list[Callable[[api.BackendState], None]] = []

    def answer(self, method: str, *results: Any) -> None:
        self.answers.setdefault(method, []).extend(results)

    def ok_run(self, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "run": self.runs,
            "status": "ok",
            "library": "cadquery",
            "model": sample_model(),
            "objects": [
                obj("/Group/plate", params.get("file"), 5, "#e8b024"),
                obj("/Group/pin", params.get("file"), 6, "#5b9bd5"),
            ],
            "variables": [
                {"name": "plate", "type": "Workplane", "value": "<Workplane>", "cad": True},
                {"name": "n", "type": "int", "value": "3", "cad": False},
            ],
            "error": None,
            "log": [*self.progress_lines(), log("stdout", "done")],
            "duration_ms": 1234,
        }

    def progress_lines(self) -> list[Any]:
        return [p["log"] for p in self.progress if isinstance(p, dict) and "log" in p]

    @property
    def name(self) -> str:
        return "main"

    @property
    def state(self) -> api.BackendState:
        return self._state

    async def request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: float | None = None,
        on_progress: Callable[[Any], None] | None = None,
    ) -> Any:
        self.requests.append((method, params, timeout))
        self._state = "ready"
        if method == "run":
            self.runs += 1
            if on_progress is not None:
                for p in self.progress:
                    on_progress(p)
        queue = self.answers.get(method)
        if queue:
            answer = queue.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer(params) if callable(answer) else answer
        if method == "run":
            return self.ok_run(params)
        return {}

    def notify(self, method: str, params: Any = None) -> None: ...

    def on_notification(self, method: str, fn: Callable[[Any], None]) -> api.Disposable:
        return api.Disposable()

    def on_state(self, fn: Callable[[api.BackendState], None]) -> api.Disposable:
        self.state_handlers.append(fn)
        return api.Disposable()

    def cancel_all(self) -> None:
        self.cancelled += 1

    async def stop(self) -> None:
        self.stopped += 1
        self._state = "stopped"

    def methods(self) -> list[str]:
        return [m for m, _p, _t in self.requests]

    def params(self, method: str) -> Any:
        return next(p for m, p, _t in reversed(self.requests) if m == method)


def obj(path: str, file: Any, line: int, color: str, **extra: Any) -> dict[str, Any]:
    return {
        "path": path,
        "name": path.rsplit("/", 1)[-1],
        "parent": None,
        "kind": "cadquery.Workplane",
        "file": file,
        "line": line,
        "color": color,
        "alpha": 1.0,
        "edge_color": "#707070",
        "debug": False,
        "children": [],
        **extra,
    }


def log(level: str, message: str) -> dict[str, Any]:
    return {"time": 1_700_000_000.0, "level": level, "message": message}


def error_result(file: str, line: int, message: str = "boom") -> dict[str, Any]:
    return {
        "run": 9,
        "status": "error",
        "library": "cadquery",
        "model": None,
        "objects": [],
        "variables": [],
        "error": {
            "type": "ValueError",
            "message": message,
            "frames": [
                {"file": "/elsewhere/lib.py", "line": 40, "name": "helper", "text": "x"},
                {"file": file, "line": line, "name": "<module>", "text": "raise"},
                {"file": "/site-packages/cadquery/cq.py", "line": 99, "name": "f", "text": ""},
            ],
        },
        "log": [log("stderr", "Traceback …")],
        "duration_ms": 10,
    }


class CadWindow(FakeWindow):
    def __init__(self, root: Path | None = None) -> None:
        super().__init__(root)
        self.dialogs: list[FakeDialog] = []
        self.panels: list[tuple[list[api.QuickItem], Callable[[api.QuickItem], None]]] = []
        self.opened: list[tuple[str, int | None]] = []
        self.titles: list[str | None] = []

    def add(self, view: FakeView) -> FakeView:
        self._views.append(view)
        return view

    def activate(self, view: FakeView) -> None:
        self._views.remove(view)
        self._views.append(view)

    def new_file(
        self,
        text: str = "",
        *,
        title: str | None = None,
        syntax: str | None = None,
        state: dict[str, Any] | None = None,
    ) -> api.View:
        view = CadView(text, syntax=syntax or "plain")
        view.state = dict(state or {})
        self.titles.append(title)
        self._views.append(view)
        return view

    def open_file(
        self,
        path: str | Path,
        *,
        line: int | None = None,
        column: int = 0,
        then: Callable[[api.View], None] | None = None,
    ) -> None:
        self.opened.append((str(path), line))

    def web_dialog(
        self,
        entry: str,
        *,
        title: str,
        size: tuple[int, int] = (640, 480),
        data: Any = None,
    ) -> api.WebDialog:
        d = FakeDialog(entry, title, data)
        self.dialogs.append(d)
        return d

    def quick_panel(
        self,
        items: Sequence[api.QuickItem],
        on_select: Callable[[api.QuickItem], None],
        *,
        placeholder: str = "",
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        self.panels.append((list(items), on_select))

    def pick(self, text: str) -> None:
        items, fn = self.panels[-1]
        fn(next(i for i in items if i.text == text))


class CadContext(FakeContext):
    """A plugin context with the API 1.2 parts of the CAD preview."""

    def __init__(self, window: CadWindow, settings: dict[str, Any] | None = None) -> None:
        super().__init__("ocp_cad_preview", window, settings)
        self.fake_backend = ScriptedBackend()
        self.backend_args: list[tuple[str, dict[str, Any]]] = []
        self.providers: dict[str, dict[str, Any]] = {}
        self.panes: dict[str, FakeSurface] = {}
        self.pane_args: dict[str, dict[str, Any]] = {}
        self.context: dict[tuple[str, int | None], Any] = {}
        self.executed: list[tuple[str, dict[str, Any] | None]] = []

        def execute(command_id: str, args: dict[str, Any] | None = None) -> bool:
            self.executed.append((command_id, args))
            return True

        self._commands.execute = execute  # type: ignore[method-assign]

    def backend(self, name: str = "main", **kwargs: Any) -> api.Backend:
        self.backend_args.append((name, kwargs))
        return self.fake_backend

    def preview_provider(self, provider_id: str, **kwargs: Any) -> api.Disposable:
        self.providers[provider_id] = kwargs
        return api.Disposable()

    def web_pane(self, pane_id: str, **kwargs: Any) -> api.WebSurface:
        self.pane_args[pane_id] = kwargs
        surface = self.panes.setdefault(
            pane_id, FakeSurface(f"ocp_cad_preview.{pane_id}", visible=False)
        )
        return surface

    def set_context(
        self, key: str, value: api.ContextValue | None, *, view: api.View | None = None
    ) -> None:
        self.context[(key, view.id if view is not None else None)] = value

    def run_all(self, limit: int = 50) -> None:
        """Run queued work until nothing is left (callbacks may queue more)."""
        for _ in range(limit):
            if not self.pending:
                return
            self.drain()
        raise AssertionError("work keeps coming")

    def discard(self) -> None:
        for p in self.pending:
            close = getattr(p.work, "close", None)
            if close is not None:
                close()
        self.pending.clear()

    def run_cmd(self, command_id: str, view: api.View | None = None, **args: Any) -> None:
        cmd = self._commands.registered[command_id]
        cmd.fn(api.CommandContext(self.window, view, "palette"), **args)

    def open_preview(self, view: api.View) -> FakeSurface:
        """The tab shows its 3D preview: the factory runs, the page says hello."""
        surface = FakeSurface(f"ocp_cad_preview.viewer.{view.id}")
        session = self.providers["viewer"]["factory"](view, surface)
        session.shown()
        surface.send({"kind": "hello", "webgl2": True, "version": "5.2.1"})
        return surface


async def done(value: Any = None) -> Any:
    await asyncio.sleep(0)
    return value
