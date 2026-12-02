"""Sprites and disk images: reading the 63 bytes of a sprite from selected ``!byte`` /
``.byte`` lines, writing them back one row per line (binary, so the shape shows in the
code), and the ``c1541`` command line for a ``.d64`` with the program on it."""

from __future__ import annotations

import re
from pathlib import Path

SPRITE_BYTES = 63  # 24 x 21 pixels, 3 bytes a row (a 64th padding byte is allowed)
_VALUE = re.compile(
    r"(?<![\w$%])(\$[0-9A-Fa-f]{1,2}|%[01]{1,8}|0x[0-9A-Fa-f]{1,2}|\d{1,3})(?![\w])"
)
_DIRECTIVE = re.compile(r"[!.](?:byte|by|08|db|char)\b", re.IGNORECASE)


def parse_bytes(text: str) -> list[int]:
    """The byte values of the data lines in ``text`` (``!byte`` / ``.byte`` / ``.db``; other
    lines and comments are skipped)."""
    out: list[int] = []
    for line in text.splitlines():
        code = re.split(r";|//", line, maxsplit=1)[0]
        m = _DIRECTIVE.search(code)
        if not m:
            continue
        for v in _VALUE.findall(code[m.end() :]):
            if v.startswith("$"):
                n = int(v[1:], 16)
            elif v.startswith("%"):
                n = int(v[1:], 2)
            elif v.lower().startswith("0x"):
                n = int(v[2:], 16)
            else:
                n = int(v)
            if n <= 0xFF:
                out.append(n)
    return out


def sprite_from(text: str) -> list[int] | None:
    data = parse_bytes(text)
    if len(data) in (SPRITE_BYTES, SPRITE_BYTES + 1):
        return data[:SPRITE_BYTES]
    return None


def format_sprite(data: list[int], directive: str = "!byte", indent: str = "        ") -> str:
    """21 lines of 3 bytes in binary (``!byte %00111100,%00000000,%00000000``)."""
    if len(data) != SPRITE_BYTES or any(not 0 <= b <= 0xFF for b in data):
        raise ValueError(f"a sprite has {SPRITE_BYTES} bytes")
    rows = []
    for r in range(21):
        row = data[r * 3 : r * 3 + 3]
        rows.append(f"{indent}{directive} " + ",".join(f"%{b:08b}" for b in row))
    return "\n".join(rows) + "\n"


def directive_for(kind: str | None) -> str:
    return ".byte" if kind in ("64tass", "kickass", "ca65") else "!byte"


def disk_name(source: Path) -> str:
    """A 16-character upper-case disk / file name from the file's name."""
    name = re.sub(r"[^A-Za-z0-9 ._-]", "", source.stem).strip() or "PROGRAM"
    return name[:16].lower()


def c1541_argv(c1541: str, prg: Path, d64: Path, name: str, disk_id: str = "01") -> list[str]:
    return [c1541, "-format", f"{name},{disk_id}", "d64", str(d64), "-attach", str(d64),
            "-write", str(prg), name]  # fmt: skip
