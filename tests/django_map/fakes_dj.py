"""In-memory stand-ins for the editor's API 1.2 parts the Django map uses: providers, web
panes, quick panels, ``open_file`` — and backends: the static one runs its real handlers in
this process, the live one is either the real runner with Django (:class:`RunnerBackend`)
or a scripted fake (:class:`ScriptedBackend`)."""

from __future__ import annotations

import asyncio
import inspect
import queue
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, ClassVar

from untitled3000 import api
from untitled3000.api.backend import BACKEND_STOPPED

from django_map.django_map_backend import static
from tests.fakes import FakeContext, FakeView, FakeWindow

from .runner import Runner, RunnerError


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class FakeServer:
    """The parts of the runner's ``Server`` the handlers use."""

    Error = RpcError

    def __init__(self, plugin_dir: str = "") -> None:
        self.methods: dict[str, Callable[..., Any]] = {}
        self.plugin_dir = plugin_dir

    def method(self, name: str | None = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.methods[name or fn.__name__] = fn
            return fn

        return deco

    def on_shutdown(self, fn: Callable[[], Any]) -> None: ...

    def progress(self, value: Any) -> None: ...

    def cancelled(self) -> bool:
        return False


class BaseBackend(api.Backend):
    def __init__(self, name: str) -> None:
        self._name = name
        self._state: api.BackendState = "stopped"
        self.requests: list[tuple[str, Any]] = []
        self.stopped = 0
        self.state_handlers: list[Callable[[api.BackendState], None]] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def state(self) -> api.BackendState:
        return self._state

    def set_state(self, state: api.BackendState) -> None:
        self._state = state
        for fn in self.state_handlers:
            fn(state)

    def notify(self, method: str, params: Any = None) -> None: ...

    def on_notification(self, method: str, fn: Callable[[Any], None]) -> api.Disposable:
        return api.Disposable()

    def on_state(self, fn: Callable[[api.BackendState], None]) -> api.Disposable:
        self.state_handlers.append(fn)
        return api.Disposable()

    def cancel_all(self) -> None: ...

    # plugin API 1.3 (editor 0.5.0): path mapping; the Django map maps paths itself
    def local_path(self, remote: str) -> Path | None:
        return Path(remote)

    def remote_path(self, local: Path | str) -> str | None:
        return str(local)

    async def stop(self) -> None:
        self.stopped += 1
        self.set_state("stopped")

    def methods(self) -> list[str]:
        return [m for m, _ in self.requests]


class StaticBackend(BaseBackend):
    """The static backend's real handlers, in this process."""

    def __init__(self) -> None:
        super().__init__("static")
        self.server = FakeServer()
        static.setup(self.server)

    async def request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: float | None = None,
        on_progress: Callable[[Any], None] | None = None,
    ) -> Any:
        self.requests.append((method, params))
        self._state = "ready"
        try:
            return self.server.methods[method](params)
        except RpcError as e:
            raise api.BackendError(e.code, e.message, e.data) from None


class ScriptedBackend(BaseBackend):
    """Answers from ``answers[method]`` (a value, an exception to raise, or a callable
    ``fn(params)``); ``hang`` methods wait until the request times out."""

    def __init__(self, name: str = "main") -> None:
        super().__init__(name)
        self.answers: dict[str, Any] = {}
        self.hang: set[str] = set()

    async def request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: float | None = None,
        on_progress: Callable[[Any], None] | None = None,
    ) -> Any:
        self.requests.append((method, params))
        if method in self.hang:
            await asyncio.sleep(timeout or 0.01)
            raise TimeoutError
        answer = self.answers.get(method)
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            return answer(params)
        self._state = "ready"
        return answer


class RunnerBackend(BaseBackend):
    """The live backend in a real process (the editor's runner + Django); ``stop`` ends the
    process, the next request starts a new one — like the editor."""

    def __init__(self, cwd: Path, env: dict[str, str] | None = None) -> None:
        super().__init__("main")
        self.cwd = cwd
        self.env = env
        self.runner: Runner | None = None
        self.lock = threading.Lock()
        self.starts = 0

    def _runner(self) -> Runner:
        with self.lock:
            if self.runner is None:
                self.runner = Runner("django_map_backend.live", self.cwd, env=self.env)
                self.starts += 1
            return self.runner

    async def request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: float | None = None,
        on_progress: Callable[[Any], None] | None = None,
    ) -> Any:
        self.requests.append((method, params))

        def call() -> Any:
            return self._runner().request(method, params, timeout=timeout or 120)

        try:
            result = await asyncio.to_thread(call)
        except RunnerError as e:
            raise api.BackendError(e.code, e.message, e.data) from None
        except queue.Empty:
            raise TimeoutError from None
        self._state = "ready"
        return result

    async def stop(self) -> None:
        self.close()
        await super().stop()

    def close(self) -> None:
        with self.lock:
            if self.runner is not None:
                self.runner.close()
                self.runner = None


def stopped() -> api.BackendError:
    return api.BackendError(BACKEND_STOPPED, "stopped")


class FakeSurface(api.WebSurface):
    def __init__(self, sid: str) -> None:
        self._id = sid
        self.posted: list[Any] = []
        self.handlers: list[Callable[[Any], None]] = []
        self._state: Any = None
        self.shown = False
        self.focused = 0

    @property
    def id(self) -> str:
        return self._id

    def post(self, message: Any) -> None:
        self.posted.append(message)

    def on_message(self, handler: Callable[[Any], None]) -> api.Disposable:
        self.handlers.append(handler)
        return api.Disposable()

    def send(self, message: Any) -> None:
        """The page posts ``message``."""
        for h in list(self.handlers):
            h(message)

    @property
    def state(self) -> Any:
        return self._state

    def set_state(self, state: Any) -> None:
        self._state = state

    def reload(self) -> None: ...

    def focus(self) -> None:
        self.focused += 1
        self.shown = True

    @property
    def visible(self) -> bool:
        return self.shown

    # plugin API 1.3 (editor 0.5.0)
    def on_blob(self, handler: Callable[[str, bytes], None]) -> api.Disposable:
        return api.Disposable()

    def on_visible(self, handler: Callable[[bool], None]) -> api.Disposable:
        return api.Disposable()

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.posted if isinstance(m, dict) and m.get("kind") == kind]


class DjWindow(FakeWindow):
    def __init__(self, root: Path | None = None) -> None:
        super().__init__(root)
        self.opened: list[tuple[Path, int | None]] = []
        self.panels: list[tuple[list[api.QuickItem], Callable[[api.QuickItem], None]]] = []

    def add(self, view: FakeView) -> FakeView:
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
        self.opened.append((Path(path), line))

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


class DjContext(FakeContext):
    """A plugin context with the parts of API 1.2 the Django map uses."""

    made: ClassVar[list[DjContext]] = []  # closed after each test (conftest.py)

    def __init__(
        self,
        window: DjWindow,
        settings: dict[str, Any] | None = None,
        *,
        live: api.Backend | None = None,
        trusted: bool | None = True,
    ) -> None:
        super().__init__("django_map", window, settings, trusted=bool(trusted))
        if trusted is None:  # an editor before 0.6.0: no ctx.is_trusted
            self.is_trusted = None  # type: ignore[assignment,method-assign]
        DjContext.made.append(self)
        self.live: Any = live if live is not None else ScriptedBackend()
        self.static = StaticBackend()
        self.backend_calls: list[tuple[str, str]] = []
        self.definitions: list[Callable[..., Any]] = []
        self.hovers: list[Callable[..., Any]] = []
        self.panes: dict[str, FakeSurface] = {}
        self.executed: list[tuple[str, Any]] = []

        def execute(command_id: str, args: dict[str, Any] | None = None) -> bool:
            self.executed.append((command_id, args))
            return True

        self._commands.execute = execute  # type: ignore[method-assign]

    def backend(self, name: str = "main", **kwargs: Any) -> api.Backend:
        self.backend_calls.append((name, str(kwargs.get("env"))))
        return self.live if name == "main" else self.static

    def definition_provider(self, fn: Any, **kwargs: Any) -> api.Disposable:
        self.definitions.append(fn)
        self.definition_args = kwargs
        return api.Disposable()

    def hover_provider(self, fn: Any, **kwargs: Any) -> api.Disposable:
        self.hovers.append(fn)
        return api.Disposable()

    def web_pane(self, pane_id: str, **kwargs: Any) -> api.WebSurface:
        return self.panes.setdefault(pane_id, FakeSurface(f"django_map.{pane_id}"))

    def close(self) -> None:
        """Drop the work a test left queued (its coroutines never run)."""
        for p in self.pending:
            if inspect.iscoroutine(p.work):
                p.work.close()
        self.pending.clear()

    def run_all(self, limit: int = 100) -> None:
        for _ in range(limit):
            if not self.pending:
                return
            self.drain()
        raise AssertionError("work keeps coming")

    def run_cmd(self, command_id: str, view: api.View | None = None, **args: Any) -> None:
        cmd = self._commands.registered[command_id]
        cmd.fn(api.CommandContext(self.window, view, "palette"), **args)

    def resolve(self, value: Any) -> Any:
        """A provider's answer: an awaitable runs to its end (as the editor's loop would)."""
        if asyncio.iscoroutine(value):
            return asyncio.run(value)
        return value
