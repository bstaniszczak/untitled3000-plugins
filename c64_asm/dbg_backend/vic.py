"""The C64's screen as the VIC-II shows it, from memory: the registers ($D000-$D02E) and
CIA 2's port A ($DD00, the VIC bank) decoded into readable fields, and the picture drawn
into palette indices — text (standard, multicolour, extended background colour) and
bitmap (hires, multicolour) modes, the X / Y scroll, 24 rows / 38 columns, the border,
sprites (hires and multicolour, expanded, behind the foreground when their priority bit
is set). Not a raster emulation: one picture of memory as it is now (raster splits and
mid-frame changes do not show).

The VIC sees 16 K of RAM (``bank * $4000``) with the character ROM at $1000-$1FFF of banks
0 and 2. :func:`snapshot` reads what it needs through a ``read(bank, address, length)``
callback (``"ram"``, ``"rom"`` or ``"io"``: VICE's memory banks) — at most a few K per
picture — and :func:`render` draws a fixed :data:`WIDTH` x :data:`HEIGHT` image. Python
3.10+, standard library only (it runs in the debugger backend).
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

WIDTH, HEIGHT = 384, 272  # the picture: 320 x 200 with a border around it
LEFT, TOP = 32, 36  # where the 320 x 200 display window starts in it
COLUMNS, ROWS = 40, 25

COLOR_NAMES = (
    "black", "white", "red", "cyan", "purple", "green", "blue", "yellow",
    "orange", "brown", "light red", "dark grey", "grey", "light green", "light blue",
    "light grey",
)  # fmt: skip
# VICE's "pepto" PAL palette
PALETTE = (
    "#000000", "#ffffff", "#68372b", "#70a4b2", "#6f3d86", "#588d43", "#352879", "#b8c76f",
    "#6f4f25", "#433900", "#9a6759", "#444444", "#6c6c6c", "#9ad284", "#6c5eb5", "#959595",
)  # fmt: skip

Read = Callable[[str, int, int], bytes]

# a byte as 8 pixels (0 / 1), and as 4 double-wide pixel pairs (0 … 3)
_HIRES = [bytes((b >> (7 - i)) & 1 for i in range(8)) for b in range(256)]
_MULTI = [bytes((b >> (6 - 2 * (i // 2))) & 3 for i in range(8)) for b in range(256)]


@functools.lru_cache(maxsize=4096)
def _table(*colors: int) -> bytes:
    """A ``bytes.translate`` table: pixel value i → colour ``colors[i]``."""
    t = bytearray(256)
    for i, c in enumerate(colors):
        t[i] = c & 15
    return bytes(t)


@dataclass
class Snapshot:
    """What the VIC uses, read from memory. ``regs``: $D000-$D02E; ``screen``: the 1 K of
    the video matrix (the sprite pointers are its last 8 bytes); ``color``: colour RAM
    (1000); ``glyphs``: the character set (2 K) or the bitmap (8000); ``sprites``: the 63
    bytes of each enabled sprite."""

    regs: bytes
    dd00: int
    screen: bytes = b""
    color: bytes = b""
    glyphs: bytes = b""
    sprites: dict[int, bytes] = field(default_factory=dict)

    def reg(self, address: int) -> int:
        i = address - 0xD000
        return self.regs[i] if 0 <= i < len(self.regs) else 0

    @property
    def bank(self) -> int:
        return 3 - (self.dd00 & 3)

    @property
    def base(self) -> int:
        return self.bank * 0x4000

    @property
    def screen_offset(self) -> int:
        return (self.reg(0xD018) >> 4) * 0x400

    @property
    def glyph_offset(self) -> int:
        if self.reg(0xD011) & 0x20:  # bitmap: $0000 or $2000
            return (self.reg(0xD018) & 0x08) * 0x400
        return (self.reg(0xD018) & 0x0E) * 0x400

    def rom_charset(self) -> bool:
        return self.bank in (0, 2) and 0x1000 <= self.glyph_offset < 0x2000

    @property
    def mode(self) -> str:
        ecm = self.reg(0xD011) & 0x40
        bmm = self.reg(0xD011) & 0x20
        mcm = self.reg(0xD016) & 0x10
        if ecm:
            return "extended colour text" if not (bmm or mcm) else "invalid (black)"
        if bmm:
            return "multicolour bitmap" if mcm else "hires bitmap"
        return "multicolour text" if mcm else "standard text"


def vic_read(read: Read, bank: int, offset: int, length: int) -> bytes:
    """``length`` bytes at ``offset`` of the VIC's 16 K, the character ROM in place."""
    out = bytearray()
    base = bank * 0x4000
    while length > 0:
        offset &= 0x3FFF
        chunk = min(length, 0x1000 - (offset & 0x0FFF), 0x4000 - offset)
        if bank in (0, 2) and 0x1000 <= offset < 0x2000:
            out += read("rom", 0xD000 + (offset - 0x1000), chunk)
        else:
            out += read("ram", base + offset, chunk)
        offset += chunk
        length -= chunk
    return bytes(out)


def snapshot(read: Read) -> Snapshot:
    regs = read("io", 0xD000, 0x2F)
    dd00 = read("io", 0xDD00, 1)
    snap = Snapshot(regs.ljust(0x2F, b"\0"), dd00[0] if dd00 else 0x03)
    bank = snap.bank
    snap.screen = vic_read(read, bank, snap.screen_offset, 0x400)
    snap.color = read("io", 0xD800, 1000)
    size = 8000 if snap.reg(0xD011) & 0x20 else 0x800
    snap.glyphs = vic_read(read, bank, snap.glyph_offset, size)
    enabled = snap.reg(0xD015)
    for n in range(8):
        if enabled & (1 << n):
            pointer = snap.screen[0x3F8 + n] if len(snap.screen) >= 0x400 else 0
            snap.sprites[n] = vic_read(read, bank, pointer * 64, 63)
    return snap


def render(snap: Snapshot) -> tuple[bytearray, bytearray]:
    """The picture (palette indices, :data:`WIDTH` x :data:`HEIGHT`) and its foreground mask
    of the display window (320 x 200: 1 where a sprite with priority goes behind)."""
    border = snap.reg(0xD020) & 15
    pic = bytearray([border]) * (WIDTH * HEIGHT)
    d011, d016 = snap.reg(0xD011), snap.reg(0xD016)
    fg = bytearray(320 * 200)
    if not d011 & 0x10:  # the display is off: border colour everywhere
        return pic, fg
    content = bytearray(320 * 200)
    _draw(snap, content, fg)
    bg0 = snap.reg(0xD021) & 15
    xs, ys = d016 & 7, (d011 & 7) - 3
    top, bottom = (0, 200) if d011 & 0x08 else (4, 196)
    left, right = (0, 320) if d016 & 0x08 else (7, 311)
    shifted = bytearray(320 * 200)
    for y in range(200):
        sy = y - ys
        row = y * 320
        line = bytearray([bg0]) * 320
        if 0 <= sy < 200:
            src = content[sy * 320 : sy * 320 + 320 - xs]
            line[xs:] = src
            fgl = fg[sy * 320 : sy * 320 + 320 - xs]
            shifted[row + xs : row + 320] = fgl
        if top <= y < bottom:
            at = (TOP + y) * WIDTH + LEFT
            pic[at + left : at + right] = line[left:right]
    _sprites(snap, pic, shifted)
    return pic, shifted


def _draw(snap: Snapshot, out: bytearray, fg: bytearray) -> None:
    mode = snap.mode
    screen = snap.screen.ljust(1000, b"\0")
    color = snap.color.ljust(1000, b"\0")
    glyphs = snap.glyphs
    bg = [snap.reg(0xD021 + i) & 15 for i in range(4)]
    if mode.startswith("invalid"):
        return
    bitmap = "bitmap" in mode
    glyphs = glyphs.ljust(8000 if bitmap else 0x800, b"\0")
    for cell in range(1000):
        cx, cy = cell % COLUMNS, cell // COLUMNS
        code, col = screen[cell], color[cell] & 15
        multi = False
        if mode == "standard text":
            data = glyphs[code * 8 : code * 8 + 8]
            table = _table(bg[0], col)
        elif mode == "extended colour text":
            data = glyphs[(code & 63) * 8 : (code & 63) * 8 + 8]
            table = _table(bg[code >> 6], col)
        elif mode == "multicolour text":
            data = glyphs[code * 8 : code * 8 + 8]
            multi = bool(col & 8)
            table = _table(bg[0], bg[1], bg[2], col & 7) if multi else _table(bg[0], col & 7)
        elif mode == "hires bitmap":
            data = glyphs[cell * 8 : cell * 8 + 8]
            table = _table(code & 15, code >> 4)
        else:  # multicolour bitmap
            data = glyphs[cell * 8 : cell * 8 + 8]
            multi = True
            table = _table(bg[0], code >> 4, code & 15, col)
        expand = _MULTI if multi else _HIRES
        for r, byte in enumerate(data):
            px = expand[byte]
            at = (cy * 8 + r) * 320 + cx * 8
            out[at : at + 8] = px.translate(table)
            # the foreground: set bits of hires, pairs 10 and 11 of multicolour
            fg[at : at + 8] = px.translate(_FG_MULTI if multi else _FG_HIRES)


_FG_HIRES = _table(0, 1)
_FG_MULTI = _table(0, 0, 1, 1)


def sprite_info(snap: Snapshot) -> list[dict[str, Any]]:
    out = []
    high = snap.reg(0xD010)
    for n in range(8):
        bit = 1 << n
        pointer = snap.screen[0x3F8 + n] if len(snap.screen) >= 0x400 else 0
        out.append(
            {
                "n": n,
                "enabled": bool(snap.reg(0xD015) & bit),
                "x": snap.reg(0xD000 + 2 * n) | (0x100 if high & bit else 0),
                "y": snap.reg(0xD001 + 2 * n),
                "color": snap.reg(0xD027 + n) & 15,
                "multicolor": bool(snap.reg(0xD01C) & bit),
                "expand_x": bool(snap.reg(0xD01D) & bit),
                "expand_y": bool(snap.reg(0xD017) & bit),
                "behind": bool(snap.reg(0xD01B) & bit),
                "pointer": pointer,
                "address": snap.base + pointer * 64,
            }
        )
    return out


def _sprites(snap: Snapshot, pic: bytearray, fg: bytearray) -> None:
    mc0, mc1 = snap.reg(0xD025) & 15, snap.reg(0xD026) & 15
    for s in reversed(sprite_info(snap)):  # sprite 0 in front
        data = snap.sprites.get(s["n"])
        if not s["enabled"] or not data:
            continue
        data = data.ljust(63, b"\0")
        wx = 2 if s["expand_x"] else 1
        wy = 2 if s["expand_y"] else 1
        x0 = LEFT + s["x"] - 24
        y0 = TOP + s["y"] - 50
        colors = (None, mc0, s["color"], mc1) if s["multicolor"] else (None, s["color"])
        for row in range(21):
            bits: list[int] = []
            for byte in data[row * 3 : row * 3 + 3]:
                bits += (_MULTI if s["multicolor"] else _HIRES)[byte]
            for dy in range(wy):
                y = y0 + row * wy + dy
                if not 0 <= y < HEIGHT:
                    continue
                for i, v in enumerate(bits):
                    c = colors[v]
                    if c is None:
                        continue
                    for dx in range(wx):
                        x = x0 + i * wx + dx
                        if not 0 <= x < WIDTH:
                            continue
                        if s["behind"]:
                            fx, fy = x - LEFT, y - TOP
                            if 0 <= fx < 320 and 0 <= fy < 200 and fg[fy * 320 + fx]:
                                continue
                        pic[y * WIDTH + x] = c


def describe(snap: Snapshot, registers: dict[str, int] | None = None) -> list[list[str]]:
    """The VIC's state as rows of ``[field, value]`` for the debug pane."""
    d011, d016, d018 = snap.reg(0xD011), snap.reg(0xD016), snap.reg(0xD018)
    d019, d01a = snap.reg(0xD019), snap.reg(0xD01A)

    def on(bit: int) -> str:
        return "on" if bit else "off"

    def name(c: int) -> str:
        return f"{c & 15} {COLOR_NAMES[c & 15]}"

    def irqs(v: int) -> str:
        names = [n for b, n in ((1, "raster"), (2, "sprite-bg"), (4, "sprite-sprite"),
                                (8, "light pen")) if v & b]  # fmt: skip
        return ", ".join(names) or "none"

    glyphs = snap.base + snap.glyph_offset
    if snap.reg(0xD011) & 0x20:
        where = f"bitmap ${glyphs:04X}"
    elif snap.rom_charset():
        where = f"charset ${glyphs:04X} (character ROM)"
    else:
        where = f"charset ${glyphs:04X} (RAM)"
    rows = [
        ["Mode", snap.mode],
        ["Bank ($DD00)", f"{snap.bank}: ${snap.base:04X}-${snap.base + 0x3FFF:04X}"],
        ["Screen ($D018)", f"${snap.base + snap.screen_offset:04X}, {where}"],
        ["$D011", f"${d011:02X}: Y scroll {d011 & 7}, {25 if d011 & 8 else 24} rows, "
                  f"display {on(d011 & 0x10)}, bitmap {on(d011 & 0x20)}, "
                  f"ECM {on(d011 & 0x40)}, raster bit 8 {d011 >> 7}"],
        ["$D016", f"${d016:02X}: X scroll {d016 & 7}, {40 if d016 & 8 else 38} columns, "
                  f"multicolour {on(d016 & 0x10)}"],
        ["$D018", f"${d018:02X}: screen +${snap.screen_offset:04X}, "
                  f"{'bitmap' if d011 & 0x20 else 'charset'} +${snap.glyph_offset:04X}"],
        ["$D01A / $D019", f"IRQ on: {irqs(d01a)}; pending: {irqs(d019)}"],
        ["Border / background", f"{name(snap.reg(0xD020))} / {name(snap.reg(0xD021))}"],
        ["Background 1-3", ", ".join(name(snap.reg(0xD022 + i)) for i in range(3))],
        ["Sprite multicolour", f"{name(snap.reg(0xD025))}, {name(snap.reg(0xD026))}"],
    ]  # fmt: skip
    if registers and "LIN" in registers:
        rows.append(["Raster", f"line {registers.get('LIN')}, cycle {registers.get('CYC', 0)}"])
    return rows
