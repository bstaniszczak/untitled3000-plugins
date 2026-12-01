"""A stand-in for the editor's backend runner ``Server`` (the parts the CAD backend uses)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class RpcError(Exception):
    """What ``server.Error`` raises in the backend (``BackendError`` in the editor)."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class FakeServer:
    Error = RpcError

    def __init__(self) -> None:
        self.methods: dict[str, Callable[..., Any]] = {}
        self.progressed: list[Any] = []
        self.logged: list[str] = []

    def method(self, name: str | None = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.methods[name or fn.__name__] = fn
            return fn

        return deco

    def on_shutdown(self, fn: Callable[[], Any]) -> None:
        pass

    def progress(self, value: Any) -> None:
        self.progressed.append(value)

    def cancelled(self) -> bool:
        return False

    def log(self, *parts: Any) -> None:
        self.logged.append(" ".join(str(p) for p in parts))
