"""Code Peek — a quick look at the definition of a class, struct, enum, trait or interface,
for Python, Go, Rust, C and C++, without a language server.

* The **Peek pane** follows the caret: the type named by the word at the caret (anywhere in
  the project), else the type the caret is in — its skeleton (the source with method bodies
  folded), highlighted, with its bases, its subtypes, the methods defined elsewhere (Go
  receivers, Rust ``impl`` blocks, C++ ``A::f``) and the traits it implements; a click
  opens any of them.
* **Hover** on a type name shows its skeleton; **Go to Definition** (F12) finds it — handy
  in Go and Rust files, which have no language server in the editor.

The index is built by a backend in the plugin's own environment (tree-sitter and its
grammars). Only ``untitled3000.api`` and the standard library are imported here.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

from untitled3000 import api

NAME = "code_peek"
PANE = "peek"
GLOBS = [
    "*.py",
    "*.pyi",
    "*.go",
    "*.rs",
    "*.c",
    "*.h",
    "*.cc",
    "*.cpp",
    "*.cxx",
    "*.hpp",
    "*.hh",
    "*.hxx",
    "*.ino",
]
SUFFIXES = {
    ".py",
    ".pyi",
    ".go",
    ".rs",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".cxx",
    ".c++",
    ".hpp",
    ".hh",
    ".hxx",
    ".ino",
}
FENCE = {"python": "python", "go": "go", "rust": "rust", "c": "c", "cpp": "cpp"}
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
HOVER_LINES = 30
MAX_OVERLAY = 512 * 1024  # a bigger buffer is not sent: the backend uses the saved file
CARET_DEBOUNCE_S = 0.15  # the pane waits for the caret to rest this long
WORD_REACH = 200


def word_at(text: str, pos: int) -> str | None:
    """The identifier at (or just before) ``pos``."""
    start = max(0, pos - 200)
    for m in WORD.finditer(text, start, min(len(text), pos + 200)):
        if m.start() <= pos <= m.end():
            return m.group(0)
    return None


def word_in(view: api.View, pos: int) -> str | None:
    """The identifier at ``pos`` in ``view``, reading only the text around it."""
    start = max(0, pos - WORD_REACH)
    around = view.substr(api.Region(start, min(view.length(), pos + WORD_REACH)))
    return word_at(around, pos - start)


def handled(view: api.View) -> bool:
    return view.path is not None and view.path.suffix.lower() in SUFFIXES


class CodePeek:
    def __init__(self, ctx: api.PluginContext) -> None:
        self.ctx = ctx
        self.pane = ctx.web_pane(PANE)
        self.pane.on_message(self.from_pane)
        self._backend: api.Backend | None = None
        self.seq = 0
        self.last_key: tuple[Any, ...] | None = None
        self.edits = 0  # text_changed events seen (part of the pane's "nothing new" key)
        self.waiting = 0  # the latest debounced refresh

    def backend(self) -> api.Backend:
        if self._backend is None:
            self._backend = self.ctx.backend("index", module="peek_backend.server", env="plugin")
        return self._backend

    def params(self, view: api.View, **more: Any) -> dict[str, Any]:
        """What a request needs, read from ``view`` and the settings — on the GUI thread,
        before any coroutine runs. Without a project only the file's own folder is indexed
        (not its subfolders): a loose file in the home folder must not walk the disk. A
        buffer over ``MAX_OVERLAY`` characters is not sent (the saved file stands in)."""
        root = view.project_root
        return {
            "root": str(root) if root is not None else None,
            "path": str(view.path) if view.path is not None else None,
            "text": view.text() if view.length() <= MAX_OVERLAY else None,
            "max_files": self.max_files(),
            **more,
        }

    def max_files(self) -> int:
        """``code_peek.max_files``; a value that is not a positive whole number (a typo in
        the settings) falls back to the default instead of failing every request."""
        value = self.ctx.settings.get_own("max_files", 5000)
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 1:
            return 5000
        return int(value)

    # -- the pane -----------------------------------------------------------------------------
    def refresh(self, view: api.View | None, *, force: bool = False) -> None:
        # A refresh now (a tab switch, the pane opening, the command) supersedes a debounced
        # one still waiting: that one may be for the tab that was active before.
        self.waiting += 1
        if view is None or not view.is_alive or not handled(view):
            return
        if not force and (
            not self.pane.visible or not self.ctx.settings.get_own("follow_caret", True)
        ):
            return
        sel = view.selections()
        pos = sel[0].b if sel else 0
        name = word_in(view, pos)
        line = view.line_of(pos)
        key = (view.id, name, line if name is None else None, self.edits)
        if key == self.last_key and not force:
            return
        self.last_key = key
        self.seq += 1
        seq = self.seq
        params = self.params(view, name=name, line=line)  # read here, on the GUI thread
        backend = self.backend()

        async def ask() -> Any:
            return await backend.request("peek", params, timeout=20.0)

        def done(result: Any) -> None:
            if seq == self.seq:
                self.pane.post({"kind": "peek", **(result or {"type": None, "others": []})})

        def failed(exc: BaseException) -> None:
            if seq == self.seq:
                self.pane.post({"kind": "error", "message": str(exc)})

        self.ctx.run_async(ask(), on_done=done, on_error=failed)

    def follows(self, view: api.View | None) -> bool:
        return (
            view is not None
            and view.is_alive
            and handled(view)
            and self.pane.visible
            and bool(self.ctx.settings.get_own("follow_caret", True))
        )

    def is_active(self, view: api.View | None) -> bool:
        """``view`` is still the window's active view (a debounce must not refresh the pane
        for a tab the user has left)."""
        window = self.ctx.window
        active = window.active_view() if window is not None else None
        return view is not None and active is not None and active.id == view.id

    def later(self, view: api.View | None) -> None:
        """Refresh once the caret rested ``CARET_DEBOUNCE_S`` (a newer call replaces it)."""
        if not self.follows(view):
            return
        self.waiting += 1
        token = self.waiting

        def due(_: Any) -> None:
            if token == self.waiting and self.is_active(view):
                self.refresh(view)

        self.ctx.run_async(asyncio.sleep(CARET_DEBOUNCE_S), on_done=due)

    def on_caret(self, e: api.Event) -> None:
        self.later(e.view)

    def on_text(self, e: api.Event) -> None:
        self.edits += 1  # the text differs: the same word may now be another type
        self.later(e.view)

    def on_activated(self, e: api.Event) -> None:
        self.refresh(e.view)

    def from_pane(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        window = self.ctx.window
        if msg.get("kind") == "ready":
            self.last_key = None
            self.refresh(window.active_view() if window is not None else None, force=True)
        elif msg.get("kind") == "open" and window is not None:
            path, line = msg.get("path"), msg.get("line")
            if isinstance(path, str) and isinstance(line, int) and line >= 0:
                window.open_file(Path(path), line=line)

    # -- hover / go to definition -------------------------------------------------------------
    # Called on the GUI thread: everything from the view and the settings is read here, the
    # returned coroutine only talks to the backend (it runs on the editor's asyncio loop).
    def find_params(self, view: api.View, pos: int) -> dict[str, Any] | None:
        if not handled(view):
            return None
        name = word_in(view, pos)
        return None if name is None else self.params(view, name=name)

    @staticmethod
    async def ask_find(backend: api.Backend, params: dict[str, Any]) -> list[dict[str, Any]]:
        return list(await backend.request("find", params, timeout=10.0) or [])

    def hover(self, view: api.View, pos: int) -> Coroutine[Any, Any, api.Hover | None] | None:
        if not self.ctx.settings.get_own("hover", True):
            return None
        params = self.find_params(view, pos)
        if params is None:
            return None
        root, backend = view.project_root, self.backend()

        async def answer() -> api.Hover | None:
            found = await self.ask_find(backend, params)
            return api.Hover(hover_markdown(found[0], len(found) - 1, root)) if found else None

        return answer()

    def definition(
        self, view: api.View, pos: int
    ) -> Coroutine[Any, Any, list[api.Location] | None] | None:
        if not self.ctx.settings.get_own("definitions", True):
            return None
        params = self.find_params(view, pos)
        if params is None:
            return None
        backend = self.backend()

        async def answer() -> list[api.Location] | None:
            found = await self.ask_find(backend, params)
            return [
                api.Location(Path(t["path"]), t["line"], 0, title=f"{t['kind']} {t['name']}")
                for t in found
            ] or None

        return answer()

    # -- commands -----------------------------------------------------------------------------
    def cmd_toggle(self, c: api.CommandContext) -> None:
        """Show or hide the Peek pane."""
        self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.{PANE}"})

    def cmd_peek(self, c: api.CommandContext) -> None:
        """Show the type at the caret in the Peek pane."""
        self.pane.focus()
        self.last_key = None
        self.refresh(c.view, force=True)


def fence_for(lines: list[str]) -> str:
    """A backtick fence longer than any backtick run in ``lines`` (at least three)."""
    longest = max((len(m) for line in lines for m in re.findall(r"`+", line)), default=0)
    return "`" * max(3, longest + 1)


def hover_markdown(t: dict[str, Any], more: int, root: Path | None) -> str:
    where = Path(t["path"])
    if root is not None:
        with contextlib.suppress(ValueError):
            where = where.relative_to(root)
    head = f"**{t['kind']} {t['name']}**"
    if t.get("bases"):
        head += " : " + ", ".join(f"`{b}`" for b in t["bases"][:6])
    head += f" · `{where}:{t['line'] + 1}`"
    lines = t["skeleton"].splitlines()
    if len(lines) > HOVER_LINES:
        lines = [*lines[:HOVER_LINES], "…"]
    fence = fence_for(lines)
    parts = [head, "", f"{fence}{FENCE.get(t['lang'], '')}", *lines, fence]
    extra = t.get("extra") or []
    if extra:
        parts.append(
            f"{len(extra)} more method(s) elsewhere: "
            + ", ".join(f"`{m['name']}`" for m in extra[:8])
        )
    if t.get("implements"):
        parts.append("Implements " + ", ".join(f"`{x}`" for x in t["implements"][:8]))
    if more > 0:
        parts.append(f"{more} other definition(s) of `{t['name']}` (F12 lists them)")
    return "\n".join(parts)


PEEK: CodePeek | None = None  # the running instance (tests, diagnosis)


def activate(ctx: api.PluginContext) -> None:
    global PEEK
    peek = PEEK = CodePeek(ctx)
    ctx.commands.register(f"{NAME}.toggle_pane", peek.cmd_toggle)
    ctx.commands.register(f"{NAME}.peek", peek.cmd_peek)
    # globs only: syntaxes and globs together must both hold, and Go / Rust have no syntax id
    ctx.hover_provider(peek.hover, globs=GLOBS, timeout=4.0)
    ctx.definition_provider(peek.definition, globs=GLOBS, timeout=8.0)
    ctx.events.on("caret_moved", peek.on_caret)
    ctx.events.on("text_changed", peek.on_text)
    ctx.events.on("view_activated", peek.on_activated)
