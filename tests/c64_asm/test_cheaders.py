"""The header index: prototypes with the comment under them, macros and their values,
register structs laid out (unions, nested and array members), on small headers written
here in cc65's style; and the user's real cc65 headers when installed."""

from __future__ import annotations

from pathlib import Path

import pytest

from c64_asm import cheaders

MACHINE_H = """\
#ifndef _MACHINE_H
#define _MACHINE_H

/* Colours */
#define COLOR_BLACK   0x00
#define COLOR_BLUE    0x06            /* the default border */
#define COLOR_NAVY    COLOR_BLUE
#define SCREEN_RAM    ((unsigned char*)0x0400)
#define CHIP          (*(struct __chip*)0xD000)
#define TWICE(x)      ((x) * 2)

#include <_chip.h>

#endif
"""
CHIP_H = """\
struct __chip {
    union {
        struct {
            unsigned char   a_x;            /* A, X position */
            unsigned char   a_y;            /* A, Y position */
        };
        struct {
            unsigned char   x;              /* X position */
            unsigned char   y;              /* Y position */
        } pos[2];
    };
    unsigned char           ctrl;           /* Control register */
    unsigned int            timer;          /* A 16-bit timer */
    unsigned char           colors[4];      /* Colours */
    unsigned char*          ptr;            /* A pointer */
    unsigned char           last;           /* The last one */
};
"""
IO_H = """\
void __fastcall__ say (const char* s);
/* Print a string
** at the cursor.
*/

unsigned char __fastcall__ pick (unsigned char a,
                                 unsigned char b);
/* Choose one */

/* A heading, not a comment for wait() */
void wait (void);

int printf (const char* format, ...);

typedef void (*handler) (void);
void (*callback) (void);
#define say(s) _say(s)
"""


def index_of(*headers: tuple[str, str]) -> cheaders.Index:
    index = cheaders.Index()
    sizes: dict[str, int] = {}
    for name, text in headers:
        cheaders.parse_header(text, name, index, sizes)
    return index


def test_prototypes_and_their_comments() -> None:
    index = index_of(("io.h", IO_H))
    say = index.lookup("say")
    assert say is not None and say.kind == "function"  # the prototype wins over the macro
    assert say.signature == "void __fastcall__ say (const char* s);"
    assert say.doc == "Print a string at the cursor." and say.header == "io.h"
    pick = index.lookup("pick")
    assert pick is not None and pick.signature.startswith("unsigned char __fastcall__ pick (")
    assert pick.doc == "Choose one"
    wait = index.lookup("wait")
    assert wait is not None and wait.doc == ""  # a comment above is a heading
    assert index.lookup("printf") is not None
    assert index.lookup("handler") is None and index.lookup("callback") is None


def test_macros_and_values() -> None:
    index = index_of(("machine.h", MACHINE_H), ("_chip.h", CHIP_H))
    blue = index.lookup("COLOR_BLUE")
    assert blue is not None and blue.value == 6 and blue.doc == "the default border"
    assert index.lookup("COLOR_BLACK").value == 0  # type: ignore[union-attr]
    assert index.lookup("SCREEN_RAM").value == 0x0400  # type: ignore[union-attr]
    assert index.lookup("TWICE").signature == "#define TWICE(x) ((x) * 2)"  # type: ignore[union-attr]
    assert index.lookup("_MACHINE_H") is None  # include guards stay out
    assert index.bases == {"CHIP": ("__chip", 0xD000)}


def test_struct_layout() -> None:
    index = index_of(("machine.h", MACHINE_H), ("_chip.h", CHIP_H))
    fields = index.structs["__chip"]
    offsets = {k: f.offset for k, f in fields.items()}
    assert offsets == {
        "a_x": 0, "a_y": 1, "pos": 0, "pos.x": 0, "pos.y": 1,
        "ctrl": 4, "timer": 5, "colors": 7, "ptr": 11, "last": 13,
    }  # fmt: skip
    assert fields["ctrl"].doc == "Control register"
    assert index.field_at("CHIP", "last") == (0xD00D, "The last one", "struct __chip")
    assert index.field_at("CHIP", "nope") is None and index.field_at("NOPE", "x") is None


def test_completion_and_markdown() -> None:
    index = index_of(("io.h", IO_H), ("machine.h", MACHINE_H))
    assert [e.name for e in index.complete("co")] == ["COLOR_BLACK", "COLOR_BLUE", "COLOR_NAVY"]
    md = cheaders.markdown(index.lookup("say"))  # type: ignore[arg-type]
    assert md.startswith("```c\nvoid __fastcall__ say") and "*io.h* (cc65)" in md


def test_build_reads_the_c64_headers_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cheaders, "C64_HEADERS", ("machine.h", "_chip.h"))
    monkeypatch.setattr(cheaders, "LIBRARY_HEADERS", ("io.h", "missing.h", "big.h"))
    monkeypatch.setattr(cheaders, "MAX_HEADER_SIZE", 2000)
    (tmp_path / "machine.h").write_text(MACHINE_H)
    (tmp_path / "_chip.h").write_text(CHIP_H)
    (tmp_path / "io.h").write_text(IO_H)
    (tmp_path / "big.h").write_text("void huge (void);\n" + " " * 3000)
    (tmp_path / "other.h").write_text("#define COLOR_BLUE 99\n")  # another machine's
    index = cheaders.build(tmp_path)
    assert index.headers == 3
    assert index.lookup("COLOR_BLUE").value == 6  # type: ignore[union-attr]
    assert index.lookup("COLOR_NAVY").value == 6  # type: ignore[union-attr] # through COLOR_BLUE
    assert index.lookup("huge") is None and index.field_at("CHIP", "ctrl") is not None


INSTALLED = Path("/opt/homebrew/share/cc65/include")
OTHERS = [Path("/usr/share/cc65/include"), Path("/usr/local/share/cc65/include")]


def installed() -> Path | None:
    return next((p for p in [INSTALLED, *OTHERS] if (p / "c64.h").is_file()), None)


@pytest.mark.skipif(installed() is None, reason="cc65's headers are not installed")
def test_the_real_headers() -> None:
    include = installed()
    assert include is not None
    index = cheaders.build(include)
    cputs = index.lookup("cputs")
    assert cputs is not None and cputs.header == "conio.h" and "cputs" in cputs.signature
    assert cputs.doc  # cc65's comment under the prototype
    assert index.lookup("COLOR_BLUE").value == 6  # type: ignore[union-attr] # the C64's, not Atari's
    assert index.field_at("VIC", "bordercolor")[0] == 0xD020  # type: ignore[index]
    assert index.field_at("SID", "amp")[0] == 0xD418  # type: ignore[index]
    assert index.field_at("CIA2", "pra")[0] == 0xDD00  # type: ignore[index]
    assert index.lookup("joy_read") is not None and index.lookup("PEEK") is not None


def test_array_counts_with_non_ascii_or_huge_digits() -> None:
    assert cheaders._count("spr[8]") == ("spr", 8)
    assert cheaders._count("spr[²]") is None  # "²".isdigit(), int("²") raises
    assert cheaders._count("spr[" + "9" * 5000 + "]") is None
