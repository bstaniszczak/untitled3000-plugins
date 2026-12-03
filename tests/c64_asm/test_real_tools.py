"""The real ACME / 64tass when installed (skipped otherwise): the command lines build a
.prg with VICE labels, and the messages of a broken file are read."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from c64_asm import assemblers as asm

ACME_OK = (
    '!to "border.prg", cbm\n*= $0801\n'
    "!byte $0c,$08,$0a,$00,$9e,$32,$30,$36,$31,$00,$00,$00\n"
    "BORDER = $d020\nstart   inc BORDER\n        jmp start\n"
)
TASS_OK = (
    '        * = $0801\n        .word (+), 2005\n        .null $9e, format("%d", start)\n'
    "+       .word 0\nstart   inc $d020\n        jmp start\n"
)


def build(kind: asm.Kind, tmp_path: Path, name: str, text: str) -> tuple[asm.Build, int, str]:
    src = tmp_path / name
    src.write_text(text)
    which = {n: shutil.which(n) for n in ("acme", "64tass")}
    b = asm.plan(kind, src, asm.Settings(), which)
    assert isinstance(b, asm.Build)
    b.prg.parent.mkdir(exist_ok=True)
    p = subprocess.run(b.argv, capture_output=True, text=True, cwd=tmp_path, timeout=60)
    return b, p.returncode, p.stdout + p.stderr


@pytest.mark.skipif(shutil.which("acme") is None, reason="ACME is not installed")
def test_acme(tmp_path: Path) -> None:
    b, code, out = build("acme", tmp_path, "border.asm", ACME_OK)
    assert code == 0 and b.prg.read_bytes()[:2] == b"\x01\x08"  # the load address $0801
    assert b.labels is not None and ".start" in b.labels.read_text()
    assert asm.parse_messages("acme", out) == []
    b, code, out = build("acme", tmp_path, "bad.asm", "*= $0801\nstart   sta BORDR\n")
    assert code != 0
    (m,) = asm.parse_messages("acme", out)
    assert (m.line, m.severity, m.text) == (2, "error", "Value not defined (BORDR).")


@pytest.mark.skipif(shutil.which("64tass") is None, reason="64tass is not installed")
def test_64tass(tmp_path: Path) -> None:
    b, code, out = build("64tass", tmp_path, "tass.asm", TASS_OK)
    assert code == 0 and b.prg.read_bytes()[:2] == b"\x01\x08"
    assert b.labels is not None and ".start" in b.labels.read_text()
    b, code, out = build("64tass", tmp_path, "bad.asm", "* = $0801\nstart lda #1\n  sta nope\n")
    assert code != 0
    (m,) = asm.parse_messages("64tass", out)
    assert (m.line, m.col, m.text) == (3, 7, "not defined symbol 'nope'")


@pytest.mark.skipif(shutil.which("acme") is None, reason="ACME is not installed")
def test_acme_symbol_list_directive_writes_nothing_outside(tmp_path: Path) -> None:
    """!sl "../escape.txt" in a source: the plugin's --symbollist wins, no file appears."""
    folder = tmp_path / "proj"
    folder.mkdir()
    b, code, out = build("acme", folder, "sl.asm", ACME_OK + '!sl "../escape.txt"\n')
    assert code == 0 and not (tmp_path / "escape.txt").exists()
    assert b.symbols is not None and b.symbols.exists()
    assert asm.parse_messages("acme", out) == []
