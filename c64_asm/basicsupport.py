"""Commodore BASIC V2 in C64 Studio: ``.bas`` files (numbered BASIC in petcat's text form,
:mod:`basic`) and ``.sbas`` files (structured BASIC without line numbers, :mod:`sbasic`).
Colours, diagnostics, hovers (keywords, control codes, the memory map at POKE / PEEK / SYS /
WAIT, the assembly labels of a built program at a SYS address), completion, go to a line or
label, find references, renumbering, the build into ``build/<name>.prg`` (the built-in
tokenizer, or petcat), the generated listing of a structured file next to it, opening a
BASIC ``.prg`` as a listing, and what the debugger needs to stop on BASIC lines.

Which ``.bas`` files are C64 BASIC (``c64_asm.basic_files``): ``auto`` takes a ``.bas``
file in a folder with other C64 files (``.prg``, ``.d64``, ``.t64``, assembly, ``.sbas``)
or with a petcat control code (``{clr}``, ``{red}`` …) in it; other BASIC dialects' ``.bas``
files stay plain. ``.sbas`` files are always structured C64 BASIC.

Every editor API call happens on the GUI thread; analysing a file, folders, builds and
petcat run in workers.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard

from untitled3000 import api

from . import assemblers as asm
from . import basic, basicvars, c64map, sbasic

if TYPE_CHECKING:
    from .main import C64

BASIC_GLOBS = ["*.bas", "*.sbas"]
NAME = "c64_asm"
COLORS = {
    "keyword": "#3b82f6",
    "lineno": "#8b8b8b",
    "number": "#d97706",
    "string": "#dc2626",
    "control": "#c026d3",
    "comment": "#6b8e23",
    "data": "#0d9488",
    "variable": "#0f766e",
    "label": "#c026d3",
}
# The editor has 8 highlight slots for all plugins together (taken per key, kept until the
# plugin stops): BASIC paints with the assembly colour keys (their colour is set per view),
# so a BASIC debug session needs no more than the 6 colours and the 2 debugger marks.
# Line numbers share the numbers' colour, DATA text the strings'.
KEY_OF = {
    "keyword": "mnemonic", "lineno": "number", "number": "number", "string": "string",
    "data": "string", "control": "label", "label": "label", "comment": "comment",
    "variable": "directive",
}  # fmt: skip
KEY_COLOR = {"mnemonic": COLORS["keyword"], "number": COLORS["number"],
             "string": COLORS["string"], "label": COLORS["control"],
             "comment": COLORS["comment"], "directive": COLORS["variable"]}  # fmt: skip
ANALYSE_DELAY = 0.25
MAX_LIVE_CHARS = 400_000
# the caret's line that hover, F12 and references read on the GUI thread (a BASIC line
# is at most 80 characters on the C64; a longer one is no program line)
MAX_LINE_CHARS = 4000
MAX_PRG = 0x10000 + 2  # a .prg opened as a listing
C64_SUFFIXES = {".prg", ".d64", ".t64", ".asm", ".a65", ".s65", ".tas", ".6502", ".65s", ".sbas"}
MAX_FOLDER_ENTRIES = 2000
LABEL_FILES = 20  # VICE label files (.vs / .lbl) read from a build folder for SYS hovers
MAX_LABEL_FILE = 2 * 1024 * 1024
LABELS_TTL = 5.0  # seconds before a build folder's label files are looked at again
PETCAT_TIMEOUT = 30.0
_CONTROL_HINT = re.compile(
    r"\{(?:clr|home|down|up|left|rght|right|rvon|rvof|red|wht|white|blk|black|grn|blu|yel|"
    r"cyn|pur|orng|brn|lred|gry1|gry2|gry3|lgrn|lblu|del|inst|swlc|swuc|CBM-[A-Z]|SHIFT-[A-Z]|"
    r"\$[0-9a-f]{2})\}"
)
_LABEL_LINE = re.compile(r"al\s+(?:C:)?([0-9A-Fa-f]{4,6})\s+\.?([\w.@]+)")
_LINE_NUMBER = re.compile(r"^[ \t]*(\d*).*$", re.M)  # one match a line: its number, or ""
_WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ$#(")
_PETCAT_ERROR = re.compile(r"line (\d+)\s*-\s*(.+)")
MEMORY_KEYWORDS = {0x97: "POKE", 0x9E: "SYS", 0x92: "WAIT", 0xC2: "PEEK"}
ERRORS = (
    "", "TOO MANY FILES", "FILE OPEN", "FILE NOT OPEN", "FILE NOT FOUND", "DEVICE NOT PRESENT",
    "NOT INPUT FILE", "NOT OUTPUT FILE", "MISSING FILE NAME", "ILLEGAL DEVICE NUMBER",
    "NEXT WITHOUT FOR", "SYNTAX", "RETURN WITHOUT GOSUB", "OUT OF DATA", "ILLEGAL QUANTITY",
    "OVERFLOW", "OUT OF MEMORY", "UNDEF'D STATEMENT", "BAD SUBSCRIPT", "REDIM'D ARRAY",
    "DIVISION BY ZERO", "ILLEGAL DIRECT", "TYPE MISMATCH", "STRING TOO LONG", "FILE DATA",
    "FORMULA TOO COMPLEX", "CAN'T CONTINUE", "UNDEF'D FUNCTION", "VERIFY", "LOAD", "BREAK",
)  # fmt: skip


def is_bas(view: api.View | None) -> bool:
    return view is not None and view.path is not None and view.path.suffix.lower() == ".bas"


def is_sbas(view: api.View | None) -> bool:
    return view is not None and view.path is not None and view.path.suffix.lower() == ".sbas"


def has_c64_files(folder: Path) -> bool:
    """Whether ``folder`` has other C64 files (worker thread)."""
    try:
        with os.scandir(folder) as it:
            for k, entry in enumerate(it):
                if k >= MAX_FOLDER_ENTRIES:
                    break
                if os.path.splitext(entry.name)[1].lower() in C64_SUFFIXES:
                    return True
    except OSError:
        return False
    return False


def read_labels(folder: Path) -> dict[int, list[str]]:
    """The labels of the VICE label files (``al C:0810 .start``, ld65's ``al 000810 .start``)
    in a build folder: address -> names (worker thread)."""
    out: dict[int, list[str]] = {}
    try:
        files = sorted(p for p in folder.iterdir() if p.suffix.lower() in (".vs", ".lbl"))
    except OSError:
        return out
    for path in files[:LABEL_FILES]:
        try:
            if path.stat().st_size > MAX_LABEL_FILE:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            m = _LABEL_LINE.match(line.strip())
            if m:
                names = out.setdefault(int(m.group(1), 16) & 0xFFFF, [])
                if m.group(2) not in names and len(names) < 4:
                    names.append(m.group(2))
    return out


@dataclass
class Analysis:
    """A file analysed in a worker: its pieces to colour, its problems, and the program."""

    pieces: list[tuple[int, int, int, str]]
    problems: list[basic.Problem]
    program: basic.Program | None = None
    output: sbasic.Output | None = None
    # a .bas file: BASIC line number -> the (first) source line with it, for hovers and F12
    numbered: dict[int, int] = field(default_factory=dict)


def analyse(text: str, structured: bool, options: dict[str, Any]) -> Analysis:
    """Colours, problems and the line numbers of ``text`` (worker thread)."""
    if structured:
        out = sbasic.compile_text(text, **options)
        return Analysis(sbasic.pieces(text), out.problems, output=out)
    program = basic.analyse(text)
    pieces: list[tuple[int, int, int, str]] = []
    numbered: dict[int, int] = {}
    for line in program.lines:
        if line.number is not None:
            numbered.setdefault(line.number, line.index)
        for p in line.pieces:
            if p.kind in COLORS:
                pieces.append((line.index, p.start, p.end, p.kind))
    return Analysis(pieces, program.problems, program=program, numbered=numbered)


@dataclass
class BasicInfo:
    """What the debugger needs of a BASIC build: line numbers <-> source lines (1-based),
    and the long names of a structured program."""

    source: Path
    lines: dict[int, int] = field(default_factory=dict)  # BASIC line -> source line
    numbers: dict[int, int] = field(default_factory=dict)  # source line -> BASIC line
    names: dict[str, str] = field(default_factory=dict)  # BASIC name -> source name

    def number_for(self, line: int) -> int | None:
        """The BASIC line of a source line, or of the next one with code (a breakpoint on
        ELSE / END IF / a label stops at the line after it)."""
        if line in self.numbers:
            return self.numbers[line]
        later = [n for n in self.numbers if n > line]
        return self.numbers[min(later)] if later else None


class BasicSupport:
    def __init__(self, c64: C64) -> None:
        self.c64 = c64
        self.ctx = c64.ctx
        self.diagnostics = self.ctx.diagnostics("c64_basic")
        self.folders: dict[str, bool] = {}  # folder -> it has other C64 files
        self.asked: set[str] = set()
        self.tokens: dict[int, int] = {}  # view id -> the latest scheduled analysis
        self.results: dict[int, Analysis] = {}  # view id -> the latest analysis
        self.labels: dict[str, tuple[float, dict[int, list[str]]]] = {}
        self.builds: dict[str, BasicInfo] = {}  # .prg path -> its lines
        # view id -> ((change count, length), a petcat control code in its head): is_basic
        # runs on every caret move, hover and command check (main.is_source)
        self.hints: dict[int, tuple[tuple[int, int], bool]] = {}
        self.gen = GeneratedView(self)
        self.state_seq = 0  # the latest BASIC stop shown (show_state): older answers drop

    # -- which files ------------------------------------------------------------------------------
    def files_setting(self) -> str:
        value = str(self.c64.get("basic_files", "auto")).lower()
        return value if value in ("auto", "always", "never") else "auto"

    def too_big(self, view: api.View, what: str = "") -> bool:
        """Over :data:`MAX_LIVE_CHARS`: the file is not analysed, and the features that need
        its analysis (hovers, F12, references, go to line, renumbering) are off; ``what``
        names a refused command in a status message."""
        if view.length() <= MAX_LIVE_CHARS:
            return False
        window = self.ctx.window
        if what and window is not None:
            window.status_message(
                f"C64: {what} is off in a BASIC file over {MAX_LIVE_CHARS // 1000} K characters",
                6.0,
            )
        return True

    def is_basic(self, view: api.View | None) -> bool:
        """A C64 BASIC file: ``.sbas``, or a ``.bas`` file by ``c64_asm.basic_files``."""
        if is_sbas(view):
            return True
        if not is_bas(view) or view is None or view.path is None:
            return False
        mode = self.files_setting()
        if mode != "auto":
            return mode == "always"
        if self.folders.get(str(view.path.parent), False):
            return True
        key = (self.c64.edits.get(view.id, 0), view.length())
        cached = self.hints.get(view.id)
        if cached is not None and cached[0] == key:
            return cached[1]
        head = view.substr(api.Region(0, min(view.length(), 20000)))
        found = _CONTROL_HINT.search(head) is not None
        self.hints[view.id] = (key, found)
        return found

    def check_folder(self, folder: Path) -> None:
        key = str(folder)
        if key in self.folders or key in self.asked:
            return
        self.asked.add(key)

        def done(found: bool) -> None:
            self.asked.discard(key)
            self.folders[key] = found
            if found:
                window = self.ctx.window
                for v in window.views() if window is not None else []:
                    if is_bas(v) and v.path is not None and v.path.parent == folder:
                        self.decorate(v)

        self.ctx.run_async(lambda: has_c64_files(folder), on_done=done,
                           on_error=lambda _e: self.asked.discard(key))  # fmt: skip

    def options(self) -> dict[str, Any]:
        def number(key: str, default: int) -> int:
            try:
                return int(self.c64.get(key, default))
            except (TypeError, ValueError):
                return default

        return {
            "start": max(0, min(number("basic_start", 10), basic.MAX_LINE_NUMBER)),
            "step": max(1, min(number("basic_step", 10), 1000)),
            "pack": bool(self.c64.get("basic_pack", True)),
            "strip_rem": bool(self.c64.get("basic_strip_rem", False)),
        }

    # -- decorations ------------------------------------------------------------------------------
    def decorate(self, view: api.View) -> None:
        if not view.is_alive or view.path is None:
            return
        if is_bas(view) and self.files_setting() == "auto":
            self.check_folder(view.path.parent)
        on = self.is_basic(view)
        self.ctx.set_context(f"{NAME}.file", on, view=view)
        self.ctx.set_context(f"{NAME}.basic_file", on, view=view)
        if not on:
            self.clear(view)
            return
        self.c64.debugger.show_breakpoints(view)
        self.schedule(view, delay=0.0)

    def on_text(self, view: api.View) -> None:
        """Typed in a .bas / .sbas file: analyse it again (a .bas file may have become C64
        BASIC with its first {clr})."""
        if self.is_basic(view):
            if view.id not in self.results:
                self.decorate(view)
            else:
                self.schedule(view)

    def clear(self, view: api.View) -> None:
        for key in KEY_COLOR:
            view.clear_decorations(f"{NAME}.{key}")
        self.results.pop(view.id, None)
        if view.path is not None:
            self.diagnostics.set(str(view.path.resolve()), [])

    def schedule(self, view: api.View, delay: float = ANALYSE_DELAY) -> None:
        """Analyse ``view`` in a worker once typing pauses; a result for an older text is
        dropped."""
        token = self.tokens.get(view.id, 0) + 1
        self.tokens[view.id] = token

        def due(_r: Any) -> None:
            if self.tokens.get(view.id) != token or not view.is_alive:
                return
            if view.length() > MAX_LIVE_CHARS:
                self.clear(view)
                return
            text = view.text()
            structured = is_sbas(view)
            options = self.options()

            def done(result: Analysis) -> None:
                if self.tokens.get(view.id) != token or not view.is_alive:
                    return
                self.results[view.id] = result
                self.show(view, result)
                self.gen.refresh(view)

            self.ctx.run_async(lambda: analyse(text, structured, options), on_done=done,
                               on_error=lambda _e: None)  # fmt: skip
            self.refresh_labels(view)

        self.ctx.run_async(asyncio.sleep(delay), on_done=due)

    def show(self, view: api.View, result: Analysis) -> None:
        count = view.line_count()
        starts: dict[int, int] = {}

        def start(line: int) -> int:
            if line not in starts:
                starts[line] = view.line_region(line).a
            return starts[line]

        if self.c64.get("colors", True):
            by: dict[str, list[api.Region]] = {k: [] for k in KEY_COLOR}
            for line, a, b, kind in result.pieces:
                if line < count:
                    s = start(line)
                    by[KEY_OF[kind]].append(api.Region(s + a, s + b))
            for key, regions in by.items():
                view.highlight(f"{NAME}.{key}", regions, style="text", color=KEY_COLOR[key])
        else:
            for key in KEY_COLOR:
                view.clear_decorations(f"{NAME}.{key}")
        items = []
        for p in result.problems[:500]:
            if p.line >= count:
                continue
            if p.start == p.end == 0:
                items.append(api.Diagnostic(p.message, p.severity, line=p.line, source="basic",
                                            code=p.code or None))  # fmt: skip
            else:
                s = start(p.line)
                items.append(api.Diagnostic(p.message, p.severity,
                                            region=api.Region(s + p.start, s + p.end),
                                            source="basic", code=p.code or None))  # fmt: skip
        if view.path is not None:
            self.diagnostics.set(str(view.path.resolve()), items)

    def refresh_labels(self, view: api.View) -> None:
        """Read the assembly labels of the build folder (for SYS hovers), at most every
        LABELS_TTL seconds."""
        if view.path is None:
            return
        source = view.path
        key = str(source.parent)
        seen = self.labels.get(key)
        if seen is not None and time.monotonic() - seen[0] < LABELS_TTL:
            return
        self.labels[key] = (time.monotonic(), seen[1] if seen else {})
        out_dirs = self.c64.output_dirs()

        def work() -> dict[int, list[str]]:
            from .main import resolve_output_folder

            folder = resolve_output_folder(source, out_dirs, [])
            return read_labels(folder) if isinstance(folder, Path) else {}

        self.ctx.run_async(work, on_done=lambda found: self.labels.__setitem__(
            key, (time.monotonic(), found)), on_error=lambda _e: None)  # fmt: skip

    def forget(self, alive: set[int]) -> None:
        for vid in [v for v in self.results if v not in alive]:
            del self.results[vid]
        for vid in [v for v in self.tokens if v not in alive]:
            del self.tokens[vid]
        for vid in [v for v in self.hints if v not in alive]:
            del self.hints[vid]

    # -- hover ------------------------------------------------------------------------------------
    def hover(self, view: api.View, pos: int) -> api.Hover | None:
        if not self.is_basic(view) or self.too_big(view):
            return None
        line_no = view.line_of(pos)
        region = view.line_region(line_no)
        if region.b - region.a > MAX_LINE_CHARS:
            return None
        text = view.substr(region)
        col = pos - region.a
        if is_sbas(view):
            return self.hover_sbas(view, line_no, text, col, region.a)
        line = basic.crunch(text, line_no)
        piece = next((p for p in line.pieces if p.start <= col < max(p.end, p.start + 1)), None)
        if piece is None:
            return None
        reg = api.Region(region.a + piece.start, region.a + piece.end)
        word = text[piece.start : piece.end]
        if piece.kind == "keyword":
            return api.Hover(keyword_markdown(piece.value, word), reg)
        if piece.kind == "control":
            return api.Hover(control_markdown(word, piece.value), reg)
        if piece.kind == "number":
            target = next((t for t in line.targets if t.start <= col < t.end), None)
            if target is not None:
                return api.Hover(self.target_markdown(view, target.number), reg)
            kw = _keyword_before(line, piece.start)
            if kw in MEMORY_KEYWORDS:
                return api.Hover(self.address_markdown(view, word, kw), reg)
            return None
        if piece.kind == "lineno" and line.number is not None:
            uses = self.references_to(view, line.number)
            if uses is None:  # not analysed yet
                return api.Hover(f"**line {line.number}**", reg)
            return api.Hover(f"**line {line.number}** · {len(uses)} reference"
                             f"{'' if len(uses) == 1 else 's'} (GOTO, GOSUB, THEN …)",
                             reg)  # fmt: skip
        if piece.kind == "variable":
            name = word.upper()
            suffix = name[-1] if name[-1] in "$%" else ""
            stem = name[:-1] if suffix else name
            kind = {"$": "string", "%": "integer"}.get(suffix, "float")
            md = f"**{name}** · {kind} variable"
            if len(stem) > 2:
                md += f"\n\nBASIC V2 sees only **{stem[:2]}{suffix}** (the first two letters)."
            return api.Hover(md, reg)
        return None

    def hover_sbas(
        self, view: api.View, line_no: int, text: str, col: int, base: int
    ) -> api.Hover | None:
        problems: list[basic.Problem] = []
        toks = sbasic.lex([(line_no, text)], problems)
        k = next((i for i, t in enumerate(toks) if t.col <= col < max(t.end, t.col + 1)), None)
        if k is None:
            return None
        t = toks[k]
        reg = api.Region(base + t.col, base + t.end)
        result = self.results.get(view.id)
        out = result.output if result is not None else None
        nxt = toks[k + 1] if k + 1 < len(toks) else None
        if t.text == "end" and nxt is not None and nxt.text == "if":
            return api.Hover("**END IF** · structured BASIC (lowered to IF / GOTO)",
                             api.Region(base + t.col, base + nxt.end))  # fmt: skip
        if t.kind == "kw":
            return api.Hover(keyword_markdown(basic.TOKENS[t.text], t.text), reg)
        if t.kind == "word":
            return api.Hover(f"**{t.text.upper()}** · structured BASIC (lowered to IF / GOTO)", reg)
        if t.kind == "str":
            i = text.rfind("{", t.col, col + 1)
            found = basic.parse_brace(text, i) if i >= 0 else None
            if isinstance(found, tuple) and col < found[1]:
                return api.Hover(control_markdown(text[i : found[1]], found[0][0]),
                                 api.Region(base + i, base + found[1]))  # fmt: skip
            return None
        if t.kind == "num":
            prev = toks[k - 1] if k > 0 else None
            if prev is not None and prev.text == "(" and k > 1:
                prev = toks[k - 2]
            kw = basic.TOKENS.get(prev.text) if prev is not None and prev.kind == "kw" else None
            if kw in MEMORY_KEYWORDS:
                return api.Hover(self.address_markdown(view, t.text, kw), reg)
            return None
        if t.kind == "name" and out is not None:
            if t.text in out.labels:
                return api.Hover(f"**{t.text}** · label, BASIC line {out.labels[t.text]}", reg)
            if t.text in out.consts:
                return api.Hover(f"**{t.text}** · const = `{out.consts[t.text]}`", reg)
            name = out.basic_name(t.text)
            return api.Hover(f"**{t.text}** → `{name.upper()}` in BASIC V2", reg)
        return None

    def target_markdown(self, view: api.View, number: int) -> str:
        found = self.line_with_number(view, number)
        if found is None:
            return f"**line {number}** · not in this program"
        if found >= view.line_count():
            return f"**line {number}**"
        text = view.substr(view.line_region(found)).strip()[:120]
        return f"**line {number}** (line {found + 1} of the file)\n\n`{text}`"

    def address_markdown(self, view: api.View, word: str, kw: int) -> str:
        from .main import number_markdown

        try:  # a structured file may write $d020 or %101
            value = int(word[1:], {"$": 16, "%": 2}[word[0]]) if word[:1] in "$%" else int(word)
        except (ValueError, KeyError, IndexError):
            return word
        md = number_markdown(word, value)
        if kw == 0x9E and view.path is not None:
            seen = self.labels.get(str(view.path.parent))
            names = seen[1].get(value) if seen is not None else None
            if names:
                md += f"\n\nAssembly: **{', '.join(names)}** (from the build folder's labels)"
        return md

    # -- lines and references ---------------------------------------------------------------------
    def line_with_number(self, view: api.View, number: int) -> int | None:
        """The source line of BASIC line ``number``: from the latest analysis (a dict, no
        call per line), else one read of the text (bounded by :data:`MAX_LIVE_CHARS`)."""
        result = self.results.get(view.id)
        if result is not None and result.program is not None:
            return result.numbered.get(number)
        if self.too_big(view):
            return None
        for i, m in enumerate(_LINE_NUMBER.finditer(view.text())):
            if m.group(1) and int(m.group(1)) == number:
                return i
        return None

    def references_to(self, view: api.View, number: int) -> list[tuple[int, basic.Target]] | None:
        """The jumps to line ``number`` by the latest analysis; None before there is one (the
        analysis runs in a worker, never here on the GUI thread)."""
        result = self.results.get(view.id)
        program = result.program if result is not None else None
        if program is None:
            return None
        return [(ln.index, t) for ln in program.lines for t in ln.targets if t.number == number]

    def definition(self, view: api.View, pos: int) -> list[api.Location] | None:
        if not self.is_basic(view) or view.path is None or self.too_big(view):
            return None
        line_no = view.line_of(pos)
        region = view.line_region(line_no)
        if region.b - region.a > MAX_LINE_CHARS:
            return None
        text = view.substr(region)
        col = pos - region.a
        if is_sbas(view):
            toks = sbasic.lex([(line_no, text)], [])
            t = next((t for t in toks if t.col <= col <= t.end and t.kind == "name"), None)
            result = self.results.get(view.id)
            out = result.output if result is not None else None
            if t is None or out is None or t.text not in out.label_lines:
                return None
            found = out.label_lines[t.text]
        else:
            line = basic.crunch(text, line_no)
            target = next((t for t in line.targets if t.start <= col <= t.end), None)
            if target is None:
                return None
            found = self.line_with_number(view, target.number)
        # the analysis may be a little older than the text (lines deleted since)
        if found is None or found >= view.line_count():
            return None
        return [api.Location(view.path, found, 0)]

    def cmd_references(self, c: api.CommandContext) -> None:
        """List the lines that jump to the caret's line (or label)."""
        view, window = c.view, c.window or self.ctx.window
        if window is None or view is None or not self.is_basic(view):
            return
        if self.too_big(view, "Find BASIC References"):
            return
        sel = view.selections()
        line_no = view.line_of(sel[0].b) if sel else 0
        region = view.line_region(line_no)
        if region.b - region.a > MAX_LINE_CHARS:
            window.status_message(f"C64: the caret's line is over {MAX_LINE_CHARS} characters")
            return
        text = view.substr(region)
        col = (sel[0].b - region.a) if sel else 0
        items: list[api.QuickItem] = []
        if is_sbas(view):
            result = self.results.get(view.id)
            out = result.output if result is not None else None
            if out is None:
                window.status_message("C64: the file is still being analysed; try again")
                return
            toks = sbasic.lex([(line_no, text)], [])
            name = next((t.text for t in toks if t.kind == "name" and t.col <= col <= t.end), "")
            if name not in out.label_lines:
                label = next((n for n, ln in out.label_lines.items() if ln == line_no), "")
                name = label
            if not name:
                window.status_message("C64: put the caret on a label")
                return
            for r in out.refs:
                if r.label == name and r.line < view.line_count():
                    items.append(api.QuickItem(view.substr(view.line_region(r.line)).strip(),
                                               f"line {r.line + 1}", (r.line, r.col)))  # fmt: skip
            what = name
        else:
            line = basic.crunch(text, line_no)
            target = next((t for t in line.targets if t.start <= col <= t.end), None)
            number = target.number if target is not None else line.number
            if number is None:
                window.status_message("C64: put the caret on a numbered line or a GOTO target")
                return
            uses = self.references_to(view, number)
            if uses is None:
                window.status_message("C64: the file is still being analysed; try again")
                return
            for index, t in uses:
                if index >= view.line_count():  # the analysis is older than the text
                    continue
                items.append(api.QuickItem(view.substr(view.line_region(index)).strip(),
                                           f"line {index + 1}", (index, t.start)))  # fmt: skip
            what = f"line {number}"
        if not items:
            window.status_message(f"C64: nothing jumps to {what}")
            return

        def go(item: api.QuickItem) -> None:
            line, column = item.payload
            if view.is_alive:
                at = view.line_region(line).a + column
                view.activate()
                view.set_selections([api.Region(at, at)])
                view.scroll_to_line(line, at="center")

        window.quick_panel(items, go, placeholder=f"{len(items)} jump(s) to {what}")

    def cmd_goto_line(self, c: api.CommandContext) -> None:
        """Pick a BASIC line number (the one in an error message from VICE) and go to it."""
        view, window = c.view, c.window or self.ctx.window
        if window is None or view is None or not self.is_basic(view):
            if window is not None:
                window.status_message("C64: open a C64 BASIC file (.bas / .sbas)")
            return
        if self.too_big(view, "Go to BASIC Line"):
            return
        result = self.results.get(view.id)
        items: list[api.QuickItem] = []
        if is_sbas(view):
            out = result.output if result is not None else None
            for gl in out.lines if out is not None else []:
                src = gl.parts[0][2] if gl.parts else 0
                items.append(api.QuickItem(f"{gl.number} {gl.text}"[:120], f"line {src + 1}",
                                           src))  # fmt: skip
        else:
            program = result.program if result is not None else None  # analysed in a worker
            for ln in program.lines if program is not None else []:
                items.append(api.QuickItem(ln.text.strip()[:120], f"line {ln.index + 1}",
                                           ln.index))  # fmt: skip

        if result is None:
            window.status_message("C64: the file is still being analysed; try again")
            return

        def go(item: api.QuickItem) -> None:
            if view.is_alive:
                at = view.line_region(item.payload).a
                view.activate()
                view.set_selections([api.Region(at, at)])
                view.scroll_to_line(item.payload, at="center")

        window.quick_panel(items, go, placeholder="BASIC line number (from ?ERROR IN …)")

    # -- completion -------------------------------------------------------------------------------
    def complete(self, view: api.View, pos: int) -> list[api.CompletionItem] | None:
        if not self.is_basic(view):
            return None
        region = view.line_region(view.line_of(pos))
        before = view.substr(api.Region(region.a, pos))
        brace = before.rfind("{")
        if brace >= 0 and "}" not in before[brace:] and before[:brace].count('"') % 2 == 1:
            typed = before[brace + 1 :]
            replace = api.Region(pos - len(typed), pos)
            items = []
            for name, code in basic.CONTROL_CODES.items():
                if basic.CONTROL_NAMES.get(code) != name:
                    continue  # the canonical name of each code
                help_text = basic.CONTROL_HELP.get(code, "")
                detail = f"${code:02X} {help_text}".strip()
                order = f"{0 if help_text else 1}{name}"
                items.append(api.CompletionItem(name, "constant", detail, insert_text=name + "}",
                                                replace=replace, sort_text=order))  # fmt: skip
            return items
        k = len(before)
        while k > 0 and len(before) - k < 12 and (before[k - 1] in _WORD_CHARS):
            k -= 1
        typed = before[k:]
        replace = api.Region(pos - len(typed), pos)
        out = []
        for kw in basic.KEYWORDS:
            if not kw[0].isalpha():
                continue
            out.append(api.CompletionItem(kw, "keyword", f"${basic.TOKENS[kw]:02X}",
                                          basic.DESCRIPTIONS.get(kw), replace=replace,
                                          sort_text=f"1{kw}"))  # fmt: skip
        if is_sbas(view):
            for w in ("do", "loop", "while", "wend", "until", "exit do", "else", "elseif",
                      "end if", "const"):  # fmt: skip
                out.append(api.CompletionItem(w, "keyword", "structured", replace=replace,
                                              sort_text=f"2{w}"))  # fmt: skip
            result = self.results.get(view.id)
            if result is not None and result.output is not None:
                for name in result.output.label_lines:
                    out.append(api.CompletionItem(name, "reference", "label", replace=replace,
                                                  sort_text=f"0{name}"))  # fmt: skip
        return out

    # -- renumbering ------------------------------------------------------------------------------
    def cmd_renumber(self, c: api.CommandContext, start: Any = None, step: Any = None) -> None:
        """Renumber the BASIC listing (start / step asked in a dialog, or the command's
        ``start`` / ``step`` arguments): one undoable edit."""
        view, window = c.view, c.window or self.ctx.window
        if view is None or window is None or not is_bas(view) or not self.is_basic(view):
            if window is not None:
                window.status_message(
                    "C64: open a numbered C64 BASIC file (.bas; a .sbas file has no numbers: "
                    "set c64_asm.basic_start / basic_step)", 6.0)  # fmt: skip
            return
        if _is_int(start) and _is_int(step):
            self.renumber(view, start, step)
            return
        dialog = window.web_dialog("web/renumber.html", title="Renumber BASIC", size=(360, 200),
                                   data={"start": 10, "step": 10})  # fmt: skip

        def chosen(result: Any) -> None:
            if not isinstance(result, dict):
                return
            first, by = result.get("start"), result.get("step")
            if _is_int(first) and _is_int(by):
                self.renumber(view, first, by)

        dialog.then(chosen)

    def renumber(self, view: api.View, start: int, step: int) -> None:
        window = self.ctx.window
        if not view.is_alive:
            return
        if not (0 <= start <= basic.MAX_LINE_NUMBER and 1 <= step <= 1000):
            if window is not None:
                window.status_message("C64: start 0-63999, step 1-1000")
            return
        if self.too_big(view, "Renumber BASIC"):
            return
        source = view.text()
        # the tab's change count and length: an edit while the worker runs drops the result
        before = (self.c64.edits.get(view.id, 0), view.length())

        def done(result: tuple[str, int] | str) -> None:
            if not view.is_alive:
                return
            if (self.c64.edits.get(view.id, 0), view.length()) != before:
                if window is not None:
                    window.status_message("C64: not renumbered: the file changed meanwhile")
                return
            if isinstance(result, str):
                if window is not None:
                    window.show_error(f"C64: not renumbered: {result}")
                return
            text, missing = result
            view.set_text(text)
            if window is not None:
                note = f"; {missing} target(s) point nowhere (left as they were)" if missing else ""
                window.status_message(f"C64: renumbered from {start} by {step}{note}", 6.0)

        def failed(exc: BaseException) -> None:
            if window is not None:
                window.show_error(f"C64: not renumbered: {exc}")

        self.ctx.run_async(lambda: basic.renumber(source, start, step), on_done=done,
                           on_error=failed)  # fmt: skip

    # -- building ---------------------------------------------------------------------------------
    def build(self, view: api.View, then: Any = None) -> None:
        """Tokenize the file into ``<output_dir>/<name>.prg`` (a structured file compiled
        first): the built-in tokenizer, or petcat with ``c64_asm.basic_tokenizer``."""
        from .main import resolve_output_folder

        window = self.ctx.window
        if view.path is None:
            if window is not None:
                window.status_message("C64: save the file first")
            return
        source = view.path
        text = view.text()
        structured = is_sbas(view)
        options = self.options()
        out_dirs = self.c64.output_dirs()
        tokenizer = str(self.c64.get("basic_tokenizer", "builtin")).lower()
        petcat = str(self.c64.get("petcat", "petcat")) if tokenizer == "petcat" else ""
        if view.is_dirty:
            self.ctx.commands.execute("file.save")
        rejected: list[tuple[str, Path]] = []

        def work() -> tuple[asm.Build | str, BasicInfo | None, list[basic.Problem]]:
            folder = resolve_output_folder(source, out_dirs, rejected)
            if isinstance(folder, str):
                return folder, None, []
            return build_basic(source, text, structured, options, folder, petcat)

        def done(result: tuple[asm.Build | str, BasicInfo | None, list[basic.Problem]]) -> None:
            build, info, problems = result
            for value, used in rejected:
                self.c64.report_output_dir(value, used)
            if problems and view.is_alive:
                self.show(view, Analysis(self.results[view.id].pieces if view.id in self.results
                                         else [], problems))  # fmt: skip
            if isinstance(build, str):
                if window is not None:
                    window.status_message(f"C64: build failed — {build}", 8.0)
                return
            assert info is not None
            self.builds[str(build.prg)] = info
            if window is not None:
                size = build.prg.stat().st_size if build.prg.exists() else 0
                how = "petcat" if petcat else "BASIC"
                window.status_message(f"C64: {build.prg.name} built ({size} bytes, {how})", 6.0)
            if then is not None:
                then(build)

        def failed(exc: BaseException) -> None:
            if window is not None:
                window.show_error(f"C64: build failed: {exc}")

        self.ctx.run_async(work, on_done=done, on_error=failed)

    def info_for(self, build: asm.Build) -> BasicInfo | None:
        return self.builds.get(str(build.prg))

    # -- debugging ---------------------------------------------------------------------------------
    def breakpoint_params(self, dbg: Any, info: BasicInfo) -> dict[str, Any]:
        """The breakpoints in the program's source file as BASIC line numbers, with their
        ids (the pane's hit counts) and hits to ignore; with ``errors`` the debugger also
        stops on a BASIC error (?SYNTAX ERROR …)."""
        from .debugger import breakpoint_id
        from .listing import norm_path

        path = norm_path(info.source)
        items: dict[int, dict[str, Any]] = {}
        for line in sorted(dbg.breakpoints.get(path, set())):
            number = info.number_for(line)
            if number is not None and number not in items:
                opt = dbg.options.get((path, line))
                items[number] = {"line": number, "id": breakpoint_id(path, line),
                                 "ignore": opt.ignore if opt else 0,
                                 "condition": opt.condition if opt else ""}  # fmt: skip
        return {"items": [items[n] for n in sorted(items)], "errors": True}

    def send_breakpoints(self, dbg: Any, info: BasicInfo) -> None:
        dbg.request("basic_breakpoints", self.breakpoint_params(dbg, info),
                    then=dbg.got_errors("b"))  # fmt: skip

    def step(self, dbg: Any, mode: str) -> None:
        if mode == "out":
            window = self.ctx.window
            if window is not None:
                window.status_message(
                    "C64: no step out in BASIC; F10 / F11 run to the next BASIC line", 6.0
                )
            return
        dbg.request("basic_step")

    def show_state(
        self,
        dbg: Any,
        session: Any,
        state: dict[str, Any],
        jam: bool,
        common: dict[str, Any] | None = None,
    ) -> None:
        """A stop in a BASIC program: the machine's state as for assembly, the line being
        run (CURLIN) shown in the source, and the program's variables. ``common``: what the
        debugger shows for every program (the memory window with its changed bytes, the
        cycles since the stop before, what stopped it), posted with it.

        The variables are a second request (``basic_memory``): it is sent only while the
        program is still stopped at this stop (a memory read would stop a running program),
        and its answer is dropped when the program went on meanwhile or a later stop's state
        came first (two quick F10 stops answer in any order)."""
        from . import disasm

        if dbg.session is not session or not session.stopped:
            return  # the program went on (F5 / F10) before this state arrived
        stop = session.stops
        self.state_seq += 1
        seq = self.state_seq

        def current() -> bool:
            return (dbg.session is session and session.stopped and session.stops == stop
                    and self.state_seq == seq)  # fmt: skip

        info: BasicInfo | None = session.basic
        regs = state.get("registers", {})
        pc = int(regs.get("PC", 0))
        code = state.get("code", {})
        rows = []
        try:
            raw = bytes.fromhex(str(code.get("bytes", "")))
        except ValueError:
            raw = b""
        for d in disasm.disassemble(raw, int(code.get("start", pc)), 16):
            rows.append({"address": d.address, "bytes": d.bytes.hex(" "), "text": d.text,
                         "line": None})  # fmt: skip
        mem = state.get("memory", {})
        memory = {"start": mem.get("start", dbg.memory_start), "bytes": mem.get("bytes", "")}
        error = ""
        if pc == 0xA437 and 0 < int(regs.get("X", 0)) < 0x80:
            error = error_text(int(regs.get("X", 0)))

        def decoded(result: tuple[int | None, list[dict[str, Any]]]) -> None:
            if not current():
                return
            line, variables = result
            where = None
            note = "BASIC: direct mode" if line is None else f"BASIC line {line}"
            if error:
                note = f"?{error} ERROR" + (f" IN {line}" if line is not None else "")
            src = info.lines.get(line) if info is not None and line is not None else None
            if info is not None and src is not None:
                where = {"file": info.source.name, "line": src}
            dbg.post({
                "kind": "state", "registers": regs, "code": rows, "jam": jam, "memory": memory,
                **(common or {}), "where": where, "variables": variables, "note": note,
            })  # fmt: skip
            if where is not None and info is not None:
                dbg.show_pc(info.source, where["line"])

        def got(answer: Any) -> None:
            if not current() or (isinstance(answer, dict) and answer.get("running")):
                return
            self.ctx.run_async(lambda: decode_variables(answer, info), on_done=decoded,
                               on_error=lambda _e: None)  # fmt: skip

        dbg.request("basic_memory", then=got)

    # -- opening a .prg -------------------------------------------------------------------------
    def cmd_open_prg(self, c: api.CommandContext) -> None:
        """Open a BASIC .prg as a listing in a new tab (detokenized, petcat's text form)."""
        window = c.window or self.ctx.window
        if window is None:
            return
        filters = [("C64 programs", "*.prg"), ("All files", "*")]
        pending = window.open_file_dialog(title="Open a BASIC .prg", filters=filters)

        def picked(path: Any) -> None:
            if not isinstance(path, Path):
                return

            def work() -> tuple[str, int]:
                if path.stat().st_size > MAX_PRG:
                    raise ValueError(f"{path.name} is over 64 KB")
                return basic.detokenize(path.read_bytes())

            def done(result: tuple[str, int]) -> None:
                text, load = result
                window.new_file(text, title=path.stem + ".bas")
                note = "" if load == basic.LOAD_ADDRESS else f" (loads at ${load:04X})"
                window.status_message(f"C64: {path.name} listed{note}; save it as a .bas", 6.0)

            def failed(e: BaseException) -> None:
                window.show_error(f"C64: {path.name}: {e}")

            self.ctx.run_async(work, on_done=done, on_error=failed)

        pending.then(picked, lambda e: window.show_error(f"C64: {e}"))


def build_basic(
    source: Path,
    text: str,
    structured: bool,
    options: dict[str, Any],
    folder: Path,
    petcat: str = "",
) -> tuple[asm.Build | str, BasicInfo | None, list[basic.Problem]]:
    """Tokenize (worker thread): the build, what the debugger needs, the problems."""
    info = BasicInfo(source)
    if structured:
        out = sbasic.compile_text(text, **options)
        problems = out.problems
        if not out.ok:
            first = next(p for p in problems if p.severity == "error")
            return f"line {first.line + 1}: {first.message}", None, problems
        listing = out.text
        for gl in out.lines:
            if gl.parts:
                info.lines[gl.number] = gl.parts[0][2] + 1
        for src, number in out.by_source.items():
            info.numbers[src + 1] = number
        for long, short in out.names.items():
            info.names[short] = long
    else:
        listing = text
        program = basic.analyse(text)
        problems = program.problems
        if not program.ok:
            first = next(p for p in problems if p.severity == "error")
            return f"line {first.line + 1}: {first.message}", None, problems
        for ln in program.lines:
            assert ln.number is not None
            info.lines.setdefault(ln.number, ln.index + 1)
            info.numbers[ln.index + 1] = ln.number
    prg = folder / (source.stem + ".prg")
    if asm.linked([prg]):
        return f"{prg} is a symbolic link: not written through (delete it)", None, problems
    folder.mkdir(parents=True, exist_ok=True)
    if petcat:
        error = run_petcat(petcat, listing, prg, info)
        if error:
            return error, None, problems
    else:
        data, program = basic.tokenize(listing)
        if data is None:
            first = next(p for p in program.problems if p.severity == "error")
            return f"BASIC line {first.line + 1}: {first.message}", None, problems
        prg.write_bytes(data)
    # no labels: the build writes none, and a .vs file found in the folder (a cloned repo's)
    # would be played to VICE as monitor commands
    return asm.Build("basic", [], prg, None, None, source), info, problems


def run_petcat(petcat: str, listing: str, prg: Path, info: BasicInfo) -> str:
    """Tokenize with petcat (``-w2``) from a temporary file; why it failed, or ""."""
    exe = asm.find_program(petcat)
    if exe is None:
        return f"petcat not found (setting c64_asm.petcat): {petcat}"
    with tempfile.TemporaryDirectory(prefix="c64-basic-") as tmp:
        src = Path(tmp) / "listing.bas"
        src.write_text(listing, encoding="latin-1", errors="replace")
        try:
            proc = subprocess.run([exe, "-w2", "-o", str(prg), "--", str(src)],
                                  capture_output=True, text=True, timeout=PETCAT_TIMEOUT,
                                  stdin=subprocess.DEVNULL, encoding="utf-8",
                                  errors="replace")  # fmt: skip
        except subprocess.TimeoutExpired:
            return f"petcat ran longer than {PETCAT_TIMEOUT:.0f} s"
        except OSError as e:
            return f"petcat: {e}"
    output = (proc.stdout + proc.stderr)[:4000]
    m = _PETCAT_ERROR.search(output)
    if m:
        number = int(m.group(1))
        where = info.lines.get(number)
        at = f"line {where}" if where else f"BASIC line {number}"
        return f"petcat: {at}: {m.group(2).strip()}"
    if proc.returncode != 0 or not prg.exists():
        return f"petcat failed: {output.strip()[-300:]}"
    return ""


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _keyword_before(line: basic.Line, col: int) -> int | None:
    """The keyword the number at ``col`` belongs to: POKE / SYS / WAIT (first argument) or
    PEEK( (its argument)."""
    before = [p for p in line.pieces if p.end <= col]
    for p in reversed(before):
        if p.kind == "op" and line.text[p.start : p.end] in "( ":
            continue
        return p.value if p.kind == "keyword" else None
    return None


def keyword_markdown(token: int, written: str) -> str:
    kw = basic.KEYWORDS[token - 0x80]
    shown = kw.upper()
    md = f"**{shown}** · token ${token:02X}"
    if written.lower() != kw:
        md += f" (written `{written}`)"
    desc = basic.DESCRIPTIONS.get(kw)
    if desc:
        md += f"\n\n{desc}"
    return md


def control_markdown(written: str, code: int) -> str:
    help_text = basic.CONTROL_HELP.get(code, "")
    md = f"**{written}** · PETSCII ${code:02X} ({code}), CHR$({code})"
    if help_text:
        md += f"\n\n{help_text.capitalize()}"
    if code >= 0x90 or code in (0x05, 0x1C, 0x1E, 0x1F):
        colour = {0x90: 0, 0x05: 1, 0x1C: 2, 0x9F: 3, 0x9C: 4, 0x1E: 5, 0x1F: 6, 0x9E: 7,
                  0x81: 8, 0x95: 9, 0x96: 10, 0x97: 11, 0x98: 12, 0x99: 13, 0x9A: 14,
                  0x9B: 15}.get(code)  # fmt: skip
        if colour is not None:
            md += f"\n\nText colour {colour}: {c64map.COLORS[colour]}"
    return md


def error_text(code: int) -> str:
    return ERRORS[code] if 0 < code < len(ERRORS) else f"error {code}"


def decode_variables(
    answer: Any, info: BasicInfo | None
) -> tuple[int | None, list[dict[str, Any]]]:
    """The answer of the backend's ``basic_memory`` as (the current line, the variables for
    the debug pane), with a structured program's own names (worker thread)."""
    if not isinstance(answer, dict):
        return None, []
    try:
        zp = bytes.fromhex(str(answer.get("zp", "")))
        mem = bytes.fromhex(str(answer.get("bytes", "")))
        start = int(answer.get("start", 0))
    except (TypeError, ValueError):
        return None, []
    if len(zp) < 16:
        return None, []

    def ptr(a: int) -> int:
        return zp[a - 0x2B] | zp[a - 0x2B + 1] << 8

    line = basicvars.current_line(zp[basicvars.CURLIN - 0x2B], zp[basicvars.CURLIN - 0x2B + 1])
    found = basicvars.decode_area(mem, start, ptr(basicvars.VARTAB), ptr(basicvars.ARYTAB),
                                  ptr(basicvars.STREND))  # fmt: skip
    out = []
    for v in found:
        name = v.name
        if info is not None and info.names:
            stem = name.split("(")[0].replace("FN ", "")
            suffix = stem[-1] if stem[-1:] in "$%" else ""
            short = (stem[:-1] if suffix else stem).lower()
            long = info.names.get(short)
            if long is not None and long != short:
                name = f"{long}{suffix} ({name})"
        out.append({"name": name, "address": v.address, "size": v.size, "bytes": "",
                    "value": v.value})  # fmt: skip
    return line, out


# -- the generated BASIC of a structured file ---------------------------------------------
class GeneratedView:
    """**C64: Show Generated BASIC**: the numbered listing a ``.sbas`` file compiles to, next
    to it (a preview provider); the caret's source line lights up its BASIC line, a click
    on a BASIC line goes to its source line."""

    def __init__(self, owner: BasicSupport) -> None:
        self.owner = owner
        self.ctx = owner.ctx
        self.provider: api.PreviewProvider | None = None
        self.sessions: dict[int, GeneratedSession] = {}

    def register(self) -> None:
        self.provider = self.ctx.preview_provider(
            "basic", title="BASIC", entry="web/basgen.html", globs=["*.sbas"], placement="side",
            mode="toggle", factory=self.factory, debounce_ms=300,
        )  # fmt: skip

    def factory(self, view: api.View, surface: api.WebSurface) -> GeneratedSession:
        old = self.sessions.pop(view.id, None)
        if old is not None:
            old.dispose()
        session = GeneratedSession(self, view, surface)
        self.sessions[view.id] = session
        return session

    def refresh(self, view: api.View) -> None:
        session = self.sessions.get(view.id)
        if session is not None:
            session.post()

    def cmd_show(self, c: api.CommandContext) -> None:
        """Show the numbered BASIC a structured file compiles to, next to it."""
        view, window = c.view, c.window or self.ctx.window
        if view is None or not is_sbas(view):
            if window is not None:
                window.status_message("C64: open a structured BASIC file (.sbas)", 6.0)
            return
        shown = self.provider is not None and self.provider.show(view, layout="split")
        if not shown and window is not None:
            window.status_message("C64: the generated BASIC cannot be shown in this tab", 6.0)


class GeneratedSession(api.PreviewSession):
    def __init__(self, owner: GeneratedView, view: api.View, surface: api.WebSurface) -> None:
        self.owner = owner
        self.view = view
        self.surface = surface
        self.last: dict[str, Any] | None = None
        surface.on_message(self.on_message)

    def post(self) -> None:
        result = self.owner.owner.results.get(self.view.id)
        out = result.output if result is not None else None
        if out is None and self.view.is_alive and self.owner.owner.too_big(self.view):
            # not analysed (and not rescheduled on every ready / shown): say why
            self.last = {"kind": "result", "rows": [], "cursor": None,
                         "name": self.view.path.name if self.view.path else "",
                         "errors": [f"the file is over {MAX_LIVE_CHARS // 1000} K characters: "
                                    "not compiled while typing (build it)"]}  # fmt: skip
            self.surface.post(self.last)
            return
        if out is None:
            self.owner.owner.schedule(self.view, delay=0.0)
            return
        rows = [[gl.number, gl.text, gl.parts[0][2] + 1 if gl.parts else None,
                 sorted({p[2] + 1 for p in gl.parts})] for gl in out.lines]  # fmt: skip
        errors = [f"line {p.line + 1}: {p.message}" for p in out.problems if p.severity == "error"]
        self.last = {"kind": "result", "rows": rows, "errors": errors[:20],
                     "name": self.view.path.name if self.view.path else "",
                     "cursor": self.caret_line()}  # fmt: skip
        self.surface.post(self.last)

    def caret_line(self) -> int | None:
        if not self.view.is_alive:
            return None
        sel = self.view.selections()
        return self.view.line_of(sel[0].b) + 1 if sel else None

    def text_changed(self, view: api.View) -> None:
        pass  # the analysis after typing posts the new listing (BasicSupport.schedule)

    def saved(self, view: api.View) -> None:
        pass

    def caret_moved(self, view: api.View, pos: int) -> None:
        self.surface.post({"kind": "cursor", "line": view.line_of(pos) + 1})

    def shown(self) -> None:
        self.post()

    def hidden(self) -> None:
        pass

    def dispose(self) -> None:
        if self.owner.sessions.get(self.view.id) is self:
            del self.owner.sessions[self.view.id]

    def on_message(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        view = self.view
        if kind == "ready":
            self.post()
        elif kind == "goto" and view.is_alive:
            line = msg.get("line")
            if (
                isinstance(line, int)
                and not isinstance(line, bool)
                and (1 <= line <= view.line_count())
            ):
                region = view.line_region(line - 1)
                text = view.substr(region)
                at = region.a + len(text) - len(text.lstrip())
                view.activate()
                view.set_selections([api.Region(at, at)])
                view.scroll_to_line(line - 1, at="center")
