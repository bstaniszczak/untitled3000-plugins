"""Fakes for the settings editor's tests: a web pane that records what the plugin posts and
lets a test act as the page, and a context on plugin API 1.6 (schema, writes)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from untitled3000 import api

from settings_editor import main as plugin
from tests.fakes import FakeContext, FakeSettingInfo, FakeWindow

SCHEMA = [
    FakeSettingInfo("editor.font_size", 14, "integer", "The font size in points", "appearance"),
    FakeSettingInfo("editor.word_wrap", False, "boolean", "Wrap long lines", "appearance"),
    FakeSettingInfo("editor.rulers", [80, 100], "array", "Columns with a ruler", "layout"),
    FakeSettingInfo("files.encoding", "utf-8", "string", "The default encoding", "files"),
    FakeSettingInfo("files.trim_ratio", 0.5, "number", "A ratio", "files"),
    FakeSettingInfo(
        "lsp.servers",
        {"pyright": {"command": "pyright-langserver", "args": ["--stdio"]}},
        "object",
        "Language servers by name",
        "servers",
        "machine",
        docs={"pyright.command": "The program to start"},
    ),
    FakeSettingInfo("hello.greeting", "Hi", "string", "A greeting", "", "any", "hello"),
]


class FakeSurface(api.WebSurface):
    def __init__(self, sid: str) -> None:
        self._id = sid
        self.posted: list[Any] = []
        self.handlers: list[Callable[[Any], None]] = []
        self._state: Any = None
        self.focused = 0
        self.visible_handlers: list[Callable[[bool], None]] = []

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

    @property
    def visible(self) -> bool:
        return True

    def on_blob(self, handler: Callable[[str, bytes], None]) -> api.Disposable:
        return api.Disposable()

    def on_visible(self, handler: Callable[[bool], None]) -> api.Disposable:
        self.visible_handlers.append(handler)
        return api.Disposable()

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [m for m in self.posted if isinstance(m, dict) and m.get("kind") == kind]


class SeContext(FakeContext):
    def __init__(
        self,
        *,
        schema: Sequence[FakeSettingInfo] | None = None,
        root: Path | None = None,
        permissions: Iterable[str] | None = ("settings.write_any",),
        own: dict[str, Any] | None = None,
        project: dict[str, Any] | None = None,
        trusted: bool = True,
    ) -> None:
        super().__init__(
            "settings_editor",
            FakeWindow(root),
            own,
            project_settings=project,
            trusted=trusted,
            schema=SCHEMA if schema is None else schema,
            permissions=permissions,
        )
        self.settings.project_open = root is not None
        self.settings.trusted = trusted
        self.surfaces: dict[str, FakeSurface] = {}

    def web_pane(self, pane_id: str, **kwargs: Any) -> FakeSurface:
        return self.surfaces.setdefault(pane_id, FakeSurface(f"settings_editor.{pane_id}"))

    @property
    def pane(self) -> FakeSurface:
        return self.surfaces[plugin.PANE]


def start(**kwargs: Any) -> SeContext:
    ctx = SeContext(**kwargs)
    plugin.activate(ctx)
    return ctx
