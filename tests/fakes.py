"""Test doubles of the editor side of ``untitled3000.api`` (the real ABCs, implemented in
memory) and of the planned save-participant chain (plugin API 1.1, "E2")."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Coroutine, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from untitled3000 import api


class FakeView(api.View):
    _next_id = 1

    def __init__(self, text: str = "", *, path: Path | None = None, syntax: str = "python") -> None:
        self._text = text
        self._path = path
        self._syntax = syntax
        self._alive = True
        self._selections: list[api.Region] = [api.Region(0, 0)]
        self._depth = 0
        self.edit_groups = 0
        self.edits_outside_group = 0
        self.ops: list[tuple[str, int, int, str]] = []  # (kind, begin, end, text)
        self._id = FakeView._next_id
        FakeView._next_id += 1

    # -- test helpers
    def close(self) -> None:
        self._alive = False

    def type_text(self, pos: int, text: str) -> None:
        """The user typing (not through the plugin)."""
        self._text = self._text[:pos] + text + self._text[pos:]

    # -- api.View
    @property
    def id(self) -> int:
        return self._id

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def syntax(self) -> str:
        return self._syntax

    @property
    def is_dirty(self) -> bool:
        return False

    @property
    def is_alive(self) -> bool:
        return self._alive

    def text(self) -> str:
        return self._text

    def substr(self, region: api.Region) -> str:
        return self._text[region.begin : region.end]

    def length(self) -> int:
        return len(self._text)

    def _line_starts(self) -> list[int]:
        starts = [0]
        for i, ch in enumerate(self._text):
            if ch == "\n":
                starts.append(i + 1)
        return starts

    def line_count(self) -> int:
        return len(self._line_starts())

    def line_of(self, pos: int) -> int:
        return sum(1 for s in self._line_starts()[1:] if s <= pos)

    def line_region(self, line: int) -> api.Region:
        starts = self._line_starts()
        begin = starts[line]
        end = starts[line + 1] - 1 if line + 1 < len(starts) else len(self._text)
        return api.Region(begin, end)

    def selections(self) -> list[api.Region]:
        return list(self._selections)

    def set_selections(
        self, regions: Sequence[api.Region | tuple[int, int]], main: int = 0
    ) -> None:
        out = [r if isinstance(r, api.Region) else api.Region(*r) for r in regions]
        if not out:
            raise ValueError("set_selections needs at least one region")
        self._selections = out[main:] + out[:main]

    def insert(self, pos: int, text: str) -> None:
        self._record("insert", pos, pos, text)
        self._text = self._text[:pos] + text + self._text[pos:]

    def replace(self, region: api.Region, text: str) -> None:
        self._record("replace", region.begin, region.end, text)
        self._text = self._text[: region.begin] + text + self._text[region.end :]

    def _record(self, kind: str, a: int, b: int, text: str) -> None:
        if self._depth == 0:
            self.edits_outside_group += 1
        self.ops.append((kind, a, b, text))

    def edit(self) -> AbstractContextManager[None]:
        @contextmanager
        def group() -> Iterator[None]:
            if self._depth == 0:
                self.edit_groups += 1
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1

        return group()

    def highlight(
        self,
        key: str,
        regions: Iterable[api.Region],
        *,
        style: api.HighlightStyle = "box",
        color: str | None = None,
    ) -> None: ...

    def mark_lines(self, key: str, lines: Iterable[int], *, color: str | None = None) -> None: ...

    def annotate(self, key: str, line: int, text: str | None) -> None: ...

    def clear_decorations(self, key: str | None = None) -> None: ...


class FakeWindow(api.Window):
    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self.statuses: list[str] = []
        self.errors: list[str] = []
        self._views: list[api.View] = []

    @property
    def project_root(self) -> Path | None:
        return self._root

    def active_view(self) -> api.View | None:
        return self._views[-1] if self._views else None

    def views(self) -> list[api.View]:
        return list(self._views)

    def open_file(
        self,
        path: str | Path,
        *,
        line: int | None = None,
        column: int = 0,
        then: Callable[[api.View], None] | None = None,
    ) -> None:
        raise NotImplementedError

    def new_file(
        self, text: str = "", *, title: str | None = None, syntax: str | None = None
    ) -> api.View:
        view = FakeView(text, syntax=syntax or "plain")
        self._views.append(view)
        return view

    def status_message(self, text: str, timeout: float = 4.0) -> None:
        self.statuses.append(text)

    def show_error(self, text: str) -> None:
        self.errors.append(text)

    def quick_panel(
        self,
        items: Sequence[api.QuickItem],
        on_select: Callable[[api.QuickItem], None],
        *,
        placeholder: str = "",
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        raise NotImplementedError


class FakeLogger(api.Logger):
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []

    def debug(self, message: str) -> None:
        self.lines.append(("debug", message))

    def info(self, message: str) -> None:
        self.lines.append(("info", message))

    def warning(self, message: str) -> None:
        self.lines.append(("warning", message))

    def error(self, message: str) -> None:
        self.lines.append(("error", message))

    def exception(self, message: str) -> None:
        self.lines.append(("exception", message))

    def text(self, level: str | None = None) -> str:
        return "\n".join(m for lv, m in self.lines if level is None or lv == level)


@dataclass
class Registered:
    fn: Callable[..., Any]
    title: str | None
    kind: str
    when: str | None


class FakeCommands(api.Commands):
    """Like the editor: a registration joins the plugin's subscriptions."""

    def __init__(self, subscriptions: api.Subscriptions) -> None:
        self.registered: dict[str, Registered] = {}
        self._subscriptions = subscriptions

    def execute(self, command_id: str, args: dict[str, Any] | None = None) -> bool:
        return False

    def exists(self, command_id: str) -> bool:
        return command_id in self.registered

    def register(
        self,
        command_id: str,
        fn: Callable[..., Any],
        *,
        title: str | None = None,
        kind: api.CommandKind = "window",
        when: str | None = None,
        description: str | None = None,
    ) -> api.Disposable:
        self.registered[command_id] = Registered(fn, title, kind, when)

        def unregister() -> None:
            self.registered.pop(command_id, None)

        return self._subscriptions.add(unregister)


class FakeEvents(api.Events):
    def on(self, name: str, handler: Callable[[api.Event], None]) -> api.Disposable:
        return api.Disposable()


class FakeSettings(api.Settings):
    def __init__(self, own: dict[str, Any] | None = None) -> None:
        self.own: dict[str, Any] = dict(own or {})

    def get(self, key: str, default: Any = None, *, syntax: str | None = None) -> Any:
        return default

    def get_own(self, key: str, default: Any = None) -> Any:
        return self.own.get(key, default)


class FakeTask(api.Task):
    def __init__(self) -> None:
        self.cancelled = False
        self._done = False

    def cancel(self) -> None:
        self.cancelled = True

    @property
    def done(self) -> bool:
        return self._done


@dataclass
class _Pending:
    work: Callable[[], Any] | Coroutine[Any, Any, Any]
    on_done: Callable[[Any], None] | None
    on_error: Callable[[BaseException], None] | None
    task: FakeTask


class FakeContext(api.PluginContext):
    """A plugin context on API 1.0. ``run_async`` queues the work; :meth:`drain` runs it
    (``asyncio.run``) and calls the callbacks — like the editor's loop + GUI thread, with
    a point in between where a test can change the buffer."""

    def __init__(
        self, name: str, window: FakeWindow | None, settings: dict[str, Any] | None = None
    ) -> None:
        self.subscriptions = api.Subscriptions()
        self._name = name
        self._window = window
        self._commands = FakeCommands(self.subscriptions)
        self._settings = FakeSettings(settings)
        self._log = FakeLogger()
        self.pending: list[_Pending] = []
        self.errors: list[BaseException] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def version(self) -> str:
        return "0.1.0"

    @property
    def path(self) -> Path:
        return Path(".")

    @property
    def commands(self) -> FakeCommands:
        return self._commands

    @property
    def events(self) -> api.Events:
        return FakeEvents()

    @property
    def settings(self) -> FakeSettings:
        return self._settings

    @property
    def log(self) -> FakeLogger:
        return self._log

    @property
    def window(self) -> FakeWindow | None:
        return self._window

    def run_async[T](
        self,
        work: Callable[[], T] | Coroutine[Any, Any, T],
        *,
        on_done: Callable[[T], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> api.Task:
        task = FakeTask()
        self.pending.append(_Pending(work, on_done, on_error, task))
        return task

    def drain(self) -> None:
        pending, self.pending = self.pending, []
        for p in pending:
            work = p.work
            if p.task.cancelled:
                if inspect.iscoroutine(work):
                    work.close()
                continue
            try:
                result = asyncio.run(work) if inspect.iscoroutine(work) else work()  # type: ignore[arg-type]
            except BaseException as e:
                p.task._done = True
                if p.on_error is not None:
                    p.on_error(e)
                else:
                    self.errors.append(e)
                continue
            p.task._done = True
            if p.on_done is not None:
                p.on_done(result)

    def run_command(self, command_id: str, view: api.View) -> None:
        cmd = self._commands.registered[command_id]
        cmd.fn(api.CommandContext(self._window, view, "palette"))


# -- the planned save participants (plugin API 1.1, "E2") -----------------------------------
@dataclass(frozen=True)
class WillSave:
    view: api.View | None
    path: Path | None
    text: str
    syntax: str
    reason: str = "manual"


@dataclass
class Participant:
    plugin: str
    fn: Callable[[WillSave], Any]
    order: int
    languages: tuple[str, ...] | None


@dataclass
class SaveChain:
    """The editor side of E2: participants run one after another in ascending ``order``
    (ties: plugin name), each on the previous one's output; a failing one is skipped."""

    participants: list[Participant] = field(default_factory=list)
    skipped: list[tuple[str, BaseException]] = field(default_factory=list)

    def context(
        self, name: str, window: FakeWindow | None, settings: dict[str, Any] | None = None
    ) -> FakeContext:
        chain = self

        class E2Context(FakeContext):
            def on_will_save(
                self,
                participant: Callable[[WillSave], Any],
                *,
                order: int = 100,
                languages: Sequence[str] | None = None,
            ) -> api.Disposable:
                entry = Participant(
                    name, participant, order, tuple(languages) if languages else None
                )
                chain.participants.append(entry)
                return self.subscriptions.add(lambda: chain.participants.remove(entry))

        return E2Context(name, window, settings)

    async def run(self, text: str, *, path: Path | None, syntax: str = "python") -> str:
        for p in sorted(self.participants, key=lambda p: (p.order, p.plugin)):
            if p.languages is not None and syntax not in p.languages:
                continue
            try:
                result = p.fn(WillSave(None, path, text, syntax))
                if inspect.isawaitable(result):
                    result = await result
            except Exception as e:
                self.skipped.append((p.plugin, e))
                continue
            if isinstance(result, str):
                text = result
        return text
