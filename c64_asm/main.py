"""C64 Studio — 6502 assembly for the Commodore 64 in Untitled 3000.

* Colours for instructions, labels, numbers, directives, strings and comments (the editor
  has no 6502 syntax, so they are highlights).
* The cycles of every instruction in the gutter (``4``, ``4+`` with a page crossing,
  ``2+`` for branches) and the sum for the selection in the status bar.
* Hover: an instruction's modes, opcodes, sizes, cycles and flags; a number's value in
  hex / decimal / binary and what lives there on a C64 (``$D020``: the border colour); a
  label or constant's definition.
* Completion: instructions, the assembler's directives, the file's labels and constants.
* Build (ACME, 64tass, KickAssembler or ca65) with the errors as diagnostics, and run in
  VICE with the labels in its monitor. Go to label (F12) in assembly.
* C with cc65 (``csupport.py``): the same build / run / debug / .d64 commands for C files,
  stepping by C lines, hovers and completion from the cc65 headers, and the 6502 code cc65
  makes of a C file next to it with cycles per C line (``cview.py``).

Only ``untitled3000.api`` and the standard library are imported here.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from untitled3000 import api

from . import assemblers as asm
from . import c64map, cc65, parse, sprite
from . import opcodes as op
from .basicsupport import BASIC_GLOBS, BasicSupport, is_bas, is_sbas
from .csupport import C_GLOBS, CSupport, is_c, run_asm_build
from .cview import CodeView
from .debugger import PANE as DEBUG_PANE
from .debugger import Debugger
from .gfxpanes import Graphics

NAME = "c64_asm"
# *.s: ca65's (cc65 projects), also the GNU assembler's: a .s file must look like 6502 code
GLOBS = ["*.asm", "*.a", "*.a65", "*.s65", "*.tas", "*.inc", "*.6502", "*.65s", "*.s"]
SUFFIXES = {g[1:] for g in GLOBS}
COLORS = {
    "mnemonic": "#3b82f6",
    "label": "#c026d3",
    "number": "#d97706",
    "directive": "#0d9488",
    "string": "#dc2626",
    "comment": "#6b8e23",
}
SPRITE_PANE = "sprite"
TOKEN_AT = re.compile(r"[$%]?[\w.@!]+|:[+-]+")
DEF_AT = re.compile(r"[A-Za-z_.@!][\w.@]*|:[+-]+")
BUILD_TIMEOUT = 120.0
# The assembler's messages are parsed on the GUI thread: at most this much of them.
MAX_OUTPUT = 1_000_000
# Colours and cycle markers follow typing: the file is parsed again a moment after the last
# change, and not at all above this size (multi-MB generated data files are common).
DECORATE_DELAY = 0.25
MAX_LIVE_CHARS = 400_000
C_FOLDER_TTL = 5.0  # seconds before a folder is looked at again for C files (in a worker)
# Settings that name a program to run or its arguments, or turn on running one by itself
# (the cc65 check on save): read from the defaults and the user settings only. A project's
# .untitled/project.json comes with a cloned repository, so it must not choose what runs on
# the next save / build / run / debug.
PROGRAM_KEYS = frozenset(
    {
        "acme",
        "tass",
        "java",
        "kickass_jar",
        "vice",
        "c1541",
        "extra_args",
        "vice_args",
        "cl65",
        "cc65_args",
        "ld65_args",
        "c_check_on_save",
        "petcat",
        "basic_tokenizer",
        "monitor_port",
        "cycle_counter",
    }
)
DEFAULT_OUTPUT_DIR = "build"
TRUST_COMMAND = "Project: Trust This Folder"


def wait_for_save(path: Path, text: str, timeout: float = 3.0) -> None:
    """Wait (in a worker thread) until the saved file has the buffer's text: a save can run
    the editor's save participants first."""
    deadline = time.monotonic() + timeout
    want = text.replace("\r\n", "\n")
    while time.monotonic() < deadline:
        try:
            if path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") == want:
                return
        except OSError:
            pass
        time.sleep(0.05)


def resolve_output_folder(
    source: Path, out_dirs: tuple[str | None, str, bool], rejected: list[tuple[str, Path]]
) -> Path | str:
    """The build folder for ``source`` (in a worker: it resolves symbolic links) from
    :meth:`C64.output_dirs`, or why there is none. A project value leading out of the
    source's folder is noted in ``rejected`` (reported on the GUI thread)."""
    project_dir, fallback_dir, any_folder = out_dirs
    folder = None
    if project_dir is not None:
        folder = asm.output_folder(source, project_dir, any_folder=False)
    if folder is None:
        folder = asm.output_folder(source, fallback_dir, any_folder=any_folder)
        if folder is None:
            return (
                f"the build folder {fallback_dir!r} (setting c64_asm.output_dir) leads "
                "out of the source's folder (a symbolic link?); not built"
            )
        if project_dir is not None:
            rejected.append((project_dir, folder))
    return folder


def has_asm_suffix(view: api.View | None) -> bool:
    """An assembly file's name (a ``.s`` file is one when it looks like 6502 code, see
    :meth:`C64.is_asm`)."""
    return view is not None and view.path is not None and view.path.suffix.lower() in SUFFIXES


class C64:
    def __init__(self, ctx: api.PluginContext) -> None:
        self.ctx = ctx
        self.diagnostics = ctx.diagnostics("c64_asm")
        self.status = ctx.status_field("cycles", width=170, order=40, collapse_when_empty=True)
        self.parsed: dict[int, tuple[int, list[parse.Line], dict[str, int], dict[str, int]]] = {}
        self.vice: subprocess.Popen[bytes] | None = None
        self.last_asm_view: int | None = None  # the sprite pane writes into this tab
        self.debugger = Debugger(self)
        self.sprite_pane = ctx.web_pane(SPRITE_PANE)
        self.sprite_pane.on_message(self.from_sprite_pane)
        self.decorate_tokens: dict[int, int] = {}  # view id -> the latest scheduled update
        self.too_big: set[int] = set()  # views told they are over MAX_LIVE_CHARS
        self.ignored: set[tuple[str, str]] = set()  # (key, project value) reported once
        self.c_folders: dict[str, bool] = {}  # folder -> it has .c files (its .s are ca65's)
        self.c_folders_asked: set[str] = set()
        # folder -> (its modification time when listed, time.monotonic() of the check)
        self.c_folders_checked: dict[str, tuple[int | None, float]] = {}
        self.edits: dict[int, int] = {}  # view id -> text_changed events seen (a change count)
        # view id -> ((edits, length), assembler, c_folder, s_file_is_6502)
        self.s_files: dict[int, tuple[tuple[int, int], str, bool, bool]] = {}
        self.c = CSupport(self)
        self.code_view = CodeView(self)
        self.graphics = Graphics(self)
        self.basic = BasicSupport(self)  # BASIC V2 (.bas) and structured BASIC (.sbas)

    def get(self, key: str, default: Any) -> Any:
        if key in PROGRAM_KEYS:
            return self.user_setting(key, default)
        value = self.ctx.settings.get_own(key, default)
        return default if value is None else value

    def user_setting(self, key: str, default: Any) -> Any:
        """A program- or argument-valued setting from the defaults and the user settings; a
        project's value is ignored (and reported once)."""
        lay = self.ctx.settings.inspect(key)
        if lay.has_user and lay.user is not None:
            value = lay.user
        elif lay.has_default and lay.default is not None:
            value = lay.default
        else:
            value = default
        if lay.has_project and lay.project != value:
            seen = (key, repr(lay.project))
            if seen not in self.ignored:
                self.ignored.add(seen)
                window = self.ctx.window
                if window is not None:
                    window.status_message(
                        f"C64: c64_asm.{key} from the project settings ignored; the programs "
                        "that run and their arguments come from your user settings only",
                        8.0,
                    )
        return value

    def output_dirs(self) -> tuple[str | None, str, bool]:
        """``c64_asm.output_dir``: the project's value (None without one), then the value to
        fall back on and whether it may name any folder. The user's own value may; a
        project's value and the default must stay in the source's folder (checked in the
        worker, :func:`assemblers.output_folder`)."""
        lay = self.ctx.settings.inspect("output_dir")
        default = lay.default if lay.has_default and isinstance(lay.default, str) else None
        user = lay.user if lay.has_user and isinstance(lay.user, str) else None
        project = None
        if lay.has_project and lay.project != user:
            project = lay.project if isinstance(lay.project, str) else ""
        if user is not None:
            return project, user, True
        return project, default or DEFAULT_OUTPUT_DIR, False

    def report_output_dir(self, rejected: str, used: Path) -> None:
        """Once per value: a project's c64_asm.output_dir leading out of the source's folder."""
        seen = ("output_dir", rejected)
        window = self.ctx.window
        if seen in self.ignored or window is None:
            return
        self.ignored.add(seen)
        window.status_message(
            f"C64: c64_asm.output_dir {rejected!r} from the project settings ignored: it must be "
            f"a folder inside the source's folder; building into {used}",
            8.0,
        )

    def trusted(self, path: Path) -> bool | None:
        """Whether the editor trusts the folder of ``path`` (0.6.0, ``ctx.is_trusted``); None
        on an older editor, which has no trust (an error asking counts as not trusted)."""
        is_trusted = getattr(self.ctx, "is_trusted", None)
        if is_trusted is None:
            return None
        try:
            return bool(is_trusted(path))
        except Exception:
            return False

    def kickass_allowed(self, source: Path) -> bool:
        """KickAssembler runs Java plugins a source names (``.plugin``): only for a trusted
        folder. An editor before 0.6.0 has no ``ctx.is_trusted``: nothing says the folder is
        safe, so there it counts as not trusted."""
        return self.trusted(source) is True

    def settings(self) -> asm.Settings:
        extra = self.get("extra_args", [])
        return asm.Settings(
            assembler=str(self.get("assembler", "auto")),
            acme=str(self.get("acme", "acme")),
            tass=str(self.get("tass", "64tass")),
            kickass_jar=str(self.get("kickass_jar", "")),
            java=str(self.get("java", "java")),
            output_dir=str(self.get("output_dir", "build")),
            extra=[str(x) for x in extra] if isinstance(extra, list) else [],
        )

    # -- reading a tab -------------------------------------------------------------------------
    def lines_of(self, view: api.View) -> tuple[list[parse.Line], dict[str, int], dict[str, int]]:
        text = view.text()
        key = hash(text)
        cached = self.parsed.get(view.id)
        if cached is None or cached[0] != key:
            cached = (key, *parse.parse(text))
            self.parsed[view.id] = cached
        return cached[1], cached[2], cached[3]

    def is_asm(self, view: api.View | None) -> bool:
        """An assembly file: one of the assembly suffixes, or a ``.s`` file that looks like
        6502 code (ca65's syntax, or 6502 instructions in a folder with C files; the GNU
        assembler's ``.s`` files of other CPUs stay out)."""
        if not has_asm_suffix(view) or view is None or view.path is None:
            return False
        if view.path.suffix.lower() != ".s":
            return True
        c_folder = self.c_folder(view.path.parent)
        assembler = str(self.get("assembler", "auto")).lower()
        # the tab's change count (text_changed) and length, not a hash of its text: this
        # runs on every caret move, hover and completion
        key = (self.edits.get(view.id, 0), view.length())
        cached = self.s_files.get(view.id)
        if cached is not None and cached[:3] == (key, assembler, c_folder):
            return cached[3]
        head = view.substr(api.Region(0, min(view.length(), asm.HEAD)))
        found = asm.s_file_is_6502(head, assembler, c_folder)
        self.s_files[view.id] = (key, assembler, c_folder, found)
        return found

    def c_folder(self, folder: Path) -> bool:
        """Whether ``folder`` has C files, as last found out; looked at again in a worker
        when not known yet or older than :data:`C_FOLDER_TTL` (a ``.c`` file created or
        deleted outside the editor changes the folder's modification time)."""
        key = str(folder)
        checked = self.c_folders_checked.get(key)
        stale = checked is None or time.monotonic() - checked[1] > C_FOLDER_TTL
        if (key not in self.c_folders or stale) and key not in self.c_folders_asked:
            self.check_c_folder(folder)
        return self.c_folders.get(key, False)

    def check_c_folder(self, folder: Path) -> None:
        """Find out in a worker whether ``folder`` has C files (the folder is listed again
        only when its modification time changed); its ``.s`` files are decorated again
        when the answer changed."""
        key = str(folder)
        self.c_folders_asked.add(key)
        known = self.c_folders.get(key)
        listed_at = self.c_folders_checked.get(key, (None, 0.0))[0]

        def work() -> tuple[bool, int | None]:
            try:
                mtime = os.stat(folder).st_mtime_ns
            except OSError:
                return False, None
            # a time this recent may not show a change made in the same tick (coarse clocks)
            settled = time.time_ns() - mtime > 2_000_000_000
            if known is not None and mtime == listed_at and settled:
                return known, mtime
            return cc65.has_c_files(folder), mtime

        def done(answer: tuple[bool, int | None]) -> None:
            found, mtime = answer
            self.c_folders_asked.discard(key)
            changed = self.c_folders.get(key) != found
            self.c_folders[key] = found
            self.c_folders_checked[key] = (mtime, time.monotonic())
            window = self.ctx.window
            for v in window.views() if window is not None and changed else []:
                if v.path is not None and v.path.parent == folder and has_asm_suffix(v):
                    self.decorate(v)

        self.ctx.run_async(
            work, on_done=done, on_error=lambda _e: self.c_folders_asked.discard(key)
        )

    def is_source(self, view: api.View | None) -> bool:
        """An assembly file, or a C file (the commands build any C file they are run in;
        the keys work in the C64 ones, :meth:`CSupport.is_c64`)."""
        return self.is_asm(view) or is_c(view) or self.basic.is_basic(view)

    def decorate(self, view: api.View) -> None:
        if is_bas(view) or is_sbas(view):
            self.basic.decorate(view)
            return
        if is_c(view):
            self.c.decorate(view)
            return
        if not view.is_alive:
            return
        if not self.is_asm(view):
            if has_asm_suffix(view):  # a .s file that is not (or no longer) 6502 code
                self.ctx.set_context(f"{NAME}.file", False, view=view)
                self.clear_decorations(view)
            return
        self.ctx.set_context(f"{NAME}.file", True, view=view)
        self.last_asm_view = view.id
        self.debugger.show_breakpoints(view)
        if view.length() > MAX_LIVE_CHARS:
            self.clear_decorations(view)
            if view.id not in self.too_big and self.ctx.window is not None:
                self.too_big.add(view.id)
                self.ctx.window.status_message(
                    f"C64: {view.path.name if view.path else 'the file'} is over "
                    f"{MAX_LIVE_CHARS // 1000} K characters: no colours or cycle counts",
                    6.0,
                )
            return
        self.too_big.discard(view.id)
        lines, symbols, _ = self.lines_of(view)
        if self.get("colors", True):
            by_class: dict[str, list[api.Region]] = {c: [] for c in COLORS}
            for ln in lines:
                start = view.line_region(ln.number).a
                for a, b, cls in ln.tokens:
                    by_class[cls].append(api.Region(start + a, start + b))
            for cls, regions in by_class.items():
                view.highlight(f"{NAME}.{cls}", regions, style="text", color=COLORS[cls])
        if self.get("show_cycles", True):
            markers: dict[int, api.MarginMarker] = {}
            for ln in lines:
                c = parse.cycles(ln, symbols)
                if c is None:
                    continue
                text = str(c.low) + ("+" if c.high > c.low else "")
                name = ln.mnemonic[2] if ln.mnemonic else ""
                syntax = op.MODE_SYNTAX.get(ln.mode or "", "")
                span = f"{c.low}-{c.high}" if c.high > c.low else f"{c.low}"
                tip = f"{name} {syntax}: {span} cycles, {c.size} bytes"
                if c.note:
                    tip += f" ({c.note})"
                markers[ln.number] = api.MarginMarker(
                    text=text, tooltip=tip.strip(), color="#d97706" if c.high > c.low else None
                )
            view.set_margin_markers(f"{NAME}.cycles", markers)
        else:
            view.clear_margin_markers(f"{NAME}.cycles")

    def clear_decorations(self, view: api.View) -> None:
        for cls in COLORS:
            view.clear_decorations(f"{NAME}.{cls}")
        view.clear_margin_markers(f"{NAME}.cycles")

    def schedule_decorate(self, view: api.View) -> None:
        """Decorate ``view`` once typing pauses (DECORATE_DELAY after the last change)."""
        token = self.decorate_tokens.get(view.id, 0) + 1
        self.decorate_tokens[view.id] = token

        def due(_r: Any) -> None:
            if self.decorate_tokens.get(view.id) != token:
                return
            del self.decorate_tokens[view.id]
            if not view.is_alive:
                return
            self.decorate(view)
            window = self.ctx.window
            active = window.active_view() if window is not None else None
            if active is not None and active.id == view.id:
                self.status.set(self.selection_cycles(view))

        self.ctx.run_async(asyncio.sleep(DECORATE_DELAY), on_done=due)

    def selection_cycles(self, view: api.View) -> str:
        sel = view.selections()
        if not sel or view.length() > MAX_LIVE_CHARS:
            return ""
        a, b = sorted((sel[0].a, sel[0].b))
        first, last = view.line_of(a), view.line_of(max(a, b - 1) if b > a else b)
        lines, symbols, _ = self.lines_of(view)
        low = high = size = 0
        count = 0
        for ln in lines[first : last + 1]:
            c = parse.cycles(ln, symbols)
            if c is not None:
                low, high, size, count = low + c.low, high + c.high, size + c.size, count + 1
        if count == 0:
            return ""
        cyc = f"{low}" if low == high else f"{low}-{high}"
        return f"Σ {cyc} cycles · {size} bytes" if count > 1 else f"{cyc} cycles · {size} bytes"

    # -- events -------------------------------------------------------------------------------
    def on_opened(self, e: api.Event) -> None:
        if self.is_source(e.view):
            self.decorate(e.view)  # type: ignore[arg-type]

    def on_saved(self, e: api.Event) -> None:
        if is_c(e.view):
            view: api.View = e.view  # type: ignore[assignment]
            folder = view.path.parent if view.path is not None else None
            is_new = folder is not None and not self.c_folders.get(str(folder), False)
            if is_new and view.path is not None and view.path.suffix.lower() == ".c":
                self.c_folders[str(folder)] = True  # a new .c file: the folder's .s are ca65's
                for v in self.ctx.window.views() if self.ctx.window is not None else []:
                    if v.path is not None and v.path.parent == folder and has_asm_suffix(v):
                        self.decorate(v)
            self.c.on_saved(view)

    def on_text(self, e: api.Event) -> None:
        if e.view is not None:
            self.edits[e.view.id] = self.edits.get(e.view.id, 0) + 1
        if is_bas(e.view) or is_sbas(e.view):
            self.basic.on_text(e.view)  # type: ignore[arg-type]
        elif has_asm_suffix(e.view):
            self.schedule_decorate(e.view)  # type: ignore[arg-type]

    def on_activated(self, e: api.Event) -> None:
        if self.is_asm(e.view):
            self.decorate(e.view)  # type: ignore[arg-type]
            self.status.set(self.selection_cycles(e.view))  # type: ignore[arg-type]
        else:
            if is_c(e.view) or is_bas(e.view) or is_sbas(e.view):
                self.decorate(e.view)  # type: ignore[arg-type]
            self.status.set("")

    def on_caret(self, e: api.Event) -> None:
        # while an update is pending the text changed: that update sets the sum
        if self.is_asm(e.view) and e.view.id not in self.decorate_tokens:  # type: ignore[union-attr]
            self.status.set(self.selection_cycles(e.view))  # type: ignore[arg-type]

    def on_closed(self, e: api.Event) -> None:
        window = self.ctx.window
        alive = {v.id for v in window.views()} if window is not None else set()
        for vid in [v for v in self.parsed if v not in alive]:
            del self.parsed[vid]
        for vid in [v for v in self.s_files if v not in alive]:
            del self.s_files[vid]
        for vid in [v for v in self.edits if v not in alive]:
            del self.edits[vid]
        self.too_big &= alive
        self.basic.forget(alive)

    def on_settings(self, e: api.Event) -> None:
        if any(k in (f"{NAME}.cl65", f"{NAME}.c_files") for k in e.keys):
            self.c.reset()
        if any(k.startswith(f"{NAME}.") for k in e.keys):
            window = self.ctx.window
            for v in window.views() if window is not None else []:
                if is_bas(v) or is_sbas(v):
                    self.basic.decorate(v)
                elif has_asm_suffix(v):
                    if not self.get("colors", True):
                        for cls in COLORS:
                            v.clear_decorations(f"{NAME}.{cls}")
                    self.decorate(v)

    # -- hover ----------------------------------------------------------------------------------
    def hover(self, view: api.View, pos: int) -> api.Hover | None:
        if not self.is_asm(view):
            return None
        line_no = view.line_of(pos)
        region = view.line_region(line_no)
        text = view.substr(region)
        col = pos - region.a
        word = None
        for m in TOKEN_AT.finditer(text):
            if m.start() <= col <= m.end():
                word = m
                break
        if word is None:
            return None
        lines, symbols, defined = self.lines_of(view)
        ln = lines[line_no] if line_no < len(lines) else None
        token = word.group(0)
        if ln is not None and ln.comment is not None and word.start() >= ln.comment:
            return None
        reg = api.Region(region.a + word.start(), region.a + word.end())
        if (
            token.upper() in op.INSTRUCTIONS
            and ln is not None
            and ln.mnemonic is not None
            and ln.mnemonic[0] == word.start()
        ):
            return api.Hover(instruction_markdown(op.INSTRUCTIONS[token.upper()], ln.mode), reg)
        v = parse.value(token, symbols)
        if v is not None:
            md = number_markdown(token, v)
            if token in defined:
                md += f"\n\nDefined on line {defined[token] + 1}."
            return api.Hover(md, reg)
        n = parse.label_line(lines, token, line_no, defined) if ln is not None else None
        if n is not None:
            return api.Hover(
                f"**{token}** · label, line {n + 1}\n\n`{view.substr(view.line_region(n)).strip()}`",  # noqa: E501
                reg,
            )
        return None

    # -- go to label ---------------------------------------------------------------------------
    def definition(self, view: api.View, pos: int) -> list[api.Location] | None:
        """F12 on a label or constant: its definition in the file (a ca65 ``@local`` in its
        scope, ``:+`` / ``:-`` the unnamed label they mean)."""
        if not self.is_asm(view) or view.path is None:
            return None
        line_no = view.line_of(pos)
        region = view.line_region(line_no)
        text = view.substr(region)
        col = pos - region.a
        token = next(
            (m.group(0) for m in DEF_AT.finditer(text) if m.start() <= col <= m.end()), None
        )
        lines, _, defined = self.lines_of(view)
        if token is None or line_no >= len(lines):
            return None
        ln = lines[line_no]
        if ln.comment is not None and col >= ln.comment:
            return None
        n = parse.label_line(lines, token, line_no, defined)
        if n is None:
            return None
        target = lines[n]
        column = target.label[0] if target.label is not None else 0
        return [api.Location(view.path, n, column)]

    # -- completion ------------------------------------------------------------------------------
    def kind_of(self, view: api.View) -> asm.Kind | None:
        """The assembler a tab's text is for (from its syntax and the settings; no lookup of
        installed programs)."""
        suffix = view.path.suffix.lower() if view.path is not None else ""
        c_folder = view.path is not None and self.c_folder(view.path.parent)
        head = view.substr(api.Region(0, min(view.length(), asm.HEAD)))
        return asm.detect(head, self.settings(), {}, suffix=suffix, c_folder=c_folder)

    def complete(self, view: api.View, pos: int) -> list[api.CompletionItem]:
        if not self.is_asm(view):
            return []
        _, symbols, defined = self.lines_of(view)
        kind = self.kind_of(view)
        region = view.line_region(view.line_of(pos))
        before = view.substr(api.Region(region.a, pos))
        m = re.search(r"(?<![\w.!@])[\w.!@]*+$", before)
        replace = api.Region(pos - len(m.group(0)) if m else pos, pos)
        items = [
            api.CompletionItem(
                name.lower(),
                "keyword",
                ins.title,
                _modes_table(ins),
                replace=replace,
                sort_text=f"1{name}",
            )
            for name, ins in op.INSTRUCTIONS.items()
        ]
        for d in DIRECTIVES.get(kind or "acme", []):
            items.append(
                api.CompletionItem(
                    d, "keyword", f"{kind or 'acme'} directive", replace=replace, sort_text=f"2{d}"
                )
            )
        for name, line in defined.items():
            detail = f"= ${symbols[name]:X}" if name in symbols else f"line {line + 1}"
            items.append(
                api.CompletionItem(
                    name,
                    "constant" if name in symbols else "reference",
                    detail,
                    replace=replace,
                    sort_text=f"0{name}",
                )
            )
        return items

    # -- build / run ------------------------------------------------------------------------------
    def build(self, view: api.View, then: Any = None) -> None:
        if self.basic.is_basic(view):
            self.basic.build(view, then)
            return
        if is_c(view):
            self.c.build(view, then)
            return
        window = self.ctx.window
        if view.path is None:
            if window is not None:
                window.status_message("C64: save the file first")
            return
        source = view.path
        text = view.text()
        settings = self.settings()
        csettings = self.c.settings()  # ca65 programs build with the cc65 suite
        out_dirs = self.output_dirs()
        kickass_ok = self.kickass_allowed(source)
        saving = view.is_dirty
        if saving:  # the assembler reads the file: save it first, like any IDE
            self.ctx.commands.execute("file.save")

        rejected: list[tuple[str, Path]] = []  # (the project's output_dir, the folder used)

        def work() -> tuple[asm.Build | str, int, str, list[asm.Message] | None]:
            if saving:
                wait_for_save(source, text)
            folder = resolve_output_folder(source, out_dirs, rejected)
            if isinstance(folder, str):
                return folder, 0, "", None
            own = dataclasses.replace(settings, output_dir=str(folder))
            suffix = source.suffix.lower()
            c_folder = suffix == ".s" and cc65.has_c_files(source.parent)
            names = {settings.acme, settings.tass, settings.java}
            which = {n: asm.find_program(n) for n in names if n}
            kind = asm.detect(text, settings, which, suffix=suffix, c_folder=c_folder)
            if kind == "ca65":  # with the cc65 suite: alone, or with the folder's C program
                return run_asm_build(source, csettings, folder)
            if kind is None:
                return (
                    "no assembler found: install ACME or 64tass, or set c64_asm.kickass_jar",
                    0,
                    "",
                    None,
                )
            if kind == "kickass" and not kickass_ok:
                return (
                    "KickAssembler not run: this folder is not trusted (an editor before 0.6.0 "
                    "has no trusted folders), and KickAssembler runs the Java plugins its "
                    f"sources name. Run {TRUST_COMMAND} if you trust the code, then build again",
                    0,
                    "",
                    None,
                )
            build = asm.plan(kind, source, own, which)
            if isinstance(build, str):
                return build, 0, "", None
            links = asm.linked([build.prg, build.labels, build.listing, build.symbols])
            if links:
                return (
                    f"{links[0]} is a symbolic link: not written through (delete it)",
                    0,
                    "",
                    None,
                )
            build.prg.parent.mkdir(parents=True, exist_ok=True)
            try:
                proc = subprocess.run(
                    build.argv,
                    capture_output=True,
                    text=True,
                    cwd=str(source.parent),
                    timeout=BUILD_TIMEOUT,
                    encoding="utf-8",
                    errors="replace",
                )
            except subprocess.TimeoutExpired:
                return f"the assembler ran longer than {BUILD_TIMEOUT:.0f} s", 1, "", None
            except OSError as e:
                return f"{build.argv[0]}: {e}", 1, "", None
            return build, proc.returncode, (proc.stdout + proc.stderr)[:MAX_OUTPUT], None

        def done(result: tuple[asm.Build | str, int, str, list[asm.Message] | None]) -> None:
            build, code, output, placed = result
            for value, used in rejected:
                self.report_output_dir(value, used)
            if isinstance(build, str):
                if window is not None:
                    window.show_error(f"C64: {build}")
                return
            messages = asm.parse_messages(build.kind, output) if placed is None else placed
            self.show_messages(source, messages)
            if code != 0 or not build.prg.exists():
                if window is not None:
                    errors = [m for m in messages if m.severity == "error"]
                    first = (
                        (errors or messages)[0].text
                        if messages
                        else (output.strip().splitlines() or ["failed"])[-1]
                    )
                    window.status_message(f"C64: build failed — {first}", 8.0)
                return
            size = build.prg.stat().st_size
            if window is not None:
                window.status_message(
                    f"C64: {build.prg.name} built ({size} bytes, {build.kind})", 6.0
                )
            if then is not None:
                then(build)

        def failed(exc: BaseException) -> None:
            if window is not None:
                window.show_error(f"C64: build failed: {exc}")

        self.ctx.run_async(work, on_done=done, on_error=failed)

    def show_messages(self, source: Path, messages: list[asm.Message]) -> None:
        by_file: dict[str, list[api.Diagnostic]] = {}
        for m in messages:
            path = Path(m.path)
            if not path.is_absolute():
                path = source.parent / path
            by_file.setdefault(str(path.resolve()), []).append(
                api.Diagnostic(m.text, m.severity, line=max(m.line - 1, 0), source="c64_asm")
            )
        self.diagnostics.clear()
        for path, items in by_file.items():
            self.diagnostics.set(path, items)

    def run(self, build: asm.Build) -> None:
        window = self.ctx.window
        vice = str(self.get("vice", "x64sc"))
        exe = asm.find_program(vice)
        if exe is None:
            if window is not None:
                window.show_error(f"C64: VICE not found (setting c64_asm.vice): {vice}")
            return
        if self.vice is not None and self.vice.poll() is None and self.get("restart_vice", True):
            self.vice.terminate()
        extra = self.get("vice_args", [])
        argv = asm.vice_argv(
            exe, build.prg, build.labels, [str(x) for x in extra] if isinstance(extra, list) else []
        )
        try:
            self.vice = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except OSError as e:
            if window is not None:
                window.show_error(f"C64: VICE did not start: {e}")
            return
        if window is not None:
            window.status_message(f"C64: {build.prg.name} running in {Path(exe).name}", 6.0)

    def stop(self) -> None:
        if self.vice is not None and self.vice.poll() is None:
            self.vice.terminate()

    # -- commands -----------------------------------------------------------------------------
    def cmd_build(self, c: api.CommandContext) -> None:
        """Assemble the current file into a .prg."""
        if self.is_source(c.view):
            self.build(c.view)  # type: ignore[arg-type]
        elif c.window is not None:
            c.window.status_message("C64: open a 6502 assembly or C file")

    def cmd_run(self, c: api.CommandContext) -> None:
        """Assemble the current file and run the .prg in VICE."""
        if self.is_source(c.view):
            self.build(c.view, then=self.run)  # type: ignore[arg-type]
        elif c.window is not None:
            c.window.status_message("C64: open a 6502 assembly or C file")

    def cmd_toggle_cycles(self, c: api.CommandContext) -> None:
        """Show or hide the cycle counts in the gutter."""
        on = not bool(self.get("show_cycles", True))
        self.ctx.settings.set(f"{NAME}.show_cycles", on)

    # -- debugging ----------------------------------------------------------------------------
    def cmd_debug(self, c: api.CommandContext) -> None:
        """Build and debug the current file in VICE (or continue a stopped program)."""
        if self.debugger.session is not None or self.is_source(c.view):
            self.debugger.start(c.view)  # type: ignore[arg-type]
        elif c.window is not None:
            c.window.status_message("C64: open a 6502 assembly or C file")

    def cmd_toggle_breakpoint(self, c: api.CommandContext, line: object = None) -> None:
        """Set or clear a breakpoint on the caret's line (or ``line``, 0-based, from a click
        on a breakpoint's dot in the gutter)."""
        if self.is_source(c.view):
            at = line + 1 if isinstance(line, int) and not isinstance(line, bool) else None
            self.debugger.toggle_breakpoint(c.view, at)  # type: ignore[arg-type]

    def cmd_pause(self, c: api.CommandContext) -> None:
        """Pause the program being debugged."""
        self.debugger.request("pause")

    def cmd_step_over(self, c: api.CommandContext) -> None:
        """Run the next instruction (a JSR runs to its return), or the C line."""
        self.debugger.step("over")

    def cmd_step_into(self, c: api.CommandContext) -> None:
        """Run the next instruction, or to the next C line (into a called C function)."""
        self.debugger.step("into")

    def cmd_step_out(self, c: api.CommandContext) -> None:
        """Run to the end of the current subroutine (its RTS), or C function."""
        self.debugger.step("out")

    def cmd_step_instruction(self, c: api.CommandContext) -> None:
        """Run one instruction (in C programs too)."""
        self.debugger.step("instruction")

    def cmd_stop_debug(self, c: api.CommandContext) -> None:
        """Stop debugging and close VICE."""
        self.debugger.stop()

    def cmd_add_watchpoint(self, c: api.CommandContext) -> None:
        """Watch an address, range, label or C variable: stop on its read, write or
        execution."""
        self.debugger.cmd_add_watch(c.view)

    def cmd_edit_breakpoint(self, c: api.CommandContext) -> None:
        """Give the caret line's breakpoint a condition or hits to ignore (in the pane)."""
        if self.is_source(c.view):
            self.debugger.edit_breakpoint(c.view)  # type: ignore[arg-type]

    def cmd_run_to_cursor(self, c: api.CommandContext) -> None:
        """Run to the caret's line and show the cycles it took."""
        if c.view is not None:
            self.debugger.run_to_cursor(c.view)

    def cmd_show_screen(self, c: api.CommandContext) -> None:
        """The Debug pane's Screen tab: the C64's screen and the VIC's registers."""
        self.debugger.pane.focus()
        self.debugger.post({"kind": "show_tab", "tab": "screen"})

    def cmd_toggle_debug_pane(self, c: api.CommandContext) -> None:
        """Show or hide the C64 Debug pane."""
        self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.{DEBUG_PANE}"})

    # -- sprites --------------------------------------------------------------------------------
    def cmd_sprite_editor(self, c: api.CommandContext) -> None:
        """Open the sprite editor, with the sprite of the selected byte lines if there is one."""
        self.sprite_pane.focus()
        view = c.view
        if view is not None and self.is_asm(view):
            self.last_asm_view = view.id
            self.send_selected_sprite(view, quiet=True)

    def asm_view(self) -> api.View | None:
        window = self.ctx.window
        views = window.views() if window is not None else []
        return next((v for v in views if v.id == self.last_asm_view and v.is_alive), None)

    def send_selected_sprite(self, view: api.View, *, quiet: bool = False) -> bool:
        sel = view.selections()
        data = None
        if sel and not sel[0].empty:
            a, b = sorted((sel[0].a, sel[0].b))
            data = sprite.sprite_from(view.substr(api.Region(a, b)))
        if data is None:
            if not quiet and self.ctx.window is not None:
                self.ctx.window.status_message(
                    "C64: select the 63 bytes of a sprite (!byte / .byte lines)"
                )
            return False
        self.sprite_pane.post({"kind": "sprite", "bytes": data})
        return True

    def from_sprite_pane(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        view = self.asm_view()
        if view is None:
            if self.ctx.window is not None and msg.get("kind") in ("load", "insert"):
                self.ctx.window.status_message("C64: open a 6502 assembly file first")
            return
        if msg.get("kind") == "load":
            self.send_selected_sprite(view)
        elif msg.get("kind") == "insert":
            data = msg.get("bytes")
            if (
                not isinstance(data, list)
                or len(data) != sprite.SPRITE_BYTES
                or not all(isinstance(x, int) and not isinstance(x, bool) for x in data)
            ):
                return
            kind = self.kind_of(view)
            text = sprite.format_sprite([int(x) & 0xFF for x in data], sprite.directive_for(kind))
            sel = view.selections()
            a, b = sorted((sel[0].a, sel[0].b)) if sel else (0, 0)
            if a == b:  # nothing selected: above the caret's line
                a = b = view.line_region(view.line_of(a)).a
            with view.edit():
                view.replace(api.Region(a, b), text)
            view.activate()

    # -- disk images ----------------------------------------------------------------------------
    def cmd_build_disk(self, c: api.CommandContext) -> None:
        """Build the .prg and put it on a .d64 disk image (VICE's c1541)."""
        if self.is_source(c.view):
            self.build(c.view, then=self.make_disk)  # type: ignore[arg-type]
        elif c.window is not None:
            c.window.status_message("C64: open a 6502 assembly or C file")

    def make_disk(self, build: asm.Build) -> None:
        window = self.ctx.window
        tool = str(self.get("c1541", "c1541"))
        exe = asm.find_program(tool)
        if exe is None:
            if window is not None:
                window.show_error(
                    f"C64: c1541 not found (setting c64_asm.c1541, part of VICE): {tool}"
                )
            return
        d64 = build.prg.with_suffix(".d64")
        name = sprite.disk_name(build.source or build.prg)
        argv = sprite.c1541_argv(exe, build.prg, d64, name)

        def work() -> tuple[int, str]:
            if asm.linked([d64]):
                return 1, f"{d64} is a symbolic link: not written through (delete it)"
            proc = subprocess.run(
                argv, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace"
            )
            return proc.returncode, proc.stdout + proc.stderr

        def done(result: tuple[int, str]) -> None:
            code, out = result
            if window is None:
                return
            if code == 0 and d64.exists():
                window.status_message(f'C64: {d64.name} written; LOAD"{name}",8,1', 8.0)
            else:
                window.show_error(f"C64: c1541 failed:\n{out.strip()[-600:]}")

        def failed(exc: BaseException) -> None:
            if window is not None:
                window.show_error(f"C64: c1541 failed: {exc}")

        self.ctx.run_async(work, on_done=done, on_error=failed)


DIRECTIVES: dict[str, list[str]] = {
    "acme": [
        "!to",
        "!source",
        "!binary",
        "!byte",
        "!word",
        "!fill",
        "!align",
        "!text",
        "!pet",
        "!scr",
        "!macro",
        "!if",
        "!ifdef",
        "!for",
        "!zone",
        "!cpu",
        "!pseudopc",
        "!set",
        "!warn",
        "!error",
    ],
    "64tass": [
        ".byte",
        ".word",
        ".text",
        ".null",
        ".fill",
        ".align",
        ".include",
        ".binary",
        ".cpu",
        ".enc",
        ".logical",
        ".here",
        ".proc",
        ".pend",
        ".block",
        ".bend",
        ".if",
        ".else",
        ".endif",
        ".macro",
        ".endm",
        ".rept",
        ".next",
        ".var",
    ],
    "kickass": [
        ".byte",
        ".word",
        ".text",
        ".fill",
        ".align",
        ".import",
        ".pc",
        ".const",
        ".var",
        ".label",
        ".macro",
        ".function",
        ".for",
        ".if",
        ".print",
        ".encoding",
        ".namespace",
        "BasicUpstart2",
    ],
    "ca65": [
        ".byte",
        ".word",
        ".addr",
        ".res",
        ".asciiz",
        ".lobytes",
        ".hibytes",
        ".segment",
        ".code",
        ".rodata",
        ".data",
        ".bss",
        ".zeropage",
        ".proc",
        ".endproc",
        ".scope",
        ".endscope",
        ".import",
        ".importzp",
        ".export",
        ".exportzp",
        ".global",
        ".include",
        ".incbin",
        ".macro",
        ".endmacro",
        ".if",
        ".else",
        ".endif",
        ".ifdef",
        ".repeat",
        ".endrep",
        ".define",
        ".setcpu",
        ".macpack",
        ".org",
        ".lobyte",
        ".hibyte",
        ".struct",
        ".endstruct",
    ],
}


def _modes_table(ins: op.Instruction, current: str | None = None) -> str:
    rows = ["| Mode | Syntax | Opcode | Bytes | Cycles |", "|---|---|---|---|---|"]
    for mode, o in ins.modes.items():
        cyc = f"{o.cycles}" + ("+1 page" if o.page else "")
        if ins.branch:
            cyc = "2 (+1 taken, +1 page)"
        mark = "**" if mode == current else ""
        rows.append(
            f"| {mark}{mode}{mark} | `{ins.name} {op.MODE_SYNTAX[mode]}`".rstrip()
            + f" | ${o.opcode:02X} | {op.SIZE[mode]} | {cyc} |"
        )
    return "\n".join(rows)


def instruction_markdown(ins: op.Instruction, mode: str | None) -> str:
    flags = " ".join(ins.flags) if ins.flags else "none"
    return f"**{ins.name}** — {ins.title}\n\nFlags changed: {flags}\n\n{_modes_table(ins, mode)}"


def number_markdown(token: str, v: int) -> str:
    parts = [f"**{token}** = ${v:X} · {v}"]
    if 0 <= v <= 0xFFFF:
        parts[0] += f" · %{v:08b}" if v <= 0xFF else f" · %{v:016b}"
    if 0 <= v <= 0xFFFF:
        what = c64map.describe(v)
        if what:
            parts.append(f"C64: {what}")
    if 0 <= v <= 15:
        parts.append(f"As a colour: {c64map.COLORS[v]}")
    return "\n\n".join(parts)


PLUGIN: C64 | None = None  # the running instance (tests, diagnosis)


def activate(ctx: api.PluginContext) -> None:
    global PLUGIN
    c64 = PLUGIN = C64(ctx)
    ctx.commands.register(f"{NAME}.build", c64.cmd_build)
    ctx.commands.register(f"{NAME}.run", c64.cmd_run)
    ctx.commands.register(f"{NAME}.toggle_cycles", c64.cmd_toggle_cycles)
    ctx.hover_provider(c64.hover, globs=GLOBS)
    ctx.completion_provider(c64.complete, globs=GLOBS, trigger_characters=["!", "."])
    ctx.definition_provider(c64.definition, globs=GLOBS)
    ctx.hover_provider(c64.c.hover, globs=C_GLOBS)
    ctx.completion_provider(c64.c.complete, globs=C_GLOBS, trigger_characters=["."])
    ctx.hover_provider(c64.basic.hover, globs=BASIC_GLOBS)
    ctx.completion_provider(c64.basic.complete, globs=BASIC_GLOBS, trigger_characters=["{"])
    ctx.definition_provider(c64.basic.definition, globs=BASIC_GLOBS)
    ctx.events.on("file_opened", c64.on_opened)
    ctx.events.on("file_saved", c64.on_saved)
    ctx.events.on("text_changed", c64.on_text)
    ctx.events.on("view_activated", c64.on_activated)
    ctx.events.on("caret_moved", c64.on_caret)
    ctx.events.on("file_closed", c64.on_closed)
    ctx.events.on("settings_changed", c64.on_settings)
    commands = {
        "debug": c64.cmd_debug,
        "toggle_breakpoint": c64.cmd_toggle_breakpoint,
        "pause": c64.cmd_pause,
        "step_over": c64.cmd_step_over,
        "step_into": c64.cmd_step_into,
        "step_out": c64.cmd_step_out,
        "stop_debug": c64.cmd_stop_debug,
        "toggle_debug_pane": c64.cmd_toggle_debug_pane,
        "add_watchpoint": c64.cmd_add_watchpoint,
        "edit_breakpoint": c64.cmd_edit_breakpoint,
        "run_to_cursor": c64.cmd_run_to_cursor,
        "show_screen": c64.cmd_show_screen,
        "sprite_editor": c64.cmd_sprite_editor,
        "build_disk": c64.cmd_build_disk,
        "step_instruction": c64.cmd_step_instruction,
        "setup_c_project": c64.c.cmd_setup_project,
        "new_c_program": c64.c.cmd_new_program,
        "show_c_code": c64.code_view.cmd_show,
        "renumber_basic": c64.basic.cmd_renumber,
        "basic_references": c64.basic.cmd_references,
        "goto_basic_line": c64.basic.cmd_goto_line,
        "open_basic_prg": c64.basic.cmd_open_prg,
        "show_generated_basic": c64.basic.gen.cmd_show,
    }
    for cid, fn in commands.items():
        ctx.commands.register(f"{NAME}.{cid}", fn)
    c64.code_view.register()
    c64.graphics.register()
    c64.basic.gen.register()
    ctx.on_dispose(c64.debugger.end)
    ctx.on_dispose(c64.stop)
    window = ctx.window
    for v in window.views() if window is not None else []:
        if c64.is_source(v) or is_bas(v):  # a .bas file: its folder is looked at
            c64.decorate(v)
