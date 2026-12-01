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

import contextlib
import re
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


def word_at(text: str, pos: int) -> str | None:
    """The identifier at (or just before) ``pos``."""
    start = max(0, pos - 200)
    for m in WORD.finditer(text, start, min(len(text), pos + 200)):
        if m.start() <= pos <= m.end():
            return m.group(0)
    return None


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

    def backend(self) -> api.Backend:
        if self._backend is None:
            self._backend = self.ctx.backend("index", module="peek_backend.server", env="plugin")
        return self._backend

    def params(self, view: api.View, **more: Any) -> dict[str, Any]:
        root = view.project_root or (view.path.parent if view.path is not None else None)
        return {
            "root": str(root) if root is not None else None,
            "path": str(view.path) if view.path is not None else None,
            "text": view.text(),
            "max_files": int(self.ctx.settings.get_own("max_files", 5000) or 5000),
            **more,
        }

    # -- the pane -----------------------------------------------------------------------------
    def refresh(self, view: api.View | None, *, force: bool = False) -> None:
        if view is None or not view.is_alive or not handled(view):
            return
        if not force and (
            not self.pane.visible or not self.ctx.settings.get_own("follow_caret", True)
        ):
            return
        sel = view.selections()
        pos = sel[0].b if sel else 0
        text = view.text()
        name = word_at(text, pos)
        line = view.line_of(pos)
        key = (view.id, name, line if name is None else None, len(text), hash(text))
        if key == self.last_key and not force:
            return
        self.last_key = key
        self.seq += 1
        seq = self.seq

        async def ask() -> Any:
            return await self.backend().request(
                "peek", self.params(view, name=name, line=line), timeout=20.0
            )

        def done(result: Any) -> None:
            if seq == self.seq:
                self.pane.post({"kind": "peek", **(result or {"type": None, "others": []})})

        def failed(exc: BaseException) -> None:
            if seq == self.seq:
                self.pane.post({"kind": "error", "message": str(exc)})

        self.ctx.run_async(ask(), on_done=done, on_error=failed)

    def on_caret(self, e: api.Event) -> None:
        self.refresh(e.view)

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
    async def find(self, view: api.View, pos: int) -> list[dict[str, Any]]:
        name = word_at(view.text(), pos)
        if name is None or not handled(view):
            return []
        result = await self.backend().request("find", self.params(view, name=name), timeout=10.0)
        return list(result or [])

    async def hover(self, view: api.View, pos: int) -> api.Hover | None:
        if not self.ctx.settings.get_own("hover", True):
            return None
        found = await self.find(view, pos)
        if not found:
            return None
        return api.Hover(hover_markdown(found[0], len(found) - 1, view))

    async def definition(self, view: api.View, pos: int) -> list[api.Location] | None:
        if not self.ctx.settings.get_own("definitions", True):
            return None
        found = await self.find(view, pos)
        return [
            api.Location(Path(t["path"]), t["line"], 0, title=f"{t['kind']} {t['name']}")
            for t in found
        ] or None

    # -- commands -----------------------------------------------------------------------------
    def cmd_toggle(self, c: api.CommandContext) -> None:
        """Show or hide the Peek pane."""
        self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.{PANE}"})

    def cmd_peek(self, c: api.CommandContext) -> None:
        """Show the type at the caret in the Peek pane."""
        self.pane.focus()
        self.last_key = None
        self.refresh(c.view, force=True)


def hover_markdown(t: dict[str, Any], more: int, view: api.View) -> str:
    where = Path(t["path"])
    if view.project_root is not None:
        with contextlib.suppress(ValueError):
            where = where.relative_to(view.project_root)
    head = f"**{t['kind']} {t['name']}**"
    if t.get("bases"):
        head += " : " + ", ".join(f"`{b}`" for b in t["bases"][:6])
    head += f" · `{where}:{t['line'] + 1}`"
    lines = t["skeleton"].splitlines()
    if len(lines) > HOVER_LINES:
        lines = [*lines[:HOVER_LINES], "…"]
    parts = [head, "", f"```{FENCE.get(t['lang'], '')}", *lines, "```"]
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
    ctx.events.on("view_activated", peek.on_activated)
