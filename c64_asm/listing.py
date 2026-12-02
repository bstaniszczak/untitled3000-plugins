"""Which source line each address came from: the assembler's listing (ACME ``--report``,
64tass ``-L --line-numbers``) read into a :class:`SourceMap` — for breakpoints on lines and
for showing where the program stopped."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

_ACME_SOURCE = re.compile(r"^; \*+ Source: (.*\S)\s*$")
_ACME_LINE = re.compile(r"^\s*(\d+)\s+([0-9a-f]{4})\s+([0-9a-f.]+)\s", re.IGNORECASE)
_TASS_SOURCE = re.compile(r"^:?\d*+\s*+;\*++\s++Processing (?:input )?file: (.*\S)\s*$")
_TASS_LINE = re.compile(r"^(\d+)\s+([.>])([0-9a-f]{4})\s", re.IGNORECASE)


@dataclass
class SourceMap:
    """``address[(path, line)]`` — the first code byte of a 1-based source line;
    ``line_of[address]`` — the line an instruction starts on."""

    address: dict[tuple[str, int], int] = field(default_factory=dict)
    line_of: dict[int, tuple[str, int]] = field(default_factory=dict)
    # every address of a line is in line_of (ld65's debug file): no looking back
    exact: bool = False

    def add(self, path: str, line: int, addr: int) -> None:
        self.address.setdefault((path, line), addr)
        self.line_of.setdefault(addr, (path, line))

    def nearest_line(self, pc: int, back: int = 64) -> tuple[str, int] | None:
        """The line of ``pc``, else of the closest address before it (inside an
        instruction, or code the listing does not show); with ``exact`` only ``pc``'s."""
        if self.exact:
            return self.line_of.get(pc)
        for a in range(pc, max(pc - back, -1), -1):
            if a in self.line_of:
                return self.line_of[a]
        return None


def _norm(base: Path, name: str) -> str:
    p = Path(name)
    return os.path.normcase(str((p if p.is_absolute() else base / p).resolve()))


def parse_acme_report(text: str, base: Path) -> SourceMap:
    out = SourceMap()
    current: str | None = None
    for raw in text.splitlines():
        m = _ACME_SOURCE.match(raw)
        if m:
            current = _norm(base, m.group(1))
            continue
        m = _ACME_LINE.match(raw)
        if m and current is not None:
            out.add(current, int(m.group(1)), int(m.group(2), 16))
    return out


def parse_tass_listing(text: str, base: Path) -> SourceMap:
    out = SourceMap()
    current: str | None = None
    for raw in text.splitlines():
        m = _TASS_SOURCE.match(raw)
        if m:
            current = _norm(base, m.group(1))
            continue
        m = _TASS_LINE.match(raw)
        if m and current is not None and m.group(2) == ".":  # "." code, ">" data
            out.add(current, int(m.group(1)), int(m.group(3), 16))
    return out


def norm_path(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))
