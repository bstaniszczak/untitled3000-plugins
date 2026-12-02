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
    assert count == 5 and out.startswith("*= $2000\nfont    !byte $ff")  # the label stays
    assert out.endswith("\nafter\n        rts\n")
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
    kick = "font:\n    .byte $01,$02,$03,$04,$05,$06,$07,$08 // one\n"
    edits, _ = gfx.charset_edits(charset_at(kick, len(kick) - 3, "kickass"), [0] * 2048)  # type: ignore[arg-type]
    assert "// $00" in apply(kick, edits) and ".byte $00" in apply(kick, edits)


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
    assert len(screen_at(apply(only, edits), 5, "64tass").values) == 2002  # type: ignore[union-attr]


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
