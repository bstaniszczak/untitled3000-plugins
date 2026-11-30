"""The engine's :class:`~..engine.core.Buffer` on top of an ``api.View``."""

from __future__ import annotations

from untitled3000 import api

from . import shim


class ViewBuffer:
    """Line-based access to a view. Line breaks are read once per instance (one key)."""

    def __init__(self, view: api.View) -> None:
        self.view = view
        self._eol: str | None = None

    def line_count(self) -> int:
        return self.view.line_count()

    def line(self, n: int) -> str:
        return self.view.substr(self.view.line_region(n))

    def line_start(self, n: int) -> int:
        return self.view.line_region(n).begin

    def line_of(self, pos: int) -> int:
        return self.view.line_of(pos)

    def length(self) -> int:
        return self.view.length()

    def eol(self) -> str:
        if self._eol is None:
            self._eol = "\n"
            if self.view.line_count() > 1:
                end = self.view.line_region(0).end
                nxt = self.view.line_region(1).begin
                self._eol = self.view.substr(api.Region(end, nxt)) or "\n"
        return self._eol

    def text(self) -> str:
        return self.view.text()

    def text_range(self, a: int, b: int) -> str:
        return self.view.substr(api.Region(a, b))

    def set_selection(self, anchor: int, caret: int) -> None:
        n = self.view.length()
        self.view.set_selections([(max(0, min(anchor, n)), max(0, min(caret, n)))])

    def set_selections(self, ranges: list[tuple[int, int]]) -> None:
        n = self.view.length()
        clamp = [(max(0, min(a, n)), max(0, min(b, n))) for a, b in ranges]
        if clamp:
            self.view.set_selections(clamp, main=len(clamp) - 1)

    def visible(self) -> tuple[int, int] | None:
        return shim.visible_lines(self.view)

    def caret(self) -> int:
        sels = self.view.selections()
        return sels[0].b if sels else 0

    def set_caret(self, pos: int) -> None:
        pos = max(0, min(pos, self.view.length()))
        self.view.set_selections([(pos, pos)])

    def replace(self, a: int, b: int, text: str) -> None:
        if a == b:
            self.view.insert(a, text)
        else:
            self.view.replace(api.Region(a, b), text)
