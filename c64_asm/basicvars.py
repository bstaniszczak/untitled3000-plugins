"""The variables of a running BASIC V2 program, from the C64's memory: the simple variables
from VARTAB ($2D/$2E) to ARYTAB ($2F/$30), seven bytes each (two name bytes, five value
bytes), and the arrays from ARYTAB to STREND ($31/$32). The name bytes' top bits give the
type: none a float (five bytes, Microsoft's MFLPT format), both an integer (two bytes, high
byte first), the second a string (length and address), the first a DEF FN function.

Pure Python: the plugin decodes a block of memory read through VICE's monitor.
"""

from __future__ import annotations

from dataclasses import dataclass

from .basic import byte_text

TXTTAB, VARTAB, ARYTAB, STREND, MEMSIZ = 0x2B, 0x2D, 0x2F, 0x31, 0x37
CURLIN = 0x39
POINTERS = (0x2B, 0x38)  # the zero page bytes read for the pointers ($2B … $38)
MAX_VARIABLES = 200
MAX_ELEMENTS = 12  # the elements of an array shown
MAX_STRING = 40  # the characters of a string shown


@dataclass(frozen=True)
class Var:
    name: str  # as BASIC lists it: A, B%, C$, D(), FN E
    address: int
    size: int
    value: str


def mflpt(raw: bytes) -> float:
    """A five-byte MFLPT float: an exponent biased by 128 (0: zero), then a 32-bit mantissa
    with its top bit (always 1) holding the sign."""
    if len(raw) < 5 or raw[0] == 0:
        return 0.0
    mantissa = ((raw[1] | 0x80) << 24) | raw[2] << 16 | raw[3] << 8 | raw[4]
    value = mantissa / 2**32 * 2.0 ** (raw[0] - 128)
    return -value if raw[1] & 0x80 else value


def format_float(value: float) -> str:
    """Like the C64 prints a number (nine digits, ``1E+10`` beyond)."""
    if value == 0:
        return "0"
    if value == int(value) and abs(value) < 1e9:
        return str(int(value))
    text = f"{value:.9g}"
    if "e" in text:
        mant, exp = text.split("e")
        sign = exp[0]
        text = f"{mant}E{sign}{int(exp[1:]):02d}"
    elif text.startswith("0."):
        text = text[1:]
    elif text.startswith("-0."):
        text = "-" + text[2:]
    return text


def integer(raw: bytes) -> int:
    value = raw[0] << 8 | raw[1]
    return value - 0x10000 if value & 0x8000 else value


def word(memory: bytes, base: int, address: int) -> int | None:
    k = address - base
    if k >= 0 and k + 1 < len(memory):
        return memory[k] | memory[k + 1] << 8
    return None


def name_of(b1: int, b2: int) -> tuple[str, str]:
    """The name and type (float, int, string, fn) of two name bytes."""
    kind = {(0, 0): "float", (1, 1): "int", (0, 1): "string", (1, 0): "fn"}[(b1 >> 7, b2 >> 7)]
    name = chr(b1 & 0x7F)
    if b2 & 0x7F:
        name += chr(b2 & 0x7F)
    suffix = {"int": "%", "string": "$"}.get(kind, "")
    return name + suffix, kind


def string_at(memory: bytes, base: int, length: int, address: int) -> str:
    k = address - base
    if length == 0:
        return '""'
    if k < 0 or k + length > len(memory):
        return f"({length} characters at ${address:04X})"
    data = memory[k : k + min(length, MAX_STRING)]
    text = "".join(byte_text(b) for b in data)
    return f'"{text}"' + ("…" if length > MAX_STRING else "")


def value_text(memory: bytes, base: int, kind: str, raw: bytes) -> str:
    if kind == "float":
        return format_float(mflpt(raw))
    if kind == "int":
        return str(integer(raw))
    if kind == "string":
        return string_at(memory, base, raw[0], raw[1] | raw[2] << 8)
    return "(function)"


def decode(memory: bytes, base: int) -> list[Var]:
    """The variables in ``memory`` (the bytes from ``base`` on, which must include the zero
    page pointers when ``base`` is 0, else ``pointers`` are read at their own place)."""
    vartab, arytab, strend = (word(memory, base, a) for a in (VARTAB, ARYTAB, STREND))
    if vartab is None or arytab is None or strend is None:
        return []
    return decode_area(memory, base, vartab, arytab, strend)


def decode_area(memory: bytes, base: int, vartab: int, arytab: int, strend: int) -> list[Var]:
    out: list[Var] = []
    if not vartab <= arytab <= strend:
        return out
    addr = vartab
    while addr + 7 <= arytab and len(out) < MAX_VARIABLES:
        k = addr - base
        if k < 0 or k + 7 > len(memory):
            break
        name, kind = name_of(memory[k], memory[k + 1])
        raw = memory[k + 2 : k + 7]
        shown = f"FN {name}" if kind == "fn" else name
        out.append(Var(shown, addr, 7, value_text(memory, base, kind, raw)))
        addr += 7
    addr = arytab
    while addr + 5 <= strend and len(out) < MAX_VARIABLES:
        k = addr - base
        if k < 0 or k + 5 > len(memory):
            break
        name, kind = name_of(memory[k], memory[k + 1])
        total = memory[k + 2] | memory[k + 3] << 8
        dims = memory[k + 4]
        if total < 5 + 2 * dims or dims == 0:
            break  # not an array header: stop rather than read garbage
        sizes = [memory[k + 5 + 2 * d] << 8 | memory[k + 6 + 2 * d] for d in range(dims)]
        sizes.reverse()  # stored last dimension first
        width = {"float": 5, "int": 2, "string": 3}.get(kind, 5)
        first = k + 5 + 2 * dims
        count = 1
        for s in sizes:
            count *= s
        values = []
        for e in range(min(count, MAX_ELEMENTS)):
            raw = memory[first + e * width : first + (e + 1) * width]
            if len(raw) < width:
                break
            if kind == "int":
                values.append(str(integer(raw)))
            elif kind == "string":
                values.append(string_at(memory, base, raw[0], raw[1] | raw[2] << 8))
            else:
                values.append(format_float(mflpt(raw)))
        more = " …" if count > MAX_ELEMENTS else ""
        dim_text = ",".join(str(s - 1) for s in sizes)
        out.append(Var(f"{name}({dim_text})", addr, total, ", ".join(values) + more))
        addr += total
    return out


def current_line(lo: int, hi: int) -> int | None:
    """CURLIN: the line being run, None in direct mode ($FFxx)."""
    return None if hi == 0xFF else lo | hi << 8
