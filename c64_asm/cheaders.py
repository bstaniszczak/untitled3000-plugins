"""The cc65 library as the installed headers describe it: functions (the prototype and the
comment cc65 puts under it), macros and constants (``COLOR_BLUE``, ``VIC``), and the layout
of the register structs (``struct __vic2``), so ``VIC.bordercolor`` is known to be $D020.

Read at run time from the user's cc65 install (``include/*.h``), in a worker thread, with
caps on the number and size of the files; nothing of cc65's is copied into the plugin. Not
a C parser: enough of the headers' regular layout for hovers and completion.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field
from pathlib import Path

MAX_HEADERS = 300
MAX_HEADER_SIZE = 1024 * 1024
MAX_ENTRIES = 20000
MAX_COMPLETIONS = 400
# What is read, in this order (the first definition of a name wins): the C64's own header
# and the register structs it includes, the Commodore one, then the target-independent
# library. The other machines' headers (atari.h, c128.h …) define the same names
# differently and stay out.
C64_HEADERS = ("c64.h", "_vic2.h", "_sid.h", "_6526.h", "cbm.h", "cbm_filetype.h")
LIBRARY_HEADERS = (
    "conio.h", "stdio.h", "stdlib.h", "string.h", "ctype.h", "peekpoke.h", "6502.h",
    "cc65.h", "joystick.h", "tgi.h", "mouse.h", "em.h", "serial.h", "pen.h", "time.h",
    "errno.h", "assert.h", "setjmp.h", "stdarg.h", "stddef.h", "stdint.h", "stdbool.h",
    "limits.h", "inttypes.h", "iso646.h", "fcntl.h", "unistd.h", "dirent.h", "signal.h",
    "locale.h", "dbg.h", "device.h", "dio.h", "modload.h", "o65.h", "zlib.h", "lz4.h",
    "accelerator.h", "cbm_petscii_charmap.h", "cbm_screen_charmap.h", "_heap.h",
)  # fmt: skip
# words before "(" that are not a function's name
NOT_NAMES = {"__fastcall__", "__cdecl__", "__near__", "__far__", "if", "while", "sizeof"}


@dataclass(frozen=True)
class Entry:
    name: str
    kind: str  # "function" or "macro"
    signature: str  # the prototype, or "#define NAME value"
    doc: str  # the header's comment for it
    header: str  # e.g. "conio.h"
    value: int | None = None  # a macro's number (COLOR_BLUE: 6, COLOR_RAM: 0xD800)


@dataclass(frozen=True)
class Field:
    offset: int
    doc: str


@dataclass
class Index:
    entries: dict[str, Entry] = field(default_factory=dict)
    structs: dict[str, dict[str, Field]] = field(default_factory=dict)  # name -> path -> field
    bases: dict[str, tuple[str, int]] = field(default_factory=dict)  # VIC -> (__vic2, 0xD000)
    headers: int = 0

    def lookup(self, name: str) -> Entry | None:
        """The entry; a macro naming another one (``COLOR_PURPLE`` → ``COLOR_VIOLET``) gets
        that one's value."""
        entry = self.entries.get(name)
        target = entry
        for _ in range(4):
            if target is None or target.kind != "macro" or target.value is not None:
                break
            words = target.signature.split(" ", 2)
            target = self.entries.get(words[2].strip()) if len(words) == 3 else None
        if (
            entry is not None
            and entry.value is None
            and target is not None
            and target.value is not None
        ):
            return Entry(entry.name, entry.kind, entry.signature, entry.doc, entry.header,
                         target.value)  # fmt: skip
        return entry

    def complete(self, prefix: str) -> list[Entry]:
        """Entries starting with ``prefix`` (case-insensitive), at most
        :data:`MAX_COMPLETIONS`."""
        low = prefix.lower()
        out = [e for n, e in self.entries.items() if n.lower().startswith(low)]
        out.sort(key=lambda e: e.name.lower())
        return out[:MAX_COMPLETIONS]

    def field_at(self, base: str, path: str) -> tuple[int, str, str] | None:
        """``VIC`` + ``bordercolor`` → (0xD020, the field's comment, ``struct __vic2``)."""
        where = self.bases.get(base)
        if where is None:
            return None
        fields = self.structs.get(where[0], {})
        f = fields.get(path)
        if f is None:
            return None
        return where[1] + f.offset, f.doc, f"struct {where[0]}"


# -- one header -----------------------------------------------------------------------------------
@dataclass
class _Text:
    code: str  # the header with its comments blanked out (same offsets)
    comments: list[tuple[int, int, str]]  # (start, end, text)
    line_starts: list[int]

    def line(self, pos: int) -> int:
        return bisect.bisect_right(self.line_starts, pos) - 1


def _split(text: str) -> _Text:
    code = list(text)
    comments: list[tuple[int, int, str]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j + 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            comments.append((i, j, text[i:j]))
            for k in range(i, j):
                if code[k] != "\n":
                    code[k] = " "
            i = j
        elif text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            comments.append((i, j, text[i:j]))
            for k in range(i, j):
                code[k] = " "
            i = j
        else:
            i += 1
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    return _Text("".join(code), comments, starts)


def _clean_comment(text: str) -> str:
    if text.startswith("//"):
        return text[2:].strip()
    body = text[2:-2] if text.endswith("*/") else text[2:]
    lines = [re.sub(r"^\s*\*+\s?", "", ln).rstrip() for ln in body.splitlines()]
    return " ".join(ln.strip() for ln in lines if ln.strip()).strip()


def _doc_near(t: _Text, end: int) -> str:
    """The comment on the declaration's last line or right under it — cc65's style
    (``void cputs (const char* s);`` then ``/* Output a NUL-terminated string … */``). A
    comment above is usually a group's heading, so it is not taken."""
    last = t.line(end)
    for c in t.comments:
        if c[0] >= end and t.line(c[0]) in (last, last + 1):
            if t.code[end : c[0]].strip() in ("", ";"):
                return _clean_comment(c[2])
            break
        if c[0] >= end:
            break
    return ""


_DEFINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+(\w+)(\([^)]*\))?[ \t]*(.*)$", re.M)
_BASE = re.compile(
    r"^\(\s*\*\s*\(\s*(?:volatile\s+)?struct\s+(\w+)\s*\*\s*\)\s*(0[xX][0-9A-Fa-f]+|\d+)\s*\)$"
)
_POINTER = re.compile(r"^\(\s*\([^()]*\*\s*\)\s*(0[xX][0-9A-Fa-f]+|\d+)\s*\)$")
_NUMBER = re.compile(r"^\(?\s*(0[xX][0-9A-Fa-f]+|\d+)[uUlL]*\s*\)?$")


def _number(text: str) -> int | None:
    m = _NUMBER.match(text.strip()) or _POINTER.match(text.strip())
    return int(m.group(1), 0) if m else None


def _macros(t: _Text, header: str, index: Index) -> None:
    for m in _DEFINE.finditer(t.code):
        name, args, value = m.group(1), m.group(2), m.group(3).strip()
        if value.endswith("\\"):  # continued lines: the first one is enough to show
            value = value[:-1].rstrip() + " …"
        if name.startswith("_") or (not value and not args):
            continue  # include guards, internals
        base = _BASE.match(value)
        if base:
            index.bases.setdefault(name, (base.group(1), int(base.group(2), 0)))
        doc = next(
            (_clean_comment(c[2]) for c in t.comments if m.start() <= c[0] <= m.end()), ""
        )  # the comment on the #define's line
        sig = f"#define {name}{args or ''} {value}".rstrip()
        entry = Entry(name, "macro", sig, doc, header, None if args else _number(value))
        index.entries.setdefault(name, entry)


def _statements(code: str) -> list[tuple[int, int, str]]:
    """Top-level statements (``;`` at brace depth 0) outside preprocessor lines, with their
    offsets; the text inside braces is dropped (struct bodies, inline functions)."""
    out: list[tuple[int, int, str]] = []
    depth = 0
    start = None
    i, n = 0, len(code)
    buf: list[str] = []
    while i < n:
        if (i == 0 or code[i - 1] == "\n") and code[i:].lstrip(" \t").startswith("#"):
            j = i
            while True:  # a preprocessor line, with its continuations
                j = code.find("\n", j)
                if j < 0:
                    j = n
                    break
                if code[j - 1] != "\\":
                    break
                j += 1
            i = j
            continue
        ch = code[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(depth - 1, 0)
        elif depth == 0:
            if ch == ";":
                if start is not None:
                    out.append((start, i, "".join(buf)))
                start, buf = None, []
            elif not ch.isspace() or start is not None:
                if start is None:
                    start = i
                buf.append(ch)
        i += 1
    return out


def _functions(t: _Text, header: str, index: Index) -> None:
    for _start, end, text in _statements(t.code):
        flat = " ".join(text.split())
        if flat.startswith(("typedef", "struct ", "union ", "enum ")):
            continue
        # the name is the word right before the first "(", after a return type
        m = re.match(r"^([^(]*?)\b(\w+)\s*\(", flat)
        if m is None or not m.group(1).strip() or m.group(2) in NOT_NAMES:
            continue
        name = m.group(2)
        if name.startswith("_") or not re.match(r"[A-Za-z]", flat):
            continue
        doc = _doc_near(t, end + 1)
        index.entries.setdefault(name, Entry(name, "function", flat + ";", doc, header))


_TYPE_SIZES = (("long", 4), ("char", 1), ("short", 2), ("int", 2), ("unsigned", 2), ("signed", 2))


def _members(body: str, offset: int) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    depth, start = 0, 0
    for i, ch in enumerate(body):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == ";" and depth == 0:
            if body[start:i].strip():
                out.append((offset + start, body[start:i]))
            start = i + 1
    return out


def _count(declarator: str) -> tuple[str, int] | None:
    m = re.fullmatch(r"(\w+)\s*+((?:\[\s*+\w+\s*+\]\s*+)*)", declarator.strip())
    if m is None:
        return None
    count = 1
    for dim in re.findall(r"\[\s*(\w+)\s*\]", m.group(2)):
        if not (dim.isascii() and dim.isdigit() and len(dim) <= 6):
            return None
        count *= int(dim)
    return m.group(1), count


def _layout(
    t: _Text, body: str, offset: int, union: bool, sizes: dict[str, int]
) -> tuple[int, dict[str, Field]] | None:
    """The size of a struct / union body and its fields' offsets (nested anonymous members
    flattened, named ones as ``name.field``); None when a member's size is unknown."""
    fields: dict[str, Field] = {}
    at = size = 0
    for pos, text in _members(body, offset):
        stripped = text.strip()
        lead = len(text) - len(text.lstrip())
        m = re.match(r"(struct|union)\s*(\w+)?\s*\{", stripped)
        if m:
            open_at = text.index("{")
            depth, close_at = 0, -1
            for k in range(open_at, len(text)):
                depth += (text[k] == "{") - (text[k] == "}")
                if depth == 0:
                    close_at = k
                    break
            if close_at < 0:
                return None
            inner = _layout(t, text[open_at + 1 : close_at], pos + open_at + 1,
                            m.group(1) == "union", sizes)  # fmt: skip
            if inner is None:
                return None
            isize, ifields = inner
            rest = text[close_at + 1 :].strip()
            name_count = _count(rest) if rest else None
            count = name_count[1] if name_count else 1
            prefix = f"{name_count[0]}." if name_count else ""
            if name_count:
                fields[name_count[0]] = Field(at, "")
            for k, f in ifields.items():
                fields[prefix + k] = Field(at + f.offset, f.doc)
            msize = isize * count
        else:
            decls = [d.strip() for d in stripped.split(",")]
            # the last name and its [dimensions] (a word start: no rescan from inside a word)
            first = _LAST_DECLARATOR.search(decls[0])
            if first is None:
                return None
            type_text = decls[0][: first.start()]
            type_words = re.findall(r"\w+", type_text)
            if "*" in type_text:
                unit = 2
            elif type_words[:1] == ["struct"] and len(type_words) > 1:
                if type_words[1] not in sizes:
                    return None
                unit = sizes[type_words[1]]
            else:
                unit = next((n for w, n in _TYPE_SIZES if w in type_words), 0)
                if not unit:
                    return None
            names = [first.group(1) + first.group(2), *[d.replace("*", " ") for d in decls[1:]]]
            msize = 0
            for d in names:
                nc = _count(d)
                if nc is None:
                    return None
                name_pos = pos + lead + max(stripped.find(nc[0]), 0)
                line = t.line(name_pos)
                doc = next((_clean_comment(c[2]) for c in t.comments
                            if c[0] > name_pos and t.line(c[0]) == line), "")  # fmt: skip
                fields[nc[0]] = Field(at + (0 if union else msize), doc)
                if union:
                    msize = max(msize, unit * nc[1])
                else:
                    msize += unit * nc[1]
        if union:
            size = max(size, msize)
        else:
            at += msize
    return (size if union else at), fields


_LAST_DECLARATOR = re.compile(r"(?<!\w)(\w+)\s*+((?:\[[^\[\]]*\]\s*+)*)\Z")
_STRUCT = re.compile(r"\bstruct\s+(\w+)\s*\{")


def _structs(t: _Text, index: Index, sizes: dict[str, int]) -> None:
    for m in _STRUCT.finditer(t.code):
        name = m.group(1)
        if name in index.structs:
            continue  # the first definition (cc65's own mode comes first in its headers)
        open_at = m.end() - 1
        depth, close_at = 0, -1
        for k in range(open_at, len(t.code)):
            depth += (t.code[k] == "{") - (t.code[k] == "}")
            if depth == 0:
                close_at = k
                break
        if close_at < 0:
            continue
        laid = _layout(t, t.code[open_at + 1 : close_at], open_at + 1, False, sizes)
        if laid is not None:
            sizes[name] = laid[0]
            index.structs[name] = laid[1]


def parse_header(text: str, header: str, index: Index, sizes: dict[str, int]) -> None:
    t = _split(text)
    _functions(t, header, index)  # a prototype wins over a macro of that name
    _macros(t, header, index)
    _structs(t, index, sizes)


def build(include: Path) -> Index:
    """The index of the C64's headers in ``include`` (:data:`C64_HEADERS`, then
    :data:`LIBRARY_HEADERS`; in a worker thread). Missing headers are skipped, as are files
    over :data:`MAX_HEADER_SIZE`."""
    index = Index()
    sizes: dict[str, int] = {}
    files = [include / name for name in (*C64_HEADERS, *LIBRARY_HEADERS)][:MAX_HEADERS]
    for path in files:
        try:
            if not path.is_file() or path.stat().st_size > MAX_HEADER_SIZE:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        parse_header(text, path.name, index, sizes)
        index.headers += 1
        if len(index.entries) > MAX_ENTRIES:
            break
    return index


def markdown(entry: Entry) -> str:
    parts = [f"```c\n{entry.signature}\n```"]
    if entry.doc:
        parts.append(entry.doc)
    parts.append(f"*{entry.header}* (cc65)")
    return "\n\n".join(parts)
