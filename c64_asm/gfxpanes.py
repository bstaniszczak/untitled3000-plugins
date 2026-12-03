"""The charset and screen editors' editor side: **C64: Edit Charset at Caret**, **C64: Edit
Screen at Caret**, **C64: Insert New Charset / Screen** and the two panes (``web/charset.*``,
``web/screen.*``).

A command reads the data block at the caret (:mod:`gfx`: the run of byte lines or the C
array there, from a slice of the text around the caret — bounded work, so on the GUI
thread) and sends it to its pane; the pane's **Into code** writes it back into the same
block as one undo step (the block's old text must still be there, else a new block goes in
at the caret). The ROM character set is read from VICE's install in a worker, from the
emulator the user settings name (``c64_asm.vice``, user layer only, found on PATH): once
when found, again when that setting changes (also while a read is running) or when a pane
asks after a read found none; without it the editors offer a blank set. Every message from
a page is checked (kinds, lengths, ranges) before anything is written.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from untitled3000 import api

from . import assemblers as asm
from . import gfx
from .csupport import is_c

if TYPE_CHECKING:
    from .main import C64

CHARSET_PANE = "charset"
SCREEN_PANE = "screen"


@dataclass
class Target:
    """Where a pane's data came from: the tab, the block and the block's text then."""

    view_id: int
    found: gfx.Found
    text: str


class Graphics:
    def __init__(self, c64: C64) -> None:
        self.c64 = c64
        self.ctx = c64.ctx
        self.charset_pane = self.ctx.web_pane(CHARSET_PANE)
        self.charset_pane.on_message(self.from_charset_pane)
        self.screen_pane = self.ctx.web_pane(SCREEN_PANE)
        self.screen_pane.on_message(self.from_screen_pane)
        self.targets: dict[str, Target | None] = {"charset": None, "screen": None}
        self.last_view: int | None = None  # the source tab the panes write into
        # the ROM sets: None (not read yet), (upper, lower), or why there are none
        self.rom: tuple[list[int], list[int]] | str | None = None
        self.rom_waiting: list[Any] = []  # callbacks for the ROM being read
        self.rom_read_for: int | None = None  # the generation being read, None: no read
        self.rom_generation = 0  # one up for each c64_asm.vice change: older reads are dropped
        self.edited: list[int] | None = None  # the charset pane's set, for the screen pane

    def register(self) -> None:
        for cid, fn in {
            "edit_charset": self.cmd_edit_charset,
            "edit_screen": self.cmd_edit_screen,
            "insert_gfx": self.cmd_insert,
        }.items():
            self.ctx.commands.register(f"c64_asm.{cid}", fn)
        self.ctx.events.on("settings_changed", self.on_settings)

    def on_settings(self, e: api.Event) -> None:
        if "c64_asm.vice" in e.keys:
            # another emulator: read its ROM again (a read in flight is for the old one, its
            # answer is dropped and the read starts over)
            self.rom_generation += 1
            self.rom = None
            self.with_rom(self.post_rom)

    # -- the source tab ---------------------------------------------------------------------
    def window(self) -> api.Window | None:
        return self.ctx.window

    def say(self, text: str, timeout: float = 6.0) -> None:
        window = self.window()
        if window is not None:
            window.status_message(f"C64: {text}", timeout)

    def source_view(self) -> api.View | None:
        window = self.window()
        views = window.views() if window is not None else []
        view = next((v for v in views if v.id == self.last_view and v.is_alive), None)
        if view is None and window is not None:
            active = window.active_view()
            if active is not None and self.c64.is_source(active):
                view = active
        return view

    def dialect(self, view: api.View, near: str) -> str:
        """The file's dialect: C, the assembler of the settings or the file's markers, else
        a guess from the data directives in ``near`` (the text around the caret). Writing
        back keeps each block's own directive and number format whatever this says."""
        if is_c(view):
            return "c"
        kind = self.c64.kind_of(view)
        return kind if kind in gfx.DIALECTS else gfx.guess_dialect(near)

    @staticmethod
    def eol(view: api.View) -> str:
        head = view.substr(api.Region(0, min(view.length(), 8192)))
        return "\r\n" if "\r\n" in head else "\n"

    def find(self, view: api.View, what: str, pos: int) -> gfx.Found | None:
        """The charset / screen block at ``pos`` (bounded: the text within
        :data:`gfx.WINDOW` of it, a run of at most :data:`gfx.MAX_LINES` lines a side)."""
        a = max(0, pos - gfx.WINDOW)
        text = view.substr(api.Region(a, min(view.length(), pos + gfx.WINDOW)))
        dialect = self.dialect(view, text)
        hit = (
            gfx.find_c(text, pos - a, a)
            if dialect == "c"
            else gfx.find_asm(text, pos - a, dialect, a)
        )
        if hit is None:
            return None
        segments, index = hit
        if what == "charset":
            return gfx.pick_charset(segments, index, dialect)
        return gfx.pick_screen(segments, index, dialect)

    def caret(self, view: api.View) -> int:
        sel = view.selections()
        return sel[0].b if sel else 0

    # -- commands ---------------------------------------------------------------------------
    def cmd_edit_charset(self, c: api.CommandContext) -> None:
        """Open the charset editor with the character set at the caret (byte lines or a C
        array of 8 to 2048 bytes)."""
        self.edit_at_caret(c, "charset")

    def cmd_edit_screen(self, c: api.CommandContext) -> None:
        """Open the screen editor with the screen at the caret (1000 screen codes, then 1000
        colours, the border and the background colour)."""
        self.edit_at_caret(c, "screen")

    def pane(self, what: str) -> api.WebSurface:
        return self.charset_pane if what == "charset" else self.screen_pane

    def edit_at_caret(self, c: api.CommandContext, what: str) -> None:
        self.pane(what).focus()
        self.with_rom(self.post_rom)
        view = c.view
        if view is None or not self.c64.is_source(view):
            self.say("open a 6502 assembly or C file")
            return
        self.last_view = view.id
        if not self.load(view, what, self.caret(view)):
            self.say(
                "no character set at the caret (8 to 2048 bytes in !byte / .byte lines or a C "
                "array); Into code writes a new one there"
                if what == "charset"
                else "no screen at the caret (1000 screen codes, then 1000 colours, in !byte / "
                ".byte lines or C arrays); Into code writes a new one there",
                8.0,
            )

    def load(self, view: api.View, what: str, pos: int) -> bool:
        """Read the block at ``pos`` and send it to its pane; False when there is none."""
        found = self.find(view, what, pos)
        if found is None:
            self.targets[what] = None
            return False
        text = view.substr(api.Region(found.start, found.end))
        self.targets[what] = Target(view.id, found, text)
        name = view.path.name if view.path is not None else "untitled"
        label = f"{name}, line {view.line_of(found.start) + 1}"
        if what == "charset":
            count = len(found.segments[0].values) // gfx.CHAR_BYTES
            self.charset_pane.post({"kind": "charset", "bytes": gfx.charset_of(found.values),
                                    "count": count, "label": label})  # fmt: skip
        else:
            s = gfx.screen_of(found.values)
            self.screen_pane.post({"kind": "screen", "chars": s.chars, "colors": s.colors,
                                   "border": s.border, "background": s.background,
                                   "label": label})  # fmt: skip
        return True

    def cmd_insert(self, c: api.CommandContext) -> None:
        """Insert a new character set (blank or the ROM's) or screen at the caret, in the
        file's assembler syntax or as C arrays, and open its editor."""
        view = c.view
        window = c.window or self.window()
        if view is None or window is None or not self.c64.is_source(view):
            self.say("open a 6502 assembly or C file")
            return
        choices = [
            api.QuickItem("Charset: blank", "256 empty characters", "blank"),
            api.QuickItem("Charset: the ROM's upper case / graphics set", "from VICE", "upper"),
            api.QuickItem("Charset: the ROM's lower / upper case set", "from VICE", "lower"),
            api.QuickItem("Screen", "40 x 25 spaces, light blue on blue", "screen"),
        ]
        window.quick_panel(choices, lambda item: self.insert(view, str(item.payload)),
                           placeholder="Insert at the caret")  # fmt: skip

    def insert(self, view: api.View, choice: str) -> None:
        if choice in ("upper", "lower"):

            def then() -> None:
                if isinstance(self.rom, tuple):
                    self.insert_block(view, "charset", self.rom[0 if choice == "upper" else 1])
                else:
                    self.say(f"{self.rom}; inserted a blank set", 8.0)
                    self.insert_block(view, "charset", [0] * gfx.CHARSET_BYTES)

            self.with_rom(then)
        elif choice == "screen":
            self.insert_block(view, "screen", None)
        else:
            self.insert_block(view, "charset", [0] * gfx.CHARSET_BYTES)

    def insert_block(self, view: api.View, what: str, data: list[int] | None,
                     screen: gfx.Screen | None = None) -> None:  # fmt: skip
        """Insert a new block above the caret's line, then edit it in its pane."""
        if not view.is_alive:
            return
        eol = self.eol(view)
        pos = self.caret(view)
        at = view.line_region(view.line_of(pos)).a
        near = view.substr(api.Region(max(0, at - gfx.WINDOW), min(view.length(), at + gfx.WINDOW)))
        dialect = self.dialect(view, near)
        if what == "charset":
            text = gfx.new_charset(dialect, data or [0] * gfx.CHARSET_BYTES,
                                   gfx.unique_name(near, "charset"), eol)  # fmt: skip
        else:
            text = gfx.new_screen(dialect, screen or gfx.blank_screen(),
                                  gfx.unique_name(near, "screen"), eol)  # fmt: skip
        with view.edit():
            view.insert(at, text)
        self.last_view = view.id
        inside = at + len(eol.join(text.split(eol)[:2])) + len(eol)  # the third line
        self.pane(what).focus()
        self.load(view, what, inside)

    # -- the ROM ----------------------------------------------------------------------------
    def with_rom(self, then: Any) -> None:
        """Call ``then()`` once the ROM sets are known: read in a worker the first time, and
        again when the last read found none (VICE may have been installed since)."""
        if isinstance(self.rom, tuple):
            then()
            return
        if then not in self.rom_waiting:
            self.rom_waiting.append(then)
        if self.rom_read_for is None:
            self.read_rom()

    def read_rom(self) -> None:
        generation = self.rom_generation
        self.rom_read_for = generation
        vice = str(self.c64.get("vice", "x64sc"))  # user settings only

        def work() -> tuple[list[int], list[int]] | str:
            exe = asm.find_program(vice)
            if exe is None:
                return f"VICE ({vice}, setting c64_asm.vice) not found: no ROM character set"
            path = gfx.find_chargen(exe)
            if path is None:
                return "VICE's character ROM (C64/chargen) not found next to the emulator"
            sets = gfx.read_chargen(path)
            return sets if sets is not None else f"{path} could not be read"

        def done(result: tuple[list[int], list[int]] | str) -> None:
            self.rom_read_for = None
            if generation != self.rom_generation:
                self.read_rom()  # c64_asm.vice changed meanwhile: read the new one's
                return
            self.rom = result
            waiting, self.rom_waiting = self.rom_waiting, []
            for fn in waiting:
                fn()

        def failed(exc: BaseException) -> None:
            done(f"the ROM character set could not be read: {exc}")

        self.ctx.run_async(work, on_done=done, on_error=failed)

    def post_rom(self) -> None:
        if isinstance(self.rom, tuple):
            msg: dict[str, Any] = {"kind": "rom", "upper": self.rom[0], "lower": self.rom[1]}
        else:
            msg = {"kind": "rom", "error": str(self.rom)}
        self.charset_pane.post(msg)
        self.screen_pane.post(msg)

    # -- the pages --------------------------------------------------------------------------
    def from_charset_pane(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        if kind == "ready":
            self.with_rom(self.post_rom)
        elif kind == "load":
            view = self.source_view()
            if view is None or not self.load(view, "charset", self.caret(view)):
                self.say("no character set at the caret")
        elif kind == "current":
            data = gfx.byte_list(msg.get("bytes"), gfx.CHARSET_BYTES)
            if data is not None:
                self.edited = data
                self.screen_pane.post({"kind": "charset", "bytes": data})
        elif kind == "insert":
            data = gfx.byte_list(msg.get("bytes"), gfx.CHARSET_BYTES)
            if data is not None:
                self.write("charset", data, None)

    def from_screen_pane(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        if kind == "ready":
            self.with_rom(self.post_rom)
            if self.edited is not None:
                self.screen_pane.post({"kind": "charset", "bytes": self.edited})
        elif kind == "load":
            view = self.source_view()
            if view is None or not self.load(view, "screen", self.caret(view)):
                self.say("no screen at the caret")
        elif kind == "insert":
            chars = gfx.byte_list(msg.get("chars"), gfx.CELLS)
            colors = gfx.byte_list(msg.get("colors"), gfx.CELLS, 15)
            border = gfx.small_int(msg.get("border"), 0, 15)
            background = gfx.small_int(msg.get("background"), 0, 15)
            if chars is None or colors is None or border is None or background is None:
                return
            self.write("screen", None, gfx.Screen(chars, colors, border, background))

    def write(self, what: str, data: list[int] | None, screen: gfx.Screen | None) -> None:
        """Write the pane's data back into its block (one undo step), or as a new block at
        the caret when the block is gone or was never read."""
        view = self.source_view()
        if view is None:
            self.say("open a 6502 assembly or C file first")
            return
        target = self.targets.get(what)
        found = self.located(view, target)
        if found is None:
            if target is not None:
                self.say("the block changed in the file since it was read: written as a new "
                         "block at the caret", 8.0)  # fmt: skip
            self.insert_block(view, what, data, screen)
            view.activate()
            return
        eol = self.eol(view)
        note = ""
        if what == "charset" and data is not None:
            edits, _count = gfx.charset_edits(found, data, eol)
        elif screen is not None:
            edits, note = gfx.screen_edits(found, screen, eol)
        else:
            return
        with view.edit():
            for a, b, text in sorted(edits, reverse=True):
                view.replace(api.Region(a, b), text)
        if note:
            self.say(note, 8.0)
        self.retarget(view, what, edits)
        view.activate()

    def located(self, view: api.View, target: Target | None) -> gfx.Found | None:
        """The block ``target`` read, where it is now: at the same place, or moved by edits
        (its text found again in the file: the occurrence nearest to where it was, so of two
        identical blocks the one that was read), else None."""
        if target is None or target.view_id != view.id:
            return None
        found = target.found
        if view.substr(api.Region(found.start, found.end)) == target.text:
            return found
        if view.length() > 8 * gfx.WINDOW:
            return None
        text = view.text()
        at = -1
        hit = text.find(target.text)
        while hit >= 0:
            if at < 0 or abs(hit - found.start) < abs(at - found.start):
                at = hit
            elif hit > found.start:
                break  # further away from here on
            hit = text.find(target.text, hit + 1)
        if at < 0:
            return None
        shift = at - found.start
        segments = tuple(
            gfx.Segment(s.start + shift, s.end + shift, s.values, s.indent, s.declared, s.layout)
            for s in found.segments
        )
        return gfx.Found(segments, found.dialect)

    def retarget(self, view: api.View, what: str, edits: list[tuple[int, int, str]]) -> None:
        """After writing: the pane's block is the new text (read again from it)."""
        first = min(a for a, _, _ in edits)
        found = self.find(view, what, first + 1)
        self.targets[what] = (
            Target(view.id, found, view.substr(api.Region(found.start, found.end)))
            if found is not None
            else None
        )
