"""A small 6502 disassembler (documented opcodes) for the debug pane."""

from __future__ import annotations

from dataclasses import dataclass

from . import opcodes as op

DECODE: dict[int, tuple[str, str]] = {
    o.opcode: (ins.name, mode) for ins in op.INSTRUCTIONS.values() for mode, o in ins.modes.items()
}


@dataclass(frozen=True)
class Decoded:
    address: int
    size: int
    bytes: bytes
    text: str  # "LDA #$00", "BNE $0810", "??? $02"


def decode(mem: bytes, base: int, offset: int = 0) -> Decoded:
    code = mem[offset]
    if code not in DECODE:
        return Decoded(base + offset, 1, mem[offset : offset + 1], f".byte ${code:02x}")
    name, mode = DECODE[code]
    size = op.SIZE[mode]
    raw = mem[offset : offset + size]
    if len(raw) < size:
        return Decoded(base + offset, len(raw), raw, f".byte ${code:02x}")
    lo = raw[1] if size > 1 else 0
    word = raw[1] | (raw[2] << 8) if size == 3 else lo
    pc = base + offset
    operand = {
        op.IMP: "",
        op.ACC: "A",
        op.IMM: f"#${lo:02x}",
        op.ZP: f"${lo:02x}",
        op.ZPX: f"${lo:02x},X",
        op.ZPY: f"${lo:02x},Y",
        op.ABS: f"${word:04x}",
        op.ABSX: f"${word:04x},X",
        op.ABSY: f"${word:04x},Y",
        op.IND: f"(${word:04x})",
        op.INDX: f"(${lo:02x},X)",
        op.INDY: f"(${lo:02x}),Y",
        op.REL: f"${(pc + 2 + (lo - 256 if lo > 127 else lo)) & 0xFFFF:04x}",
    }[mode]
    return Decoded(pc, size, raw, f"{name} {operand}".rstrip())


def disassemble(mem: bytes, base: int, count: int) -> list[Decoded]:
    out: list[Decoded] = []
    i = 0
    while i < len(mem) and len(out) < count:
        d = decode(mem, base, i)
        out.append(d)
        i += d.size
    return out
