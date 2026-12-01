"""Choosing the assembler, its command line and messages, and VICE's command line."""

from __future__ import annotations

from pathlib import Path

import pytest

from c64_asm import assemblers as asm

WHICH = {"acme": "/bin/acme", "64tass": "/bin/64tass", "java": "/bin/java"}


@pytest.mark.parametrize(
    ("text", "which", "want"),
    [
        ('!to "x.prg", cbm\n', {}, "acme"),
        ("  !byte 1\n", {}, "acme"),
        ("BasicUpstart2(start)\n", {}, "kickass"),
        ("// hello\nlda #1\n", {}, "kickass"),
        ('  .cpu "6502"\n', {}, "64tass"),
        ("lda #1\n", {"64tass": "/bin/64tass"}, "64tass"),
        ("lda #1\n", {}, None),
    ],
)
def test_detect(text: str, which: dict, want: str | None) -> None:
    assert asm.detect(text, asm.Settings(), which) == want
    assert asm.detect(text, asm.Settings(assembler="kickass"), which) == "kickass"


def test_plans(tmp_path: Path) -> None:
    src = tmp_path / "game.asm"
    b = asm.plan("acme", src, asm.Settings(extra=["-DX=1"]), WHICH)
    assert isinstance(b, asm.Build) and b.prg == tmp_path / "build" / "game.prg"
    assert b.argv == [
        "/bin/acme",
        "--format",
        "cbm",
        "--outfile",
        str(b.prg),
        "--vicelabels",
        str(b.labels),
        "--report",
        str(b.listing),
        "-DX=1",
        str(src),
    ]
    b = asm.plan("64tass", src, asm.Settings(output_dir=str(tmp_path / "out")), WHICH)
    assert isinstance(b, asm.Build) and b.prg == tmp_path / "out" / "game.prg"
    assert "--cbm-prg" in b.argv and "--vice-labels" in b.argv
    assert (
        asm.plan("kickass", src, asm.Settings(), WHICH)
        == "KickAssembler needs its jar (setting c64_asm.kickass_jar)"
    )
    b = asm.plan("kickass", src, asm.Settings(kickass_jar="/k/KickAss.jar"), WHICH)
    assert isinstance(b, asm.Build) and b.argv[:4] == [
        "/bin/java",
        "-jar",
        "/k/KickAss.jar",
        str(src),
    ]
    assert asm.plan("acme", src, asm.Settings(), {}).startswith("ACME not found")  # type: ignore[union-attr]


def test_messages() -> None:
    acme = (
        "Error - File game.asm, line 12 (Zone <untitled>): Value not defined (foo).\n"
        "Warning - File lib/x.asm, line 3: Label name starts with a shift-space character.\n"
        "Serious error - File game.asm, line 1 (Zone <untitled>): Cannot open input file.\n"
        "Warning - File game.asm, line 1 (Zone <untitled>): Output file already chosen.\n"
    )
    assert asm.parse_messages("acme", acme) == [
        asm.Message("game.asm", 12, 0, "error", "Value not defined (foo)."),
        asm.Message(
            "lib/x.asm", 3, 0, "warning", "Label name starts with a shift-space character."
        ),
        asm.Message("game.asm", 1, 0, "error", "Cannot open input file."),
    ]
    tass = "game.asm:7:9: error: not defined symbol 'foo'\ngame.asm:2:1: warning: unused\n"
    assert [m.line for m in asm.parse_messages("64tass", tass)] == [7, 2]
    kick = "Error: Unknown symbol 'foo'\nat line 5, column 9 in game.asm\n\n"
    assert asm.parse_messages("kickass", kick) == [
        asm.Message("game.asm", 5, 9, "error", "Unknown symbol 'foo'")
    ]


def test_vice_argv(tmp_path: Path) -> None:
    prg, labels = tmp_path / "g.prg", tmp_path / "g.vs"
    assert asm.vice_argv("/v/x64sc", prg, labels, []) == [
        "/v/x64sc",
        "-autostartprgmode",
        "1",
        str(prg),
    ]
    labels.write_text("al C:0810 .start\n")
    assert asm.vice_argv("/v/x64sc", prg, labels, ["-warp"]) == [
        "/v/x64sc",
        "-autostartprgmode",
        "1",
        "-warp",
        "-moncommands",
        str(labels),
        str(prg),
    ]
