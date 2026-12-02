"""BASIC V2 in its text form (``c64_asm.basic``): tokenizing byte for byte, listing a .prg,
the checks, line targets and renumbering; the variables of a running program
(``c64_asm.basicvars``) from synthetic memory."""

from __future__ import annotations

import struct
import time

import pytest

from c64_asm import basic, basicvars


def body(text: str) -> bytes:
    """The tokenized text of a one-line program (after the line number)."""
    line = basic.crunch(text)
    assert not [p for p in line.problems if p.severity == "error"], line.problems
    return line.data


# -- tokenizing --------------------------------------------------------------------------------
def test_a_program_is_linked_from_0801() -> None:
    prg, program = basic.tokenize('10 print "{clr}{red}hello"\n20 poke53280,0:goto10\n')
    assert program.ok and prg is not None
    assert prg.hex() == (
        "0108" "1108" "0a00" "99202293" "1c48454c4c4f22" "00"
        "2208" "1400" "9735333238302c303a893130" "00" "0000"
    )  # fmt: skip


@pytest.mark.parametrize(
    ("text", "data"),
    [
        ("10 print", "99"),
        ("10 ?a", "9941"),  # ? is PRINT, as on the C64 (petcat leaves it alone)
        ("10 pO53280,0", "9735333238302c30"),  # the C64's first keyword: POKE (petcat: POS)
        ("10 gO10", "893130"),  # GOTO, not GO
        ("10 fort=1", "8154b231"),  # FOR T=1: keywords inside names
        ("10 a=total", "41b2a454414c"),
        ("10 x=score", "58b25343b045"),
        ("10 input#1,a$:print#1,a", "84312c41243a98312c41"),
        ("10 go to 10", "cb20a4203130"),
        ("10 a=1e10:b=.5:c=2^3", "41b2314531303a42b22e353a43b232ae33"),
        ('10 data print,"a:b",x:print', "83205052494e542c22413a42222c583a99"),
        ('10 rem print "{red}" {clr}', "8f205052494e5420221c222093"),
        ('10 a$="{2 down}{$41}{147}{RVS OFF}{CBM-A}{SHIFT-A}"', "4124b2221111419392b0c122"),
        ('10 a$="\\^_~[]@`|"', "4124b2225c5e5fff5b5d40405c22"),
        ("10 PRINT", "d0d2c9ced4"),  # capitals are shifted characters
        ("10 Print", "d052b5"),  # shifted P, R, INT
        ("10 printtab(5)spc(2)fn a(1)", "99a33529a63229a52041283129"),
    ],
)
def test_tokens(text: str, data: str) -> None:
    assert body(text).hex() == data


def test_spaces_after_the_number_go_trailing_spaces_stay() -> None:
    line = basic.crunch("   30   print  x  ")
    assert line.number == 30 and line.data == b"\x99  X  "


def test_control_code_errors() -> None:
    line = basic.crunch('10 a$="{nope}"')
    assert any("unknown control code {nope}" in p.message for p in line.problems)
    line = basic.crunch('10 a$="{red"')
    assert any("without }" in p.message for p in line.problems)
    line = basic.crunch('10 a$="{300}"')
    assert any("over 255" in p.message for p in line.problems)
    # outside a string a control code stays as written (a warning)
    line = basic.crunch("10 print{red}")
    assert line.data == b"\x99[RED]" and line.problems[0].severity == "warning"
    assert basic.crunch('10 a$="é"').problems[0].message.endswith("no PETSCII character")


def test_pieces_for_the_colours() -> None:
    line = basic.crunch('10 print "{red}hi":a=12:rem x')
    kinds = [(p.kind, line.text[p.start : p.end]) for p in line.pieces]
    assert ("lineno", "10") in kinds and ("keyword", "print") in kinds
    assert ("control", "{red}") in kinds and ("variable", "a") in kinds
    assert ("number", "12") in kinds and ("comment", " x") in kinds


# -- listing a .prg -----------------------------------------------------------------------------
def test_detokenize_round_trip() -> None:
    text = (
        '10 print "{clr}{red}hello{wht}":poke53280,0\n20 for i=1 to 10:next i\n'
        '30 data 1,"a:b",print:rem {clr}x\n40 a$="{CBM-A}{$60}~":goto 10\n'
    )
    prg, _ = basic.tokenize(text)
    assert prg is not None
    listed, load = basic.detokenize(prg)
    assert load == 0x0801
    assert listed == text
    assert basic.tokenize(listed)[0] == prg


def test_detokenize_refuses_other_files() -> None:
    with pytest.raises(ValueError):
        basic.detokenize(b"\x00\xc0")
    with pytest.raises(ValueError):
        basic.detokenize(b"\x01\x08\x01\x08\x0a\x00\x99")  # a link backwards, no end


def test_a_link_loop_is_cut_off() -> None:
    line = bytes([0x00, 0x09, 0x0A, 0x00, 0x99, 0x00])
    prg = b"\x01\x08" + line * (basic.MAX_LINES + 5)
    with pytest.raises(ValueError, match="lines"):
        basic.detokenize(prg)


# -- the checks ----------------------------------------------------------------------------------
def codes(text: str) -> list[tuple[int, str]]:
    return [(p.line, p.code) for p in basic.analyse(text).problems]


def test_line_number_checks() -> None:
    assert codes("10 goto 30\n20 gosub 10\n") == [(0, "target")]
    assert (1, "duplicate") in codes("10 print\n10 end\n")
    assert (1, "order") in codes("20 print\n10 end\n")
    assert (0, "line-number") in codes("64000 print\n")
    assert (0, "no-number") in codes("print\n")
    assert (0, "empty") in codes("50\n")
    assert codes("\n\n10 end\n") == []


def test_length_checks() -> None:
    long = "10 print " + '"' + "x" * 90 + '"'
    assert (0, "screen") in codes(long)
    assert (0, "long") in codes("10 print " + '"' + "x" * 250 + '"')
    # abbreviations make a line longer when listed than typed
    assert (0, "screen") in codes("10 " + ":".join(["pO1,1"] * 16))


def test_same_variable_and_keywords_in_names() -> None:
    probs = basic.analyse('10 score=1:scale=2:sc$=""\n').problems
    msgs = [p.message for p in probs if p.code == "same-variable"]
    assert len(msgs) == 2 and "same variable SC" in msgs[0]
    found = {p.code for p in basic.analyse("10 a=total\n").problems}
    assert "keyword-in-name" in found
    text = "10 done=1:x=fort+1:fort=1\n20 fori=1to10:next:ifathen10:printa:printtab(5)\n"
    probs = [p for p in basic.analyse(text).problems if p.code == "keyword-in-name"]
    words = sorted(text.splitlines()[p.line][p.start : p.end] for p in probs)
    assert words == ["done", "fort", "fort"]
    assert "DONE reads as D ON E" in probs[0].message


def test_capitals_are_no_keywords() -> None:
    probs = basic.analyse('10 PRINT "HELLO"\n').problems
    assert [p.code for p in probs] == ["capitals"]


def test_targets_of_every_form() -> None:
    line = basic.crunch(
        "10 goto 20:gosub30:go to 40:if a then 50:on x goto 60, 70:run 80:list 90-100"
    )
    assert [t.number for t in line.targets] == [20, 30, 40, 50, 60, 70, 80, 90, 100]
    line = basic.crunch('10 print "goto 20":rem goto 30')
    assert line.targets == []
    assert [t.number for t in basic.crunch("10 data 1:on k gosub 5,6").targets] == [5, 6]


# -- renumbering -----------------------------------------------------------------------------------
def test_renumber_every_target_form() -> None:
    text = (
        "5 goto 7:gosub 9\n7 go to 5:if a then 9\n9 on x goto 5,7,9:on y gosub 7\n"
        "11 run 5:list 7-9:goto 99\n"
    )
    result = basic.renumber(text, 100, 10)
    assert not isinstance(result, str)
    new, missing = result
    assert missing == 1
    assert new == (
        "100 goto 110:gosub 120\n110 go to 100:if a then 120\n"
        "120 on x goto 100,110,120:on y gosub 110\n130 run 100:list 110-120:goto 99\n"
    )


def test_renumber_refuses() -> None:
    assert isinstance(basic.renumber("20 a\n10 b\n"), str)
    assert isinstance(basic.renumber("10 a\n20 b\n", 63990, 10), str)
    assert isinstance(basic.renumber("10 a\n", -1, 10), str)
    keeps = basic.renumber("10 a\r\n20 goto 10\r\n", 1, 1)
    assert keeps == ("1 a\r\n2 goto 1\r\n", 0)


def test_long_input_is_linear() -> None:
    text = "10 " + "a" * 200_000 + "\n" + '20 "' + "{" * 100_000 + "\n"
    text += "30 " + "abc:" * 50_000 + "\n" + "40 " + "fort " * 40_000 + "\n"
    start = time.monotonic()
    basic.analyse(text)
    assert time.monotonic() - start < 10


# -- variables in memory -------------------------------------------------------------------------
def mflpt(value: float) -> bytes:
    """Encode a float as MFLPT (for the test data)."""
    if value == 0:
        return b"\0" * 5
    import math

    m, e = math.frexp(abs(value))  # value = m * 2**e, 0.5 <= m < 1
    mant = int(m * 2**32 + 0.5)
    raw = struct.pack(">I", mant)
    first = (raw[0] & 0x7F) | (0x80 if value < 0 else 0)
    return bytes([e + 128, first, *raw[1:]])


@pytest.mark.parametrize("value", [0.0, 1.0, -5.0, 3.5, 0.1, 1e10, -1.25e-5, 65535.0])
def test_mflpt(value: float) -> None:
    assert basicvars.mflpt(mflpt(value)) == pytest.approx(value, rel=1e-9)


def test_mflpt_known_bytes() -> None:
    assert basicvars.mflpt(bytes([0x81, 0, 0, 0, 0])) == 1.0  # the ROM's 1.0
    assert basicvars.mflpt(bytes([0x82, 0x49, 0x0F, 0xDA, 0xA2])) == pytest.approx(3.14159265)
    assert basicvars.format_float(0.5) == ".5" and basicvars.format_float(-0.25) == "-.25"
    assert basicvars.format_float(1e10) == "1E+10" and basicvars.format_float(3.5) == "3.5"


def test_decode_simple_variables_and_arrays() -> None:
    base = 0x1000
    mem = bytearray(0x200)
    vartab = base

    def put(at: int, data: bytes) -> None:
        mem[at - base : at - base + len(data)] = data

    put(vartab, b"A\0" + mflpt(1.5))
    put(vartab + 7, bytes([0xC2, 0x80]) + struct.pack(">h", -5) + b"\0\0\0")  # B%
    put(vartab + 14, bytes([0x43, 0x80, 2, 0x00, 0x11, 0, 0]))  # C$ -> "HI" at $1100
    put(vartab + 21, bytes([0xC6, 0x00]) + b"\0" * 5)  # FN F
    arytab = vartab + 28
    # D(3): floats, one dimension of 4
    elements = mflpt(0) + mflpt(3.5) + mflpt(0) + mflpt(0)
    header = b"D\0" + struct.pack("<H", 7 + len(elements)) + bytes([1, 0, 4])
    put(arytab, header + elements)
    second = arytab + len(header) + len(elements)
    # E%(1,2): integers, stored last dimension first
    ints = b"".join(struct.pack(">h", n) for n in range(6))
    header2 = bytes([0xC5, 0x80]) + struct.pack("<H", 9 + len(ints)) + bytes([2, 0, 3, 0, 2])
    put(second, header2 + ints)
    strend = second + len(header2) + len(ints)
    put(0x1100, b"HI")
    found = basicvars.decode_area(bytes(mem), base, vartab, arytab, strend)
    assert [(v.name, v.value) for v in found] == [
        ("A", "1.5"),
        ("B%", "-5"),
        ("C$", '"hi"'),
        ("FN F", "(function)"),
        ("D(3)", "0, 3.5, 0, 0"),
        ("E%(1,2)", "0, 1, 2, 3, 4, 5"),
    ]


def test_decode_stops_at_garbage() -> None:
    mem = bytes(64)
    assert basicvars.decode_area(mem, 0, 10, 5, 3) == []  # pointers out of order
    found = basicvars.decode_area(mem, 0, 0, 0, 30)  # an array header of zeros
    assert found == []
    assert basicvars.current_line(0x0A, 0x00) == 10
    assert basicvars.current_line(0x00, 0xFF) is None
