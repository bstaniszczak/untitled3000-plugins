"""Reading lines: labels, instructions and modes, directives, constants, comments, cycles."""

from __future__ import annotations

import pytest

from c64_asm import opcodes as op
from c64_asm import parse

SRC = """\
; demo
*=$0801
BORDER = $d020
zp = $fb
screen = $0400 + 40*2
start:  sei
        lda #$00      ; black
        sta BORDER
loop    inc $d021
        lda (zp),y
        sta screen,x
        ldx zp
        bne loop
        !byte 1,2,"hi;"
.loop2: rts
        .text "x;y" // KickAss comment
        BasicUpstart2(start)
lda #1
        jmp ($fffc)
        asl
        lsr a
"""


def lines() -> tuple[list[parse.Line], dict[str, int], dict[str, int]]:
    return parse.parse(SRC)


def test_constants_and_labels() -> None:
    _, symbols, defined = lines()
    assert symbols == {"BORDER": 0xD020, "zp": 0xFB, "screen": 0x0400 + 80}
    assert defined["start"] == 5 and defined["loop"] == 8 and defined[".loop2"] == 14


@pytest.mark.parametrize(
    ("n", "mnemonic", "mode", "cycles"),
    [
        (5, "SEI", op.IMP, (2, 2, 1)),
        (6, "LDA", op.IMM, (2, 2, 2)),
        (7, "STA", op.ABS, (4, 4, 3)),
        (8, "INC", op.ABS, (6, 6, 3)),
        (9, "LDA", op.INDY, (5, 6, 2)),
        (10, "STA", op.ABSX, (5, 5, 3)),
        (11, "LDX", op.ZP, (3, 3, 2)),  # zp = $fb: zero page
        (12, "BNE", op.REL, (2, 4, 2)),
        (14, "RTS", op.IMP, (6, 6, 1)),
        (17, "LDA", op.IMM, (2, 2, 2)),  # at column 0
        (18, "JMP", op.IND, (5, 5, 3)),
        (19, "ASL", op.ACC, (2, 2, 1)),
        (20, "LSR", op.ACC, (2, 2, 1)),
    ],
)
def test_instructions(n: int, mnemonic: str, mode: str, cycles: tuple[int, int, int]) -> None:
    ls, symbols, _ = lines()
    ln = ls[n]
    assert ln.mnemonic is not None and ln.mnemonic[2] == mnemonic and ln.mode == mode
    c = parse.cycles(ln, symbols)
    assert c is not None and (c.low, c.high, c.size) == cycles


def test_tokens_for_colours() -> None:
    ls, _, _ = lines()
    text = SRC.splitlines()

    def kinds(n: int) -> list[tuple[str, str]]:
        return [(text[n][a:b], cls) for a, b, cls in ls[n].tokens]

    assert kinds(6) == [("lda", "mnemonic"), ("$00", "number"), ("; black", "comment")]
    assert kinds(13) == [
        ("!byte", "directive"),
        ("1", "number"),
        ("2", "number"),
        ('"hi;"', "string"),
    ]
    assert kinds(15) == [
        (".text", "directive"),
        ('"x;y"', "string"),
        ("// KickAss comment", "comment"),
    ]
    assert kinds(16)[0] == ("BasicUpstart2", "directive")
    assert kinds(1)[0] == ("*", "directive")


@pytest.mark.parametrize(
    ("expr", "want"),
    [
        ("$ff", 255),
        ("%1010", 10),
        ("42", 42),
        ("'a'", 97),
        ("<$1234", 0x34),
        (">$1234", 0x12),
        ("BORDER+1", 0xD021),
        ("(2+3)*4", 20),
        ("$10-1", 15),
        ("nope", None),
        ("", None),
    ],
)
def test_value(expr: str, want: int | None) -> None:
    assert parse.value(expr, {"BORDER": 0xD020}) == want


def test_modes() -> None:
    m = parse.addressing_mode
    assert m("LDA", "$10,x", {}) == op.ZPX and m("LDA", "$1000,x", {}) == op.ABSX
    assert m("LDX", "$10,y", {}) == op.ZPY and m("LDA", "$10,y", {}) == op.ABSY  # no zp,Y for LDA
    assert m("STX", "unknown", {}) == op.ABS and m("JMP", "label", {}) == op.ABS
    assert m("LDA", "($20,x)", {}) == op.INDX and m("INX", "", {}) == op.IMP
    assert m("STA", "#1", {}) is None and m("XYZ", "", {}) is None


def test_long_runs_of_spaces_parse_in_linear_time() -> None:
    r"""ASSIGN / ORIGIN ended in a lazy (.+?)\s*$: quadratic on a long run of spaces, and a
    file is parsed on the GUI thread when it opens."""
    import time

    n = 200_000
    start = time.perf_counter()
    for text in ("A =" + " " * n + "x" + " " * n, "* =" + " " * n, "A" + " " * n, " " * n + "="):
        parse.parse_line(0, text)
    assert time.perf_counter() - start < 2.0
    line = parse.parse_line(0, "BORDER = $d020   ")
    assert line.constant == ("BORDER", "$d020")
