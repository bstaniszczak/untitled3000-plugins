"""Charsets and screens in the source (``gfx.py``): finding the block at the caret in each
assembler's syntax and in C, writing it back (round trips), new blocks, the ROM character
set from a VICE install (a stand-in ROM file: the real ROM is never copied) and checking
the pages' messages."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

from c64_asm import gfx

ASM = ("acme", "64tass", "kickass", "ca65")
SET = [(i * 7 + 3) & 0xFF for i in range(gfx.CHARSET_BYTES)]
SCREEN = gfx.Screen([i & 0xFF for i in range(gfx.CELLS)], [i % 16 for i in range(gfx.CELLS)], 2, 0)


def find(text: str, pos: int, dialect: str) -> tuple[list[gfx.Segment], int] | None:
    return gfx.find_c(text, pos) if dialect == "c" else gfx.find_asm(text, pos, dialect)


def apply(text: str, edits: list[tuple[int, int, str]]) -> str:
    for a, b, new in sorted(edits, reverse=True):
        text = text[:a] + new + text[b:]
    return text


def charset_at(text: str, pos: int, dialect: str) -> gfx.Found | None:
    hit = find(text, pos, dialect)
    return gfx.pick_charset(*hit, dialect) if hit else None


def screen_at(text: str, pos: int, dialect: str) -> gfx.Found | None:
    hit = find(text, pos, dialect)
    return gfx.pick_screen(*hit, dialect) if hit else None


def wrap(dialect: str, block: str) -> str:
    if dialect == "c":
        return "#include <c64.h>\n\nint x;\n" + block + "\nint main(void)\n{\n    return 0;\n}\n"
    return "        lda #1\n        rts\n\n" + block + "\n        nop\n"


@pytest.mark.parametrize("dialect", [*ASM, "c"])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_charset_round_trip(dialect: str, eol: str) -> None:
    text = wrap(dialect, gfx.new_charset(dialect, SET, "charset")).replace("\n", eol)
    for probe in (text.index("charset") + 1, text.index(gfx._hex(0x80, dialect)), len(text) // 2):
        found = charset_at(text, probe, dialect)
        assert found is not None and found.values == SET, (dialect, probe)
    assert found is not None
    new = [0x55] * gfx.CHARSET_BYTES
    edits, count = gfx.charset_edits(found, new, eol)
    assert count == 256
    out = apply(text, edits)
    again = charset_at(out, edits[0][0] + 2, dialect)
    assert again is not None and again.values == new
    assert out.startswith(text[: found.start]) and out.endswith(text[found.end :])
    if eol == "\r\n":
        assert "\n" not in out.replace("\r\n", "")
    # the code around it parses as before: the block ends at its last data line
    assert (
        charset_at(text, text.index("nop") if dialect != "c" else text.index("main"), dialect)
        is None
    )


@pytest.mark.parametrize("dialect", [*ASM, "c"])
def test_screen_round_trip(dialect: str) -> None:
    text = wrap(dialect, gfx.new_screen(dialect, SCREEN, "screen"))
    colors_at = text.index("screen_colors") + 3
    first = text.index("screen[" if dialect == "c" else "screen")
    for probe in (first + 2, colors_at, text.index("border, background") - 3):
        found = screen_at(text, probe, dialect)
        assert found is not None and len(found.segments) == 2, (dialect, probe)
        assert gfx.screen_of(found.values) == SCREEN
    assert found is not None
    blank = gfx.blank_screen()
    edits, note = gfx.screen_edits(found, blank)
    out = apply(text, edits)
    assert note == "" and "screen_colors" in out  # the label between the two stays
    again = screen_at(out, first + 2, dialect)
    assert again is not None and gfx.screen_of(again.values) == blank


def test_hand_written_acme_block_with_labels_and_comments() -> None:
    rows = "\n".join(
        f"        !byte %00111100,$66,102,0x6e, $60 ,$62,$3c,0  ; char {i}" for i in range(4)
    )
    head = "*= $2000\nfont    !byte 1,2,3,4,5,6,7,8 ; first\n; a comment\n\n"
    text = f"{head}{rows}\nafter\n        rts\n"
    found = charset_at(text, text.index("char 2"), "acme")
    assert found is not None and len(found.values) == 40
    assert found.values[:8] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert found.values[8:16] == [0x3C, 0x66, 102, 0x6E, 0x60, 0x62, 0x3C, 0]
    edits, count = gfx.charset_edits(found, [0xFF] * 2048)
    out = apply(text, edits)
    # the label, the comments and the comment lines stay; the numbers keep the first's format
    assert count == 5
    row = "!byte " + ",".join(["255"] * 8)
    assert out == (
        f"*= $2000\nfont    {row} ; first\n; a comment\n\n"
        + "\n".join(f"        {row}  ; char {i}" for i in range(4))
        + "\nafter\n        rts\n"
    )
    # the caret on the label line: the data below
    assert charset_at(text, text.index("font") + 1, "acme") is not None


def test_runs_end_at_code_and_at_other_values() -> None:
    text = "loop    lda #1\n        !byte 1,2,3,4,5,6,7,8\n        !byte <loop, >loop\n"
    found = charset_at(text, text.index("!byte 1"), "acme")
    assert found is not None and found.values == [1, 2, 3, 4, 5, 6, 7, 8]
    assert charset_at(text, 2, "acme") is None  # on an instruction
    assert charset_at("        !byte 1,2,3\n", 3, "acme") is None  # not a multiple of 8
    assert charset_at("        !byte 300,2,3,4,5,6,7,8\n", 3, "acme") is None  # not a byte
    # an indented word is an instruction, not a label
    two = "        !byte 1,2,3,4,5,6,7,8\n        rts\n        !byte 1,2,3,4,5,6,7,8\n"
    found = charset_at(two, 3, "acme")
    assert found is not None and len(found.values) == 8


def test_ca65_byt_and_kickassembler_comments() -> None:
    text = "font:\n    .byt $01,$02,$03,$04,$05,$06,$07,$08 ; one\n"
    found = charset_at(text, len(text) - 3, "ca65")
    assert found is not None and found.values == [1, 2, 3, 4, 5, 6, 7, 8]
    edits, _ = gfx.charset_edits(found, [0] * 2048)
    assert apply(text, edits) == "font:\n    .byt $00,$00,$00,$00,$00,$00,$00,$00 ; one\n"
    kick = "font:\n    .byte $01,$02,$03,$04,$05,$06,$07,$08 // one\n"
    edits, _ = gfx.charset_edits(charset_at(kick, len(kick) - 3, "kickass"), [0] * 2048)  # type: ignore[arg-type]
    assert apply(kick, edits) == "font:\n    .byte $00,$00,$00,$00,$00,$00,$00,$00 // one\n"


def test_an_unmarked_dotted_file_keeps_its_directive() -> None:
    """A 64tass data file with only .byte lines (no .cpu, no *=): the assembler is not
    known, the dialect is guessed from the directives, and writing back keeps ``.byte``
    even when the dialect said ACME (each block keeps the directive it was read with)."""
    text = "font\n        .byte $3c,$66,$6e,$6e,$60,$62,$3c,$00\n        .byte 1,2,3,4,5,6,7,8\n"
    assert gfx.guess_dialect(text) == "ca65"  # .byte, ; comments, name: labels (64tass too)
    assert gfx.guess_dialect("x\n  .byte 1 // a\n") == "kickass"
    assert gfx.guess_dialect("x\n  !by 1 ; a\n") == "acme"
    assert gfx.guess_dialect("  lda #1\n") == "acme"
    for dialect in ("acme", gfx.guess_dialect(text)):
        found = charset_at(text, text.index("$66"), dialect)
        assert found is not None
        edits, _ = gfx.charset_edits(found, [0xAA] * 2048)
        out = apply(text, edits)
        assert "!byte" not in out and out.count(".byte $aa,$aa") == 2, dialect
    # a new block in such a file: ".byte" with a colon label
    assert gfx.new_charset(gfx.guess_dialect(text), [0] * 2048, "set").split("\n")[1:3] == [
        "set:", "        .byte $00,$00,$00,$00,$00,$00,$00,$00  ; $00",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("line", "written"),
    [
        ("!byte %00111100,%01100110", "!byte %10101010,%10101010"),
        ("!BYTE $3C,$66", "!BYTE $AA,$AA"),
        ("!8 60, 102", "!8 170, 170"),
        ("!by\t$03,$0f", "!by\t$aa,$aa"),
    ],
)
def test_the_number_format_is_kept(line: str, written: str) -> None:
    rows = "\n".join(f"        {line}" for _ in range(4))  # 8 bytes
    found = charset_at(rows, 10, "acme")
    assert found is not None
    edits, _ = gfx.charset_edits(found, [0xAA] * 2048)
    assert apply(rows, edits) == "\n".join(f"        {written}" for _ in range(4))


def test_the_values_a_line_are_kept() -> None:
    """A charset of 16 bytes a line stays 16 a line (no notes added: it had none)."""
    text = "\n".join("    .byte " + ",".join(["$00"] * 16) for _ in range(4)) + "\n"
    found = charset_at(text, 5, "64tass")
    assert found is not None and len(found.values) == 64
    out = apply(text, gfx.charset_edits(found, [1] * 2048)[0])
    assert out == "\n".join("    .byte " + ",".join(["$01"] * 16) for _ in range(4)) + "\n"
    # C: decimal, 4 a line, the trailing comments stay
    c = "unsigned char f[] = {\n  1, 2, 3, 4, // a\n  // between\n  5, 6, 7, 8 /* b */\n};\n"
    found = charset_at(c, c.index("2,"), "c")
    assert found is not None
    out = apply(c, gfx.charset_edits(found, [9] * 2048)[0])
    assert (
        out
        == "unsigned char f[] = {\n  9, 9, 9, 9, // a\n  // between\n  9, 9, 9, 9, /* b */\n};\n"
    )


def test_one_segment_screens() -> None:
    lines = "\n".join("    .byte " + ",".join(["$20"] * 40) for _ in range(50))
    text = f"scr:\n{lines}\n"
    found = screen_at(text, 10, "64tass")
    assert found is not None and len(found.values) == 2000
    s = gfx.screen_of(found.values)
    assert s.chars == [32] * 1000 and s.colors == [0] * 1000 and s.border == gfx.DEFAULT_BORDER
    edits, _ = gfx.screen_edits(found, SCREEN)
    out = apply(text, edits)
    again = screen_at(out, 10, "64tass")
    assert again is not None and len(again.values) == 2000  # as it was: no border bytes
    assert gfx.screen_of(again.values).colors == SCREEN.colors
    # 1000 screen codes only: the colours are added
    only = "\n".join("    .byte " + ",".join(["$20"] * 40) for _ in range(25))
    found = screen_at(only, 5, "64tass")
    assert found is not None and gfx.screen_of(found.values).colors == [14] * 1000
    edits, _ = gfx.screen_edits(found, SCREEN)
    grown = apply(only, edits)
    assert len(screen_at(grown, 5, "64tass").values) == 2002  # type: ignore[union-attr]
    assert grown.count("; colours") == 1 and grown.endswith("$02,$00  ; border, background")
    # written again: the block keeps its lines, comment lines are not repeated
    again = screen_at(grown, 5, "64tass")
    assert again is not None
    twice = apply(grown, gfx.screen_edits(again, SCREEN)[0])
    assert twice == grown


def test_screen_comments_stay() -> None:
    rows = [f"    .byte {','.join(['$20'] * 40)}  ; row {r}" for r in range(25)]
    rows.insert(10, "; the middle")
    text = "scr:\n" + "\n".join(rows) + "\ncol:\n" + "\n".join(
        "    .byte " + ",".join(["$0e"] * 40) for _ in range(25)
    ) + "\n"  # fmt: skip
    found = screen_at(text, 10, "64tass")
    assert found is not None and len(found.segments) == 2
    out = apply(text, gfx.screen_edits(found, SCREEN)[0])
    assert "; row 0\n" in out and "; row 24\n" in out and "\n; the middle\n" in out
    assert out.count("; row") == 25 and "\ncol:\n" in out
    assert out.rstrip("\n").endswith("$02,$00  ; border, background")
    again = screen_at(out, 10, "64tass")
    assert again is not None and gfx.screen_of(again.values) == SCREEN


def test_c_arrays() -> None:
    text = (
        "/* font */\nconst unsigned char font[16] = {\n"
        "  0x3c, 0x66, 0156, 0b1, 60u, 0, 0, 0, // a\n"
        "  /* b */ 1, 2, 3, 4, 5, 6, 7, 8,\n};\nint x = 3;\n"
    )
    found = charset_at(text, text.index("0x66"), "c")
    assert found is not None and found.values[:5] == [0x3C, 0x66, 0o156, 1, 60]
    assert found.segments[0].declared == 16
    edits, count = gfx.charset_edits(found, [9] * 2048)
    out = apply(text, edits)
    assert count == 2 and out.endswith("};\nint x = 3;\n") and "0x09, 0x09" in out
    assert charset_at(text, text.index("font[") + 1, "c") is not None  # on the declaration
    assert charset_at(text, text.index("x = 3"), "c") is None
    assert charset_at('char s[] = {"ab"};', 13, "c") is None  # a string: not data
    assert charset_at("int f(void) { return 1, 2; }", 15, "c") is None  # not an array
    # a screen of 1000 only (declared): the colours are not written, and said so
    one = "unsigned char s[1000] = {" + ", ".join(["32"] * 1000) + "};\n"
    found = screen_at(one, 30, "c")
    assert found is not None
    edits, note = gfx.screen_edits(found, SCREEN)
    assert "colours not written" in note
    assert len(screen_at(apply(one, edits), 30, "c").values) == 1000  # type: ignore[union-attr]


def test_c_neighbouring_arrays() -> None:
    a = ", ".join(["32"] * 1000)
    b = ", ".join(["1"] * 1002)
    text = f"unsigned char s[] = {{{a}}};\n/* colours */\nunsigned char c[] = {{{b}}};\n"
    for probe in (30, text.index("colours") + len("colours */\nunsigned char c[] = {") + 2):
        found = screen_at(text, probe, "c")
        assert found is not None and len(found.segments) == 2
    assert screen_at(text, 30, "c").values[-2:] == [1, 1]  # type: ignore[union-attr]


def test_unique_names_and_dialect_words() -> None:
    assert gfx.unique_name("charset\n", "charset") == "charset2"
    assert gfx.unique_name("charsets\n", "charset") == "charset"
    assert gfx.directive("acme") == "!byte" and gfx.directive("ca65") == ".byte"
    assert gfx.new_screen("ca65", SCREEN, "title").splitlines()[1] == "title:"
    assert gfx.new_screen("acme", SCREEN, "title").splitlines()[1] == "title"


def test_numbers() -> None:
    assert [gfx.number(t) for t in ("$ff", "%101", "0x10", "12", "$100", "x", "", "$")] == [
        255, 5, 16, 12, None, None, None, None,
    ]  # fmt: skip
    assert gfx.number("017", c=True) == 15 and gfx.number("255u", c=True) == 255
    assert gfx.number("%1", c=True) is None and gfx.number("08", c=True) is None


def test_pathological_inputs_are_fast() -> None:
    """No quadratic scans: long lines, many commas, deep runs, unclosed comments."""
    big = [
        "!byte " + "," * 200_000,
        "        !byte $01" + ",$01" * 40_000,
        ("        !byte 1,2,3,4,5,6,7,8\n" * 5000),
        "x[] = {" + "/*" * 50_000,
        "a" * 300_000,
        ";" * 300_000,
        "\n" * 300_000,
        "char x[] = {" + "1," * 60_000 + "}",
    ]
    for text in big:
        t = time.perf_counter()
        for dialect in ("acme", "kickass", "c"):
            find(text, len(text) // 2, dialect)
        assert time.perf_counter() - t < 2.0, text[:20]


def test_rom_charset_from_a_vice_install(tmp_path: Path) -> None:
    """VICE's ROM next to the resolved emulator (a stand-in file; nothing is copied)."""
    top = tmp_path / "Cellar" / "vice" / "3.10"
    (top / "bin").mkdir(parents=True)
    exe = top / "bin" / "x64sc"
    exe.write_text("")
    assert gfx.find_chargen(exe) is None and gfx.find_chargen(None) is None
    roms = top / "share" / "vice" / "C64"
    roms.mkdir(parents=True)
    (roms / "chargen-906143-02.bin").write_bytes(bytes(4096))  # another ROM: not used
    (roms / "chargen").write_bytes(bytes(100))  # wrong size
    assert gfx.find_chargen(exe) is None
    fake = bytes(range(256)) * 16
    (roms / "chargen-901225-01.bin").write_bytes(fake)
    link = tmp_path / "bin" / "x64sc"
    link.parent.mkdir()
    try:
        link.symlink_to(exe)
        via = link
    except OSError:  # no symbolic links (Windows without the right)
        via = exe
    path = gfx.find_chargen(via)
    assert path == roms / "chargen-901225-01.bin"
    upper, lower = gfx.read_chargen(path)  # type: ignore[misc]
    assert upper == list(fake[:2048]) and lower == list(fake[2048:])
    # the Windows zip: bin\x64sc.exe and C64\chargen
    win = tmp_path / "GTK3VICE-3.8-win64"
    (win / "bin").mkdir(parents=True)
    (win / "C64").mkdir()
    (win / "C64" / "chargen").write_bytes(fake)
    assert gfx.find_chargen(win / "bin" / "x64sc.exe") == win / "C64" / "chargen"


def test_message_checks() -> None:
    assert gfx.byte_list([0, 255], 2) == [0, 255]
    assert gfx.byte_list([0, 256], 2) is None
    assert gfx.byte_list([0, True], 2) is None
    assert gfx.byte_list([0, 1.0], 2) is None
    assert gfx.byte_list((0, 1), 2) is None
    assert gfx.byte_list([0, 1], 3) is None
    assert gfx.byte_list([16], 1, 15) is None
    assert gfx.small_int(15, 0, 15) == 15 and gfx.small_int(16, 0, 15) is None
    assert gfx.small_int(False, 0, 15) is None and gfx.small_int("1", 0, 15) is None


@pytest.mark.skipif(shutil.which("x64sc") is None, reason="VICE is not installed")
def test_the_installed_vices_rom() -> None:
    """The real ROM, read where it is: the space is empty, the reverse space full."""
    from c64_asm import assemblers as asm

    exe = asm.find_program("x64sc")
    path = gfx.find_chargen(exe)
    if path is None:
        pytest.skip("this VICE ships no C64 character ROM (some Linux packages leave it out)")
    sets = gfx.read_chargen(path)
    assert sets is not None
    upper, lower = sets
    assert len(upper) == len(lower) == 2048
    assert upper[32 * 8 : 33 * 8] == [0] * 8 and upper[160 * 8 : 161 * 8] == [0xFF] * 8
    assert upper != lower
