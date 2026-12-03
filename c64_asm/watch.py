"""Watchpoints and breakpoint options of the C64 debugger, the editor's side: what the user
types for a watchpoint (``$D020``, ``$0400-$07E7``, ``53280``, a label ``border``, ``label+2``,
a C global), the program's symbols (VICE labels files: ``al C:080d .start``; ld65's
variables), and which instruction a watchpoint stopped after and whether it read or wrote.

No regular expressions: every parser walks its input once, lengths capped.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import disasm
from . import opcodes as op

MAX_EXPR = 64
MAX_LABELS_FILE = 4 * 1024 * 1024
MAX_SYMBOLS = 100_000
MAX_RANGE = 0x10000

READ, WRITE, EXEC = 0x01, 0x02, 0x04
OPS = {"r": READ, "w": WRITE, "x": EXEC}

# instructions that write memory, read and write it (read-modify-write), or neither
WRITES = {"STA", "STX", "STY"}
RMW = {"INC", "DEC", "ASL", "LSR", "ROL", "ROR"}
NO_DATA = {"JMP", "JSR", "RTS", "RTI", "BRK"}


@dataclass
class Watch:
    """A watchpoint: what the user typed (``expr``), the access mask (:data:`OPS`), its
    resolved range (None: a label not known yet) and options."""

    id: int
    expr: str
    ops: int
    start: int | None = None
    end: int | None = None
    condition: str = ""
    ignore: int = 0
    enabled: bool = True
    error: str = ""

    @property
    def key(self) -> str:
        return f"w{self.id}"

    def range_text(self) -> str:
        if self.start is None or self.end is None:
            return "?"
        if self.start == self.end:
            return f"${self.start:04X}"
        return f"${self.start:04X}-${self.end:04X}"


@dataclass
class BreakOptions:
    """A breakpoint's condition (VICE's grammar) and hits to ignore."""

    condition: str = ""
    ignore: int = 0

    def __bool__(self) -> bool:
        return bool(self.condition or self.ignore)


def ops_from_text(text: str) -> int:
    """``"w"``, ``"rw"``, ``"x"`` … → the mask; ValueError for anything else."""
    if not text or len(text) > 3 or any(ch not in OPS for ch in text):
        raise ValueError("access: r (read), w (write), x (execute) or a mix")
    mask = 0
    for ch in text:
        mask |= OPS[ch]
    return mask


def ops_text(mask: int) -> str:
    return "".join(ch.upper() for ch, bit in OPS.items() if mask & bit)


_VERSIONS = itertools.count(1)


class Names(dict[str, int]):
    """A dict with a :attr:`version` that changes with every change of it (unique among all
    such dicts), so an index built from its keys knows when it is stale: also when a name
    is replaced by another (the size unchanged)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.version = next(_VERSIONS)

    def _changed(self) -> None:
        self.version = next(_VERSIONS)

    def __setitem__(self, key: str, value: int) -> None:
        super().__setitem__(key, value)
        self._changed()

    def __delitem__(self, key: str) -> None:
        super().__delitem__(key)
        self._changed()

    def __ior__(self, other: Any) -> Names:  # pyright: ignore[reportIncompatibleMethodOverride]
        super().__ior__(other)
        self._changed()
        return self

    def setdefault(self, key: str, default: int) -> int:  # pyright: ignore[reportIncompatibleMethodOverride]
        if key not in self:
            self._changed()
        return super().setdefault(key, default)

    def update(self, *args: Any, **kwargs: Any) -> None:
        super().update(*args, **kwargs)
        self._changed()

    def pop(self, *args: Any) -> Any:
        self._changed()
        return super().pop(*args)

    def popitem(self) -> tuple[str, int]:
        self._changed()
        return super().popitem()

    def clear(self) -> None:
        super().clear()
        self._changed()


@dataclass
class Symbols:
    """Names to addresses (labels; a C variable also has a size)."""

    addresses: dict[str, int] = field(default_factory=Names)
    sizes: dict[str, int] = field(default_factory=dict)
    start: int | None = None  # the program's SYS address (:func:`sys_address`)
    # the folded names (lower case, no leading ``.`` / ``_``) → the first such key; built at
    # the first loose lookup, again only when :attr:`addresses` changed since (its version)
    _folded: dict[str, str] = field(default_factory=dict, init=False, repr=False, compare=False)
    _folded_for: int = field(default=0, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.addresses, Names):
            self.addresses = Names(self.addresses)

    def find(self, name: str) -> tuple[int, int] | None:
        """``name``'s address and size: exact, then without a leading ``.`` / ``_`` and
        ignoring case (``border`` finds ``.BORDER``, ``counter`` finds ``_counter``)."""
        for key in (name, "." + name, "_" + name):
            if key in self.addresses:
                return self.addresses[key], self.sizes.get(key, 1)
        key = self.folded().get(name.lower().lstrip("._"))
        if key is None or key not in self.addresses:
            return None
        return self.addresses[key], self.sizes.get(key, 1)

    def folded(self) -> dict[str, str]:
        if not isinstance(self.addresses, Names):  # a plain dict assigned after __init__
            self.addresses = Names(self.addresses)
        names = self.addresses
        assert isinstance(names, Names)
        if self._folded_for != names.version:
            index: dict[str, str] = {}
            for key in names:
                index.setdefault(key.lower().lstrip("._"), key)
            self._folded, self._folded_for = index, names.version
        return self._folded


def parse_labels(text: str, symbols: Symbols | None = None) -> Symbols:
    """A VICE labels file (``al C:080d .start`` — ACME, 64tass, ld65's ``-Ln``)."""
    out = symbols if symbols is not None else Symbols()
    for line in text.splitlines():
        if len(out.addresses) >= MAX_SYMBOLS:
            break
        parts = line.split()
        if len(parts) != 3 or parts[0] != "al":
            continue
        addr_text = parts[1].rpartition(":")[2]
        try:
            addr = int(addr_text, 16)
        except ValueError:
            continue
        if 0 <= addr <= 0xFFFF and len(parts[2]) <= 128:
            out.addresses.setdefault(parts[2], addr)
    return out


def read_labels(path: Path | None, symbols: Symbols | None = None) -> Symbols:
    """``path`` parsed (worker thread); empty when missing (or None: a BASIC build writes
    no labels file) or over the size cap."""
    if path is None:
        return symbols if symbols is not None else Symbols()
    try:
        if path.stat().st_size > MAX_LABELS_FILE:
            return symbols if symbols is not None else Symbols()
        return parse_labels(path.read_text(encoding="utf-8", errors="replace"), symbols)
    except OSError:
        return symbols if symbols is not None else Symbols()


def _number(text: str) -> int | None:
    t = text.strip()
    if not t:
        return None
    base = 10
    if t[0] == "$":
        t, base = t[1:], 16
    elif t[:2].lower() == "0x":
        t, base = t[2:], 16
    elif t[0] == "%":
        t, base = t[1:], 2
    if not t or len(t) > 17:
        return None
    try:
        return int(t, base)
    except ValueError:
        return None


def _is_name(text: str) -> bool:
    if not text or len(text) > MAX_EXPR:
        return False
    if not (text[0].isalpha() or text[0] in "_.@"):
        return False
    return all(ch.isalnum() or ch in "_.@" for ch in text) and text.isascii()


def _term(text: str, symbols: Symbols) -> tuple[int, int]:
    """One address: a number, a name or ``name+offset``; its address and the size of the
    name's variable (1 for the rest)."""
    text = text.strip()
    n = _number(text)
    if n is not None:
        return n, 1
    name, plus, offset = text.partition("+")
    name = name.strip()
    if not _is_name(name):
        raise ValueError(f"not an address or a label: {text}")
    found = symbols.find(name)
    if found is None:
        raise LookupError(f"unknown label: {name}")
    addr, size = found
    if plus:
        extra = _number(offset)
        if extra is None:
            raise ValueError(f"not an offset: {offset.strip()}")
        return addr + extra, 1
    return addr, size


def parse_expr(text: str, symbols: Symbols | None = None) -> tuple[int, int]:
    """A watchpoint's range ``(start, end)`` (inclusive): ``$D020``, ``$0400-$07E7``,
    ``$0400..$07E7``, ``53280``, ``0xd020``, a label, ``label+2``, a C variable (its whole
    size). ValueError for bad input, LookupError for an unknown label."""
    syms = symbols if symbols is not None else Symbols()
    text = text.strip()
    if not text:
        raise ValueError("empty")
    if len(text) > MAX_EXPR:
        raise ValueError(f"at most {MAX_EXPR} characters")
    if ".." in text:
        left, _, right = text.partition("..")
    elif "-" in text:
        left, _, right = text.partition("-")
    else:
        left, right = text, None
    if right is not None and not right.strip():
        raise ValueError("a range needs its end: $0400-$07E7")
    start, size = _term(left, syms)
    end = _term(right, syms)[0] if right is not None else start + size - 1
    if not (0 <= start <= 0xFFFF and 0 <= end <= 0xFFFF):
        raise ValueError("addresses are $0000-$FFFF")
    if end < start:
        raise ValueError("the range ends before it starts")
    return start, end


def sys_address(prg: bytes) -> int | None:
    """The start of a program with a BASIC line ``SYS 2061`` at $0801 (what ACME's, 64tass's
    and cc65's C64 programs begin with), else None."""
    if len(prg) < 9 or prg[0] | prg[1] << 8 != 0x0801:
        return None
    line = prg[6:64]  # after the load address, the link and the line number
    at = line.find(0x9E)  # SYS
    if at < 0:
        return None
    i = at + 1
    while i < len(line) and line[i] in b" (":
        i += 1
    j = i
    while j < len(line) and j - i < 5 and 0x30 <= line[j] <= 0x39:
        j += 1
    if j == i:
        return None
    value = int(line[i:j])
    return value if value <= 0xFFFF else None


def read_sys_address(path: Path) -> int | None:
    try:
        with path.open("rb") as f:
            return sys_address(f.read(64))
    except OSError:
        return None


@dataclass(frozen=True)
class Access:
    """What a watchpoint stopped for: the instruction (its address and text), the address
    it accessed and how (``read``, ``write``, ``read+write``, ``execute``)."""

    pc: int
    text: str
    address: int
    kind: str


def effective_address(d: disasm.Decoded, regs: dict[str, int], zp: bytes) -> int | None:
    """The data address of a decoded instruction (after it ran: X and Y are the values it
    used — no memory instruction changes the register it indexes with)."""
    if d.size < 2 or len(d.bytes) < d.size:
        return None
    name_mode = disasm.DECODE.get(d.bytes[0])
    if name_mode is None:
        return None
    _, mode = name_mode
    lo = d.bytes[1]
    word = lo | (d.bytes[2] << 8) if d.size == 3 else lo
    x, y = regs.get("X", 0) & 0xFF, regs.get("Y", 0) & 0xFF

    def pointer(at: int) -> int | None:
        if len(zp) < 256:
            return None
        return zp[at & 0xFF] | zp[(at + 1) & 0xFF] << 8

    if mode == op.ZP:
        return lo
    if mode == op.ZPX:
        return (lo + x) & 0xFF
    if mode == op.ZPY:
        return (lo + y) & 0xFF
    if mode == op.ABS:
        return word
    if mode == op.ABSX:
        return (word + x) & 0xFFFF
    if mode == op.ABSY:
        return (word + y) & 0xFFFF
    if mode == op.INDX:
        return pointer(lo + x)
    if mode == op.INDY:
        p = pointer(lo)
        return None if p is None else (p + y) & 0xFFFF
    return None


def find_access(
    before: bytes, pc: int, regs: dict[str, int], zp: bytes, start: int, end: int, ops: int
) -> Access | None:
    """The instruction a load / store watchpoint on ``start``-``end`` stopped after: VICE
    stops after it, so it ends at ``pc``; of the 3 bytes ``before`` PC, an instruction of 3,
    2 or 1 bytes that accesses an address in the range. An execute watchpoint stops at the
    instruction itself."""
    if ops & EXEC and start <= pc <= end:
        return Access(pc, "", pc, "execute")
    for size in (3, 2, 1):
        if len(before) < size:
            continue
        chunk = before[len(before) - size :]
        d = disasm.decode(chunk, pc - size)
        if d.size != size or d.bytes[0] not in disasm.DECODE:
            continue
        name = disasm.DECODE[d.bytes[0]][0]
        if name in NO_DATA:
            continue
        addr = effective_address(d, regs, zp)
        if addr is None or not start <= addr <= end:
            continue
        if name in RMW:
            kind = "read+write"
        elif name in WRITES:
            kind = "write"
        else:
            kind = "read"
        return Access(d.address, d.text, addr, kind)
    return None
