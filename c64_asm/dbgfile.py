"""ld65's debug file (``--dbgfile``, version 2): which C and assembly lines each address came
from, the C functions and the global variables — for breakpoints on C lines, showing where
the program stopped, stepping by C lines and the Variables view.

The format is line based: ``<record>\\t<key>=<value>,<key>=<value>…`` with records
``file``, ``line`` (``type=1``: a C line, else an assembly line; ``span=a+b``), ``span``
(``seg``, ``start`` relative to the segment, ``size``), ``seg`` (``start``), ``scope``
(a C function is a ``.proc`` scope named ``_name`` with its ``span``), ``sym`` (labels:
``val``, ``seg``, maybe ``size``) and ``csym`` (C symbols). Unknown records and keys are
skipped, so newer files read too.
"""

from __future__ import annotations

import bisect
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .listing import SourceMap

MAX_DBG = 32 * 1024 * 1024
MAX_VARIABLES = 256
MAX_VARIABLE_SIZE = 256
# segments that hold variables; cc65's own zero page variables (sp, ptr1 …) are imported, so
# they have no value in the program's modules and are not listed
DATA_SEGMENTS = {"DATA", "BSS", "RODATA", "ZEROPAGE", "ZP"}


@dataclass(frozen=True)
class Function:
    name: str  # the C name (no leading _)
    start: int
    end: int  # exclusive


@dataclass(frozen=True)
class Variable:
    name: str  # the C name (no leading _)
    address: int
    size: int
    segment: str


@dataclass
class DebugInfo:
    """``c_lines[(path, line)]`` — the address ranges ``[start, end)`` of a C line (normalised
    path, 1-based line); ``asm_lines`` the same for assembly lines of the program's own
    ``.s`` files; ``functions`` the C functions; ``variables`` the global and static
    variables (also of ``.s`` files: exported labels in data segments)."""

    c_lines: dict[tuple[str, int], list[tuple[int, int]]] = field(default_factory=dict)
    asm_lines: dict[tuple[str, int], list[tuple[int, int]]] = field(default_factory=dict)
    functions: list[Function] = field(default_factory=list)
    variables: list[Variable] = field(default_factory=list)

    def source_map(self) -> SourceMap:
        """Breakpoint addresses (the first address of each line) and, for every address a C
        line covers, that line (the smallest range that holds it); assembly lines where no C
        line is. Exact: an address outside them has no line (library code)."""
        smap = SourceMap(exact=True)
        for lines in (self.c_lines, self.asm_lines):
            for key, ranges in lines.items():
                smap.address.setdefault(key, min(a for a, _ in ranges))
        for lines in (self.asm_lines, self.c_lines):  # C lines last: they win
            best: dict[int, tuple[int, tuple[str, int]]] = {}  # address -> (size, line)
            for key, ranges in lines.items():
                for a, b in ranges:
                    for addr in range(max(a, 0), min(b, 0x10000)):
                        if addr not in best or b - a < best[addr][0]:
                            best[addr] = (b - a, key)
            smap.line_of.update({addr: key for addr, (_, key) in best.items()})
        return smap

    def line_table(self) -> dict[str, Any]:
        """What the debugger backend steps by: ``ranges`` ``[start, end, line id]`` of the C
        lines, the first address of each (``starts``) and the C functions ``[start, end]``."""
        ranges: list[list[int]] = []
        starts: set[int] = set()
        for n, (_key, spans) in enumerate(sorted(self.c_lines.items())):
            for a, b in spans:
                ranges.append([a, b, n])
                starts.add(a)
        return {
            "ranges": sorted(ranges),
            "starts": sorted(starts),
            "functions": sorted([f.start, f.end] for f in self.functions),
        }


_RECORD = re.compile(r"^(\w+)\s+(.*)$")


_FIELD = re.compile(r'(?<!\w)(\w+)=("(?:[^"\\]|\\.)*+"|[^,]*+)')


def _fields(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _FIELD.finditer(text):
        value = m.group(2)
        out[m.group(1)] = value[1:-1] if value.startswith('"') else value
    return out


def _int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value, 0)
    except ValueError:
        return None


def _ids(value: str | None) -> list[int]:
    if not value:
        return []
    return [int(x) for x in value.split("+") if x.isascii() and x.isdigit()]


def norm(base: Path, name: str) -> str:
    p = Path(name)
    return os.path.normcase(str((p if p.is_absolute() else base / p).resolve()))


def inside(path: str, folder: str | None) -> bool:
    """Whether ``path`` is ``folder`` or under it (not on another Windows drive)."""
    if folder is None:
        return False
    try:
        return os.path.commonpath([folder, path]) == folder
    except ValueError:  # another drive, or one relative and one absolute
        return False


def parse(text: str, base: Path, *, skip: Path | None = None) -> DebugInfo:
    """``text`` of a debug file; relative file names are taken from ``base`` (the folder the
    build ran in). Lines of files that do not exist (the library's modules) and of files
    under ``skip`` (the build's own generated assembly) are left out."""
    files: dict[int, str] = {}
    spans: dict[int, tuple[int, int, int]] = {}  # id -> seg, start, size
    segs: dict[int, tuple[str, int, int]] = {}  # id -> name, start, size
    lines: list[tuple[int, int, int, list[int]]] = []  # file, line, type, spans
    scopes: list[dict[str, str]] = []
    syms: list[dict[str, str]] = []
    for raw in text.splitlines():
        m = _RECORD.match(raw)
        if m is None:
            continue
        kind, rest = m.group(1), m.group(2)
        if kind not in ("file", "span", "seg", "line", "scope", "sym"):
            continue
        f = _fields(rest)
        ident = _int(f.get("id"))
        if ident is None:
            continue
        if kind == "file" and "name" in f:
            files[ident] = f["name"]
        elif kind == "span":
            seg, start, size = _int(f.get("seg")), _int(f.get("start")), _int(f.get("size"))
            if seg is not None and start is not None and size is not None:
                spans[ident] = (seg, start, size)
        elif kind == "seg":
            start, size = _int(f.get("start")), _int(f.get("size"))
            if start is not None:
                segs[ident] = (f.get("name", ""), start, size or 0)
        elif kind == "line":
            fid, line = _int(f.get("file")), _int(f.get("line"))
            if fid is not None and line is not None and f.get("span"):
                lines.append((fid, line, _int(f.get("type")) or 0, _ids(f.get("span"))))
        elif kind == "scope":
            scopes.append(f)
        else:
            syms.append(f)

    def where(span_id: int) -> tuple[int, int] | None:
        sp = spans.get(span_id)
        if sp is None or sp[0] not in segs or sp[2] <= 0:
            return None
        start = segs[sp[0]][1] + sp[1]
        return start, start + sp[2]

    skip_real = os.path.normcase(os.path.realpath(skip)) if skip is not None else None
    usable: dict[int, str | None] = {}

    def path_of(fid: int) -> str | None:
        if fid not in usable:
            name = files.get(fid)
            path = norm(base, name) if name else None
            if path is not None and (not os.path.isfile(path) or inside(path, skip_real)):
                path = None
            usable[fid] = path
        return usable[fid]

    info = DebugInfo()
    for fid, line, typ, span_ids in lines:
        path = path_of(fid)
        if path is None:
            continue
        ranges = [r for r in (where(s) for s in span_ids) if r is not None]
        if not ranges:
            continue
        target = info.c_lines if typ == 1 else info.asm_lines
        target.setdefault((path, line), []).extend(ranges)
    for key in list(info.c_lines) + list(info.asm_lines):
        lines_of = info.c_lines if key in info.c_lines else info.asm_lines
        lines_of[key] = sorted(set(lines_of[key]))

    sym_by_name = {s.get("name", ""): s for s in syms}
    for sc in scopes:
        name = sc.get("name", "")
        if sc.get("type") != "scope" or not name.startswith("_"):
            continue
        ranges = [r for r in (where(s) for s in _ids(sc.get("span"))) if r is not None]
        if not ranges:
            sym = sym_by_name.get(name)
            val, size = _int((sym or {}).get("val")), _int((sym or {}).get("size"))
            if val is None or not size:
                continue
            ranges = [(val, val + size)]
        info.functions.append(Function(name[1:], min(a for a, _ in ranges),
                                       max(b for _, b in ranges)))  # fmt: skip
    info.functions.sort(key=lambda f: f.start)
    info.variables = _variables(syms, segs, spans)
    return info


def _variables(
    syms: list[dict[str, str]],
    segs: dict[int, tuple[str, int, int]],
    spans: dict[int, tuple[int, int, int]],
) -> list[Variable]:
    """Labels ``_name`` in data segments: C globals and file statics (function statics are
    ``Lxxxx`` labels and stay out). Their size: the label's ``size``, else a span of that
    segment starting there (cc65 makes one per variable), else up to the next label."""
    labels: list[tuple[int, str, int, int | None]] = []  # address, name, seg, size
    all_addrs: dict[int, list[int]] = {}
    for s in syms:
        seg, val = _int(s.get("seg")), _int(s.get("val"))
        if seg is None or val is None or s.get("type") != "lab":
            continue
        all_addrs.setdefault(seg, []).append(val)
        name = s.get("name", "")
        if seg in segs and segs[seg][0] in DATA_SEGMENTS and name.startswith("_"):
            labels.append((val, name, seg, _int(s.get("size"))))
    span_sizes: dict[tuple[int, int], int] = {}  # (seg, address) -> the smallest span there
    for seg, start, size in spans.values():
        if seg in segs and size > 0:
            addr = segs[seg][1] + start
            span_sizes[(seg, addr)] = min(size, span_sizes.get((seg, addr), size))
    for seg in all_addrs:
        all_addrs[seg] = sorted(set(all_addrs[seg]))
    out: list[Variable] = []
    seen: set[tuple[str, int]] = set()
    for addr, name, seg, size in sorted(labels):
        if (name, addr) in seen:
            continue
        seen.add((name, addr))
        if not size:
            size = span_sizes.get((seg, addr))
        if not size:
            _name, seg_start, seg_size = segs[seg]
            later = all_addrs[seg]
            i = bisect.bisect_right(later, addr)
            end = later[i] if i < len(later) else seg_start + seg_size
            size = max(1, end - addr)
        out.append(Variable(name[1:], addr, min(size, MAX_VARIABLE_SIZE), segs[seg][0]))
        if len(out) >= MAX_VARIABLES:
            break
    return out


def read(path: Path, base: Path, *, skip: Path | None = None) -> DebugInfo:
    """Read and parse a debug file (in a worker thread: it can be big); over
    :data:`MAX_DBG` raises ``ValueError``."""
    size = path.stat().st_size
    if size > MAX_DBG:
        raise ValueError(
            f"{path.name} is {size // (1024 * 1024)} MB, over the "
            f"{MAX_DBG // (1024 * 1024)} MB a debug file may have"
        )
    return parse(path.read_text(encoding="utf-8", errors="replace"), base, skip=skip)


def format_value(data: bytes) -> str:
    """A variable's bytes as the pane shows them (the debug file has no C types): a number
    for 1 and 2 bytes (little endian, signed too when it differs), else the bytes, with the
    number for 4 (a long) and the text of a longer one."""
    if len(data) in (1, 2):
        value = int.from_bytes(data, "little")
        signed = int.from_bytes(data, "little", signed=True)
        text = f"{value} (${value:0{len(data) * 2}X})"
        return text + (f", signed {signed}" if signed != value else "")
    shown = data[:16].hex(" ") + (" …" if len(data) > 16 else "")
    if len(data) == 4:
        return f"{shown} (as a long: {int.from_bytes(data, 'little', signed=True)})"
    text = "".join(chr(b) if 0x20 <= b < 0x7F else "." for b in data[:32])
    return f'{shown}  "{text}"' if data else ""
