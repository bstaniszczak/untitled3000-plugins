"""Assembly View — the assembly a C, C++, Rust or Go file compiles to, next to the source.

A preview provider (like the Markdown preview): *View: Toggle Side-by-Side Preview* (or
**Assembly: Show Side by Side**) on a ``.c`` / ``.cpp`` / ``.rs`` / ``.go`` tab shows the
assembly of the buffer — unsaved text too — compiled in a worker thread after each pause
in typing. Each instruction knows its source line: the caret's line lights up its
instructions, hovering an instruction lights up its line, a click jumps there. The pane
picks the optimisation level and Intel / AT&T syntax per tab.

Only ``untitled3000.api`` and the standard library are imported here.
"""

from __future__ import annotations

import asyncio
from typing import Any

from untitled3000 import api

from . import runner
from . import toolchains as tc

NAME = "asm_view"
PROVIDER = "asm"
GLOBS = ["*.c", "*.cc", "*.cpp", "*.cxx", "*.c++", "*.rs", "*.go"]
HIGHLIGHT = "asm_view.line"
PROGRAMS = ("clang", "gcc", "cc", "clang++", "g++", "c++", "c++filt", "rustfilt")
# Settings that name a program to run (or its flags): read from the defaults and the user
# settings only — a project's .untitled/project.json comes with the folder (a cloned repo)
# and must not choose what runs when a file is shown.
USER_ONLY = ("cc", "cxx", "rustc", "go", "cflags")
GO_DELAY = 1.5  # seconds: Go compiles this much later after typing (go build is heavy)


class AsmView:
    def __init__(self, ctx: api.PluginContext) -> None:
        self.ctx = ctx
        self.diagnostics = ctx.diagnostics("asm")
        self.sessions: dict[int, AsmSession] = {}
        self.ignored: set[str] = set()  # project settings the user was told are ignored

    def user_setting(self, key: str, fallback: Any) -> Any:
        """``key`` from the user settings, else its default — never the project's value
        (the user hears once per key when a project sets one)."""
        lay = self.ctx.settings.inspect(key)
        if lay.has_user and lay.user is not None:
            value = lay.user
        else:
            value = lay.default if lay.has_default and lay.default is not None else fallback
        if lay.has_project and lay.project != value and key not in self.ignored:
            self.ignored.add(key)
            window = self.ctx.window
            if window is not None:
                window.status_message(
                    f"Assembly View: asm_view.{key} from the project settings is ignored "
                    "(programs and flags come from your user settings only)",
                    timeout=10.0,
                )
        return value

    def options(self, state: dict[str, Any]) -> tc.Options:
        get = self.ctx.settings.get_own
        user = self.user_setting
        extra = user("cflags", []) or []
        return tc.Options(
            opt=str(state.get("opt") or get("default_opt", "-O2") or "-O2"),
            intel=bool(state.get("intel", get("intel_syntax", True))),
            cc=str(user("cc", "") or ""),
            cxx=str(user("cxx", "") or ""),
            rustc=str(user("rustc", "rustc") or "rustc"),
            go=str(user("go", "go") or "go"),
            extra=[str(x) for x in extra] if isinstance(extra, list) else [],
            edition=str(get("rust_edition", "2021") or "2021"),
        )

    def trusted(self, path: Any) -> bool | None:
        """Whether the editor trusts the folder of ``path`` (0.6.0, ``ctx.is_trusted``): the
        compilation database next to it is used only then. None: an older editor, which has
        no trust (no database either)."""
        is_trusted = getattr(self.ctx, "is_trusted", None)
        if is_trusted is None:
            return None
        if path is None:
            return False
        try:
            return bool(is_trusted(path))
        except Exception:
            return False

    def stop_all(self) -> None:
        """The plugin stops: kill every running compile."""
        for session in list(self.sessions.values()):
            session.stop()

    def factory(self, view: api.View, surface: api.WebSurface) -> AsmSession | None:
        session = AsmSession(self, view, surface)
        self.sessions[view.id] = session
        return session

    def cmd_show(self, c: api.CommandContext) -> None:
        """Show the assembly of the current C / C++ / Rust / Go tab next to it."""
        view = c.view
        if view is None or tc.lang_of(view.path, view.syntax) is None:
            if c.window is not None:
                c.window.status_message("Assembly View: open a .c, .cpp, .rs or .go file")
            return
        if self.provider is not None:
            self.provider.show(view, layout="split")

    provider: api.PreviewProvider | None = None


class AsmSession(api.PreviewSession):
    def __init__(self, plugin: AsmView, view: api.View, surface: api.WebSurface) -> None:
        self.plugin = plugin
        self.ctx = plugin.ctx
        self.view = view
        self.surface = surface
        self.seq = 0
        self.state: dict[str, Any] = (
            dict(surface.state or {}) if isinstance(surface.state, dict) else {}
        )
        self.lines: set[int] = set()  # source lines that have instructions
        self.job: runner.Job | None = None  # the running compile (one per tab)
        self.delay: api.Task | None = None  # Go: the wait before compiling after typing
        surface.on_message(self.on_message)

    def stop(self) -> None:
        """Stop the running compile (its processes are killed) and a pending one."""
        if self.job is not None:
            self.job.cancel()
            self.job = None
        if self.delay is not None:
            self.delay.cancel()
            self.delay = None

    def compile_later(self) -> None:
        """Compile after :data:`GO_DELAY` (Go after typing); a save or a change of options
        compiles at once."""
        self.stop()
        self.seq += 1  # the result of a compile still on its way is stale
        seq = self.seq

        def done(_: Any) -> None:
            if seq == self.seq:
                self.delay = None
                self.compile()

        self.delay = self.ctx.run_async(asyncio.sleep(GO_DELAY), on_done=done)

    # -- compiling ----------------------------------------------------------------------------
    def compile(self) -> None:
        view = self.view
        if not view.is_alive:
            return
        lang = tc.lang_of(view.path, view.syntax)
        if lang is None:
            self.surface.post(
                {"kind": "result", "error": "Not a C, C++, Rust or Go file.", "rows": []}
            )
            return
        self.stop()
        self.seq += 1
        seq = self.seq
        job = self.job = runner.Job()
        text = view.text()
        path = view.path
        root = view.project_root
        opts = self.plugin.options(self.state)
        use_db = bool(self.ctx.settings.get_own("use_compile_commands", True))
        trusted = self.plugin.trusted(path)  # None: the editor has no trust
        no_db_note = ""
        no_db = [""]  # set by the worker when the database's folder is untrusted
        if use_db and lang in ("c", "cpp") and path is not None and trusted is not True:
            no_db_note = (
                "compile_commands.json not used: the folder is not trusted"
                if trusted is False
                else "compile_commands.json not used: this editor has no folder trust (0.6.0)"
            )
            use_db = False
        demangle_on = bool(self.ctx.settings.get_own("demangle", True))

        def work() -> tuple[str, bool, runner.Result]:
            entry = None
            if use_db and lang in ("c", "cpp") and path is not None:
                db = tc.find_compile_commands(path, root)
                # the database's own folder must be trusted too (it may differ from the source's)
                if db is not None and self.plugin.trusted(db.parent) is not True:
                    db = None
                    no_db[0] = "compile_commands.json not used: its folder is not trusted"
                entry = tc.entry_for(db, path) if db is not None else None
            names = {
                *PROGRAMS,
                opts.cc,
                opts.cxx,
                opts.rustc,
                opts.go,
                tc.db_compiler_lookup(entry),
            }
            # absolute paths from PATH's absolute folders only (never the current folder)
            which = {n: tc.find_program(n) for n in names if n}
            plan = tc.plan(lang, path, opts, which=which, db_entry=entry)
            if isinstance(plan, str):
                return "", False, runner.Result(error=plan)
            demangle = None
            if demangle_on:
                demangle = which.get("rustfilt") if lang == "rust" else None
                demangle = demangle or which.get("c++filt")
            label = plan.label + (" · compile_commands.json flags" if entry else "")
            if no_db_note or no_db[0]:
                label += " · " + (no_db_note or no_db[0])
            result = runner.compile_text(plan, text, demangle=demangle, job=job)
            if result.truncated:
                label += f" · first {runner.MAX_OUTPUT // (1024 * 1024)} MB of the output"
            return label, plan.intel, result

        def done(answer: tuple[str, bool, runner.Result]) -> None:
            if seq == self.seq:
                self.job = None
                if view.is_alive:
                    self.show(lang, *answer)

        def failed(exc: BaseException) -> None:
            if seq == self.seq:
                self.job = None
                self.surface.post({"kind": "result", "error": f"{exc}", "rows": []})

        self.surface.post({"kind": "busy"})
        self.ctx.run_async(work, on_done=done, on_error=failed)

    def show(self, lang: tc.Lang, label: str, intel: bool, result: runner.Result) -> None:
        self.lines = {r.line for r in result.rows if r.line is not None}
        self.surface.post(
            {
                "kind": "result",
                "lang": lang,
                "label": label,
                "error": result.error,
                "seconds": round(result.seconds, 2),
                "rows": [[r.text, r.line, r.kind] for r in result.rows],
                "opt": self.plugin.options(self.state).opt,
                "intel": self.plugin.options(self.state).intel,
                "intel_applies": intel,
                "cursor": self.caret_line(),
            }
        )
        # C / C++ have clangd for their errors; Rust and Go files have no language server
        if lang in ("rust", "go"):
            items = [
                api.Diagnostic(m.text, m.severity, line=max(m.line - 1, 0), source="asm_view")
                for m in result.messages
            ]
            self.plugin.diagnostics.set(self.view, items)

    def caret_line(self) -> int | None:
        if not self.view.is_alive:
            return None
        sel = self.view.selections()
        return self.view.line_of(sel[0].b) + 1 if sel else None

    # -- PreviewSession -------------------------------------------------------------------------
    def text_changed(self, view: api.View) -> None:
        if tc.lang_of(view.path, view.syntax) == "go":
            self.compile_later()
        else:
            self.compile()

    def saved(self, view: api.View) -> None:
        self.compile()

    def caret_moved(self, view: api.View, pos: int) -> None:
        self.surface.post({"kind": "cursor", "line": view.line_of(pos) + 1})

    def shown(self) -> None:
        self.compile()

    def hidden(self) -> None:
        if self.view.is_alive:
            self.view.clear_decorations(HIGHLIGHT)

    def dispose(self) -> None:
        self.stop()
        self.hidden()
        self.plugin.sessions.pop(self.view.id, None)
        if self.view.is_alive:
            self.plugin.diagnostics.set(self.view, [])

    # -- the page -----------------------------------------------------------------------------
    def on_message(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        view = self.view
        if kind == "ready":
            self.compile()
        elif kind == "options":
            if msg.get("opt") in tc.OPT_LEVELS:
                self.state["opt"] = msg["opt"]
            if isinstance(msg.get("intel"), bool):
                self.state["intel"] = msg["intel"]
            self.surface.set_state(dict(self.state))
            self.compile()
        elif kind == "hover" and view.is_alive:
            line = msg.get("line")
            if isinstance(line, int) and 1 <= line <= view.line_count():
                view.highlight(HIGHLIGHT, [view.line_region(line - 1)], style="fill")
            else:
                view.clear_decorations(HIGHLIGHT)
        elif kind == "goto" and view.is_alive:
            line = msg.get("line")
            if isinstance(line, int) and 1 <= line <= view.line_count():
                region = view.line_region(line - 1)
                text = view.substr(region)
                at = region.a + len(text) - len(text.lstrip())
                view.activate()
                view.set_selections([api.Region(at, at)])
                view.scroll_to_line(line - 1, at="center")


PLUGIN: AsmView | None = None  # the running instance (tests, diagnosis)


def activate(ctx: api.PluginContext) -> None:
    global PLUGIN
    plugin = PLUGIN = AsmView(ctx)
    plugin.provider = ctx.preview_provider(
        PROVIDER, title="Assembly", entry="web/asm.html", globs=GLOBS, placement="side",
        mode="toggle", factory=plugin.factory, debounce_ms=600,
    )  # fmt: skip
    ctx.commands.register(f"{NAME}.show", plugin.cmd_show)
    ctx.on_dispose(plugin.stop_all)
