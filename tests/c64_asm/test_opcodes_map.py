"""The opcode table against the 6502's opcode matrix, and the C64 memory map."""

from __future__ import annotations

from c64_asm import c64map
from c64_asm import opcodes as op


def test_151_documented_opcodes_unique() -> None:
    codes = [o.opcode for ins in op.INSTRUCTIONS.values() for o in ins.modes.values()]
    assert len(op.INSTRUCTIONS) == 56 and len(codes) == 151 and len(set(codes)) == 151


def test_well_known_entries() -> None:
    lda = op.INSTRUCTIONS["LDA"].modes
    assert (lda[op.IMM].opcode, lda[op.IMM].cycles) == (0xA9, 2)
    assert (lda[op.INDY].opcode, lda[op.INDY].cycles, lda[op.INDY].page) == (0xB1, 5, True)
    sta = op.INSTRUCTIONS["STA"].modes
    assert (sta[op.ABSX].cycles, sta[op.ABSX].page) == (5, False)  # stores never shorten
    assert op.INSTRUCTIONS["JMP"].modes[op.IND] == op.Op(0x6C, 5)
    assert op.INSTRUCTIONS["JSR"].modes[op.ABS] == op.Op(0x20, 6)
    assert op.INSTRUCTIONS["INC"].modes[op.ABSX] == op.Op(0xFE, 7)
    assert op.INSTRUCTIONS["BNE"].branch and op.INSTRUCTIONS["BNE"].modes[op.REL].opcode == 0xD0
    assert (
        op.INSTRUCTIONS["LDX"].modes[op.ZPY].opcode == 0xB6
        and op.ZPX not in op.INSTRUCTIONS["LDX"].modes
    )
    assert op.INSTRUCTIONS["BRK"].modes[op.IMP] == op.Op(0x00, 7)


def test_memory_map() -> None:
    assert "border" in (c64map.describe(0xD020) or "")
    assert "CHROUT" in (c64map.describe(0xFFD2) or "")
    assert c64map.describe(0x0405) == "default screen memory (row = (addr - $0400) / 40) (+$5)"
    assert c64map.describe(0xD040) == "VIC-II registers (repeated every 64 bytes) (+$40)"
    assert c64map.describe(0xF000) is None and len(c64map.COLORS) == 16
