"""**C64: Show 6502 Code** — the 6502 assembly cc65 makes of a C file, next to it.

A preview provider (like Assembly View and the Markdown preview) for the C64 C files
(``CSupport.is_c64``): the buffer's text — unsaved edits too — is compiled by cc65 in a
worker thread a moment after typing pauses (``debounce_ms``), one compile per tab (a newer
one kills the older, a late answer is dropped), see :mod:`cgen`. Each row knows its C line:
the caret's line lights up its instructions, hovering a row lights up its line, a click
moves the caret there. Every instruction shows its cycles and bytes; each C line and C
function its sums. The pane's optimisation choice (none, -O, -Oi, -Or, -Os) is kept per
tab and overrides ``c64_asm.cc65_optimize`` for the pane only.

cc65 and its arguments come from the same user-layer settings as the C build
(``c64_asm.cl65``, ``c64_asm.cc65_args``); include folders: the file's own folder and cc65's
``include`` folder (no compile without cc65's library folder, as for a build). Nothing is
written outside a temporary folder.

The pane compiles as you type, without a command, like the check on save: on an editor
that knows trust (0.6.0, ``ctx.is_trusted``) only in a trusted folder — elsewhere the pane
says how to trust it and compiles once the folder is trusted (``trust_changed``). Older
editors have no trust, which counts as not trusted for anything that runs by itself (as for
the check on save): there the pane compiles only when asked — **C64: Show 6502 Code**, its
**Compile** button, or another optimisation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from untitled3000 import api

from . import cc65, cgen

if TYPE_CHECKING:
    from .main import C64

PROVIDER = "code"
# The C line of the row under the mouse: a bar in the plugin gutter column, not a highlight
# (highlight keys come from a pool of 8 shared by all plugins).
HIGHLIGHT = "c64_asm.code_line"
BAND_COLOR = "#3b82f6"
DEBOUNCE_MS = 600
TRUST_COMMAND = "Project: Trust This Folder"
MAX_SOURCE_TEXT = 160  # characters of a C line shown above its code
MANUAL_NOTICE = (
    "This editor has no trusted folders (Untitled 3000 before 0.6.0), so the pane does not "
    "run cc65 by itself: click Compile (or run C64: Show 6502 Code) to compile the file."
)


class CodeView:
    def __init__(self, c64: C64) -> None:
        self.c64 = c64
        self.ctx = c64.ctx
        self.sessions: dict[int, CodeSession] = {}
        self.provider: api.PreviewProvider | None = None

    def register(self) -> None:
        self.provider = self.ctx.preview_provider(
            PROVIDER, title="6502", entry="web/cview.html", globs=["*.c"], placement="side",
            mode="toggle", factory=self.factory, debounce_ms=DEBOUNCE_MS, applies=self.applies,
        )  # fmt: skip
        if getattr(self.ctx, "is_trusted", None) is not None:  # 0.6.0: compile once trusted
            self.ctx.events.on("trust_changed", self.on_trust_changed)

    def on_trust_changed(self, _e: Any = None) -> None:
        """Compile the panes on screen again; a hidden one compiles when it is shown."""
        for session in list(self.sessions.values()):
            if session.visible:
                session.compile()

    def applies(self, view: api.View) -> bool:
        return self.c64.c.is_c64(view)

    def factory(self, view: api.View, surface: api.WebSurface) -> CodeSession:
        old = self.sessions.pop(view.id, None)
        if old is not None:
            old.stop()
        session = CodeSession(self, view, surface)
        self.sessions[view.id] = session
        return session

    def cmd_show(self, c: api.CommandContext) -> None:
        """Show the 6502 code cc65 makes of the current C file next to it."""
        view = c.view
        window = c.window or self.ctx.window
        is_c_file = view is not None and view.path is not None and view.path.suffix.lower() == ".c"
        if view is None or not is_c_file or not self.c64.c.is_c64(view):
            if window is not None:
                window.status_message(
                    "C64: open a C64 C file (.c; see the c64_asm.c_files setting)", 6.0
                )
            return
        shown = self.provider is not None and self.provider.show(view, layout="split")
        if not shown:
            if window is not None:
                window.status_message("C64: the 6502 code cannot be shown in this tab", 6.0)
            return
        session = self.sessions.get(view.id)
        path = view.path
        if session is not None and path is not None and self.c64.trusted(path) is None:
            session.compile(manual=True)  # an editor without trust: the command is the ask

    def settings(self, opt: str | None) -> tuple[str, str, list[str]]:
        """cl65 (the suite), the optimisation (the pane's choice, else the setting) and
        cc65's extra arguments — programs and arguments from the user settings only."""
        cs = self.c64.c.settings()
        return cs.cl65, opt or cs.optimize, cs.cc65_args


class CodeSession(api.PreviewSession):
    def __init__(self, owner: CodeView, view: api.View, surface: api.WebSurface) -> None:
        self.owner = owner
        self.ctx = owner.ctx
        self.view = view
        self.surface = surface
        self.seq = 0
        state = surface.state
        self.state: dict[str, Any] = dict(state) if isinstance(state, dict) else {}
        if self.state.get("opt") is not None and cgen.optimize_args(str(self.state["opt"])) is None:
            self.state.pop("opt")
        self.job: cgen.Job | None = None
        self.visible = False  # shown() / hidden(); the editor calls shown() after the factory
        self.last: dict[str, Any] | None = None  # the last result posted (tests, diagnosis)
        surface.on_message(self.on_message)

    def stop(self) -> None:
        """Stop the running compile (its process is killed); its answer is dropped."""
        self.seq += 1
        if self.job is not None:
            self.job.cancel()
            self.job = None

    # -- compiling ----------------------------------------------------------------------------
    def compile(self, *, manual: bool = False) -> None:
        """Compile the buffer in a worker. ``manual``: the user asked (the command, the
        Compile button, another optimisation) — on an editor without trust only that
        compiles; typing, saving and showing the pane do not."""
        view = self.view
        if not view.is_alive or view.path is None:
            return
        path = view.path
        cl65, opt, extra = self.owner.settings(self.state.get("opt"))
        trusted = self.owner.c64.trusted(path)
        if trusted is False:
            self.stop()
            self.last = {
                "kind": "result", "label": f"cc65 · {path.name}", "rows": [], "opt": opt,
                "error": f"This folder is not trusted: the 6502 code pane runs cc65 on the file "
                         f"as you type. Run {TRUST_COMMAND} if you trust it.",
            }  # fmt: skip
            self.surface.post(self.last)
            return
        if trusted is None and not manual:
            # an editor before 0.6.0 has no trust: nothing says the folder is safe, so cc65
            # runs only when asked (as the check on save does not run there)
            if self.last is not None and self.last.get("rows"):
                self.surface.post({"kind": "stale", "notice": MANUAL_NOTICE})
                return
            self.stop()
            self.last = {
                "kind": "result", "label": f"cc65 · {path.name}", "rows": [], "opt": opt,
                "notice": MANUAL_NOTICE, "manual": True,
            }  # fmt: skip
            self.surface.post(self.last)
            return
        self.stop()
        seq = self.seq
        job = self.job = cgen.Job()
        text = view.text()
        manual_only = trusted is None

        def work() -> tuple[str, cgen.Result]:
            suite = cc65.find_suite(cl65)
            if isinstance(suite, str):
                return "", cgen.Result(error=suite)
            include = [path.parent, suite.home / "include"]
            result = cgen.compile_text(suite.cc65, text, path.name, opt=opt, include_dirs=include,
                                       extra=extra, cwd=path.parent, job=job)  # fmt: skip
            return f"cc65 {'' if opt.lower() == 'none' else opt} · {path.name}", result

        def done(answer: tuple[str, cgen.Result]) -> None:
            if seq != self.seq:
                return  # a newer compile started (or the pane closed): stale
            self.job = None
            if view.is_alive and not answer[1].cancelled:
                self.show(answer[0], opt, answer[1], manual=manual_only)

        def failed(exc: BaseException) -> None:
            if seq == self.seq:
                self.job = None
                self.last = {"kind": "result", "error": f"{exc}", "rows": [], "opt": opt,
                             "manual": manual_only}  # fmt: skip
                self.surface.post(self.last)

        self.surface.post({"kind": "busy"})
        self.ctx.run_async(work, on_done=done, on_error=failed)

    def show(self, label: str, opt: str, result: cgen.Result, *, manual: bool = False) -> None:
        listing = result.listing
        rows: list[list[Any]] = []
        lines: dict[str, str] = {}
        if listing is not None:
            line_count = self.view.line_count()
            for row in listing.rows:
                rows.append(self.encode(row, listing, line_count))
            lines = {str(n): s.text() for n, s in listing.lines.items()}
        choices: list[str] = list(cgen.OPT_CHOICES)
        if opt not in choices:
            choices.append(opt)
        self.last = {
            "kind": "result", "label": label.replace("  ", " "), "error": result.error,
            "warnings": result.messages, "seconds": round(result.seconds, 2), "rows": rows,
            "lines": lines, "opt": opt, "choices": choices, "cursor": self.caret_line(),
            "truncated": bool(listing and listing.truncated), "manual": manual,
        }  # fmt: skip
        self.surface.post(self.last)

    def encode(self, row: cgen.Row, listing: cgen.Listing, line_count: int) -> list[Any]:
        """``[kind, text, line, cycles, tooltip, runtime]`` for the page."""
        if row.kind == "func":
            func = next((f for f in listing.functions if f.name == row.text), None)
            total = func.total.text() if func is not None else ""
            return ["func", row.text, None, f"Σ {total}" if total else "", "", ""]
        if row.kind == "src":
            assert row.line is not None
            source = ""
            if 1 <= row.line <= line_count:
                source = self.view.substr(self.view.line_region(row.line - 1)).strip()
            if len(source) > MAX_SOURCE_TEXT:
                source = source[:MAX_SOURCE_TEXT] + "…"
            cost = listing.lines.get(row.line)
            return ["src", source, row.line, cost.text() if cost else "", "", ""]
        if row.kind == "ins":
            cost = cgen.cycles_text(row.cost) if row.cost is not None else ""
            return ["ins", row.text, row.line, cost, cgen.tooltip(row), row.runtime or ""]
        return [row.kind, row.text, row.line, "", "", ""]

    def caret_line(self) -> int | None:
        if not self.view.is_alive:
            return None
        sel = self.view.selections()
        return self.view.line_of(sel[0].b) + 1 if sel else None

    # -- PreviewSession -------------------------------------------------------------------------
    def text_changed(self, view: api.View) -> None:
        if self.visible:  # a hidden pane compiles when it is shown
            self.compile()

    def saved(self, view: api.View) -> None:
        if self.visible:
            self.compile()

    def caret_moved(self, view: api.View, pos: int) -> None:
        self.surface.post({"kind": "cursor", "line": view.line_of(pos) + 1})

    def shown(self) -> None:
        self.visible = True
        self.compile()

    def hidden(self) -> None:
        self.visible = False
        if self.view.is_alive:
            self.view.clear_region_markers(HIGHLIGHT)

    def dispose(self) -> None:
        self.stop()
        self.hidden()
        if self.owner.sessions.get(self.view.id) is self:
            del self.owner.sessions[self.view.id]

    # -- the page -------------------------------------------------------------------------------
    def on_message(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        view = self.view
        if kind == "ready":
            # the page (re)loaded: shown() has compiled already, so give it what is there
            # rather than start a second cc65 (which would kill the first)
            if self.last is not None:
                self.surface.post(self.last)
            elif self.job is not None:
                self.surface.post({"kind": "busy"})
            else:
                self.compile()
        elif kind == "compile":
            self.compile(manual=True)
        elif kind == "options":
            opt = msg.get("opt")
            if isinstance(opt, str) and cgen.optimize_args(opt) is not None:
                self.state["opt"] = opt
                self.surface.set_state(dict(self.state))
                self.compile(manual=True)
        elif kind == "hover" and view.is_alive:
            line = msg.get("line")
            if isinstance(line, int) and 1 <= line <= view.line_count():
                band = api.RegionMarker(line - 1, line - 1, style="band", color=BAND_COLOR)
                view.set_region_markers(HIGHLIGHT, [band])
            else:
                view.clear_region_markers(HIGHLIGHT)
        elif kind == "goto" and view.is_alive:
            line = msg.get("line")
            if isinstance(line, int) and 1 <= line <= view.line_count():
                region = view.line_region(line - 1)
                text = view.substr(region)
                at = region.a + len(text) - len(text.lstrip())
                view.activate()
                view.set_selections([api.Region(at, at)])
                view.scroll_to_line(line - 1, at="center")
