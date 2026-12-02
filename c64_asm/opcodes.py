"""The 6502's documented instructions: per addressing mode the opcode, size and cycles, and
the flags each changes (MOS MCS6500 programming manual; the 6510 of the C64 is the same).

Cycles: the base count; ``page`` — one more when an indexed address crosses a page
(``abs,X``, ``abs,Y``, ``(zp),Y`` reads); branches take one more when taken and one more again
when the target is on another page.
"""

from __future__ import annotations

from dataclasses import dataclass

# addressing modes
IMP, ACC, IMM, ZP, ZPX, ZPY, ABS, ABSX, ABSY, IND, INDX, INDY, REL = (
    "imp",
    "acc",
    "imm",
    "zp",
    "zpx",
    "zpy",
    "abs",
    "absx",
    "absy",
    "ind",
    "indx",
    "indy",
    "rel",
)
MODE_SYNTAX = {
    IMP: "",
    ACC: "A",
    IMM: "#nn",
    ZP: "nn",
    ZPX: "nn,X",
    ZPY: "nn,Y",
    ABS: "nnnn",
    ABSX: "nnnn,X",
    ABSY: "nnnn,Y",
    IND: "(nnnn)",
    INDX: "(nn,X)",
    INDY: "(nn),Y",
    REL: "label",
}
SIZE = {
    IMP: 1,
    ACC: 1,
    IMM: 2,
    ZP: 2,
    ZPX: 2,
    ZPY: 2,
    ABS: 3,
    ABSX: 3,
    ABSY: 3,
    IND: 3,
    INDX: 2,
    INDY: 2,
    REL: 2,
}


@dataclass(frozen=True)
class Op:
    opcode: int
    cycles: int
    page: bool = False  # +1 cycle when a page is crossed

    def size(self, mode: str) -> int:
        return SIZE[mode]


@dataclass(frozen=True)
class Instruction:
    name: str
    title: str
    flags: str  # the flags it changes: N V B D I Z C
    modes: dict[str, Op]
    branch: bool = False


def _read(base: tuple[int, int, int, int, int, int, int, int]) -> dict[str, Op]:
    """The eight modes of ADC / AND / CMP / EOR / LDA / ORA / SBC."""
    imm, zp, zpx, ab, abx, aby, inx, iny = base
    return {
        IMM: Op(imm, 2),
        ZP: Op(zp, 3),
        ZPX: Op(zpx, 4),
        ABS: Op(ab, 4),
        ABSX: Op(abx, 4, True),
        ABSY: Op(aby, 4, True),
        INDX: Op(inx, 6),
        INDY: Op(iny, 5, True),
    }


def _shift(acc: int, zp: int, zpx: int, ab: int, abx: int) -> dict[str, Op]:
    return {ACC: Op(acc, 2), ZP: Op(zp, 5), ZPX: Op(zpx, 6), ABS: Op(ab, 6), ABSX: Op(abx, 7)}


def _incdec(zp: int, zpx: int, ab: int, abx: int) -> dict[str, Op]:
    return {ZP: Op(zp, 5), ZPX: Op(zpx, 6), ABS: Op(ab, 6), ABSX: Op(abx, 7)}


def _imp(opcode: int, cycles: int = 2) -> dict[str, Op]:
    return {IMP: Op(opcode, cycles)}


def _branch(opcode: int) -> dict[str, Op]:
    return {REL: Op(opcode, 2)}


_TABLE = [
    Instruction(
        "ADC", "Add with carry", "NVZC", _read((0x69, 0x65, 0x75, 0x6D, 0x7D, 0x79, 0x61, 0x71))
    ),
    Instruction(
        "AND", "AND with accumulator", "NZ", _read((0x29, 0x25, 0x35, 0x2D, 0x3D, 0x39, 0x21, 0x31))
    ),
    Instruction("ASL", "Arithmetic shift left", "NZC", _shift(0x0A, 0x06, 0x16, 0x0E, 0x1E)),
    Instruction("BCC", "Branch if carry clear", "", _branch(0x90), True),
    Instruction("BCS", "Branch if carry set", "", _branch(0xB0), True),
    Instruction("BEQ", "Branch if equal (Z set)", "", _branch(0xF0), True),
    Instruction(
        "BIT",
        "Test bits (N, V from memory; Z from A AND memory)",
        "NVZ",
        {ZP: Op(0x24, 3), ABS: Op(0x2C, 4)},
    ),
    Instruction("BMI", "Branch if minus (N set)", "", _branch(0x30), True),
    Instruction("BNE", "Branch if not equal (Z clear)", "", _branch(0xD0), True),
    Instruction("BPL", "Branch if plus (N clear)", "", _branch(0x10), True),
    Instruction("BRK", "Break: push PC + 2 and status, jump through $FFFE", "BI", _imp(0x00, 7)),
    Instruction("BVC", "Branch if overflow clear", "", _branch(0x50), True),
    Instruction("BVS", "Branch if overflow set", "", _branch(0x70), True),
    Instruction("CLC", "Clear carry", "C", _imp(0x18)),
    Instruction("CLD", "Clear decimal mode", "D", _imp(0xD8)),
    Instruction("CLI", "Clear interrupt disable (allow IRQs)", "I", _imp(0x58)),
    Instruction("CLV", "Clear overflow", "V", _imp(0xB8)),
    Instruction(
        "CMP",
        "Compare with accumulator",
        "NZC",
        _read((0xC9, 0xC5, 0xD5, 0xCD, 0xDD, 0xD9, 0xC1, 0xD1)),
    ),
    Instruction(
        "CPX", "Compare with X", "NZC", {IMM: Op(0xE0, 2), ZP: Op(0xE4, 3), ABS: Op(0xEC, 4)}
    ),
    Instruction(
        "CPY", "Compare with Y", "NZC", {IMM: Op(0xC0, 2), ZP: Op(0xC4, 3), ABS: Op(0xCC, 4)}
    ),
    Instruction("DEC", "Decrement memory", "NZ", _incdec(0xC6, 0xD6, 0xCE, 0xDE)),
    Instruction("DEX", "Decrement X", "NZ", _imp(0xCA)),
    Instruction("DEY", "Decrement Y", "NZ", _imp(0x88)),
    Instruction(
        "EOR",
        "Exclusive OR with accumulator",
        "NZ",
        _read((0x49, 0x45, 0x55, 0x4D, 0x5D, 0x59, 0x41, 0x51)),
    ),
    Instruction("INC", "Increment memory", "NZ", _incdec(0xE6, 0xF6, 0xEE, 0xFE)),
    Instruction("INX", "Increment X", "NZ", _imp(0xE8)),
    Instruction("INY", "Increment Y", "NZ", _imp(0xC8)),
    Instruction("JMP", "Jump", "", {ABS: Op(0x4C, 3), IND: Op(0x6C, 5)}),
    Instruction(
        "JSR", "Jump to subroutine (pushes the return address - 1)", "", {ABS: Op(0x20, 6)}
    ),
    Instruction(
        "LDA", "Load accumulator", "NZ", _read((0xA9, 0xA5, 0xB5, 0xAD, 0xBD, 0xB9, 0xA1, 0xB1))
    ),
    Instruction(
        "LDX",
        "Load X",
        "NZ",
        {
            IMM: Op(0xA2, 2),
            ZP: Op(0xA6, 3),
            ZPY: Op(0xB6, 4),
            ABS: Op(0xAE, 4),
            ABSY: Op(0xBE, 4, True),
        },
    ),
    Instruction(
        "LDY",
        "Load Y",
        "NZ",
        {
            IMM: Op(0xA0, 2),
            ZP: Op(0xA4, 3),
            ZPX: Op(0xB4, 4),
            ABS: Op(0xAC, 4),
            ABSX: Op(0xBC, 4, True),
        },
    ),
    Instruction("LSR", "Logical shift right", "NZC", _shift(0x4A, 0x46, 0x56, 0x4E, 0x5E)),
    Instruction("NOP", "No operation", "", _imp(0xEA)),
    Instruction(
        "ORA", "OR with accumulator", "NZ", _read((0x09, 0x05, 0x15, 0x0D, 0x1D, 0x19, 0x01, 0x11))
    ),
    Instruction("PHA", "Push accumulator", "", _imp(0x48, 3)),
    Instruction("PHP", "Push processor status", "", _imp(0x08, 3)),
    Instruction("PLA", "Pull accumulator", "NZ", _imp(0x68, 4)),
    Instruction("PLP", "Pull processor status", "NVDIZC", _imp(0x28, 4)),
    Instruction("ROL", "Rotate left through carry", "NZC", _shift(0x2A, 0x26, 0x36, 0x2E, 0x3E)),
    Instruction("ROR", "Rotate right through carry", "NZC", _shift(0x6A, 0x66, 0x76, 0x6E, 0x7E)),
    Instruction("RTI", "Return from interrupt (pulls status and PC)", "NVDIZC", _imp(0x40, 6)),
    Instruction("RTS", "Return from subroutine", "", _imp(0x60, 6)),
    Instruction(
        "SBC",
        "Subtract with borrow (carry clear = borrow)",
        "NVZC",
        _read((0xE9, 0xE5, 0xF5, 0xED, 0xFD, 0xF9, 0xE1, 0xF1)),
    ),
    Instruction("SEC", "Set carry", "C", _imp(0x38)),
    Instruction("SED", "Set decimal mode", "D", _imp(0xF8)),
    Instruction("SEI", "Set interrupt disable (block IRQs)", "I", _imp(0x78)),
    Instruction(
        "STA",
        "Store accumulator",
        "",
        {
            ZP: Op(0x85, 3),
            ZPX: Op(0x95, 4),
            ABS: Op(0x8D, 4),
            ABSX: Op(0x9D, 5),
            ABSY: Op(0x99, 5),
            INDX: Op(0x81, 6),
            INDY: Op(0x91, 6),
        },
    ),
    Instruction("STX", "Store X", "", {ZP: Op(0x86, 3), ZPY: Op(0x96, 4), ABS: Op(0x8E, 4)}),
    Instruction("STY", "Store Y", "", {ZP: Op(0x84, 3), ZPX: Op(0x94, 4), ABS: Op(0x8C, 4)}),
    Instruction("TAX", "Transfer A to X", "NZ", _imp(0xAA)),
    Instruction("TAY", "Transfer A to Y", "NZ", _imp(0xA8)),
    Instruction("TSX", "Transfer stack pointer to X", "NZ", _imp(0xBA)),
    Instruction("TXA", "Transfer X to A", "NZ", _imp(0x8A)),
    Instruction("TXS", "Transfer X to stack pointer", "", _imp(0x9A)),
    Instruction("TYA", "Transfer Y to A", "NZ", _imp(0x98)),
]
INSTRUCTIONS: dict[str, Instruction] = {i.name: i for i in _TABLE}
