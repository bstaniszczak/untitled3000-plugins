"""Character sets and text screens in the source, for the charset and screen editors.

* **Finding the data at the caret** (:func:`find_asm`, :func:`find_c`): the run of byte
  lines around the caret (``!byte`` / ``!by`` / ``!8`` for ACME, ``.byte`` for 64tass,
  KickAssembler and ca65, ``.byt`` / ``.db`` too) or a C array initializer
  (``unsigned char charset[] = {...};``). Label lines split a run into *segments*: a screen
  may be ``screen`` + 1000 screen codes and ``colors`` + 1000 colours. Only literal values
  (``$3c``, ``%00111100``, ``0x3c``, ``60``) are read; a line with anything else ends the run.
* **Writing it back** (:func:`charset_edits`, :func:`screen_edits`): replacements of each
  segment's text in the segment's own :class:`Layout` (the directive it was read with, the
  number format of its first value, the values on each line, each line's indent and
  trailing comment, the comment-only lines between data lines; label lines between
  segments and the label on a segment's first line stay), and new blocks
  (:func:`new_charset`, :func:`new_screen`) in the file's dialect (:func:`guess_dialect`
  when the assembler is not known).
* **The ROM character set** (:func:`find_chargen`): read from the user's VICE install, next
  to the resolved emulator (VICE ships ``C64/chargen-901225-01.bin`` or ``C64/chargen``);
  never copied into the plugin.
* **Checking the pages' messages** (:func:`byte_list`, :func:`small_int`).

Layouts: a charset is 8 bytes a character, 1 to 256 characters. A screen is 1000 screen
codes (40 x 25, row by row), then 1000 colours (colour RAM), then the border and the
background colour: 2002 bytes; blocks of 1000 or 2000 bytes are read too. Everything here
is pure (no editor, no threads) and capped: the plugin hands in a slice of the text around
the caret (:data:`WINDOW`).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import opcodes as op

CHAR_BYTES = 8
MAX_CHARS = 256
CHARSET_BYTES = CHAR_BYTES * MAX_CHARS
COLS, ROWS = 40, 25
CELLS = COLS * ROWS
SCREEN_SIZES = (CELLS, 2 * CELLS, 2 * CELLS + 2)
DEFAULT_COLOR = 14  # light blue: the C64's text after power-on
DEFAULT_BORDER, DEFAULT_BACKGROUND = 14, 6
WINDOW = 256 * 1024  # characters of the text on each side of the caret that are looked at
MAX_LINES = 2600  # lines of a run on each side of the caret (a charset in binary: 2048)
MAX_VALUES = 4 * CHARSET_BYTES  # values read from one run (a screen is 2002)
MAX_HEADER = 400  # characters of a C declaration before its "{"
MAX_GAP = 600  # characters between two C arrays read as one screen
ROM_SIZE = 4096  # the C64's character ROM: upper case / graphics, then lower / upper case
ROM_NAMES = ("chargen-901225-01.bin", "chargen", "chargen.bin", "chargen.rom")
DIALECTS = ("acme", "64tass", "kickass", "ca65", "c")

_DIRECTIVE = re.compile(r"(?<![\w.!])[!.](?:byte|byt|by|08|8|db|char)(?![\w.])", re.IGNORECASE)
_LABEL = re.compile(r"[A-Za-z_@.][\w.@]*:?")
_IDENT = re.compile(r"[A-Za-z_]\w*")


@dataclass(frozen=True)
class Layout:
    """How a block was written, so that writing it back looks like the original: the
    directive as written (``!byte``, ``.BYTE``, ``!8``; "" for C), the number format of its
    first value, the separator, the values on each data line, each data line's indent and
    trailing comment, and the blank / comment-only lines between data lines."""

    directive: str = ""
    after: str = " "  # between the directive and the first value
    radix: str = "$"  # "$", "%", "0x", "0X", "0b", "0B" or "" (decimal)
    upper: bool = False  # hex digits in upper case
    width: int = 2  # digits, zero-padded
    sep: str = ","
    counts: tuple[int, ...] = ()  # values on each data line
    indents: tuple[str, ...] = ()  # the text before each data line's directive / values
    tails: tuple[str, ...] = ()  # the text after each data line's values (its comment)
    between: tuple[tuple[str, ...], ...] = ()  # lines after data line i, before line i + 1
    comment: str = ""  # the comment mark used in the block, "" if none


def fresh_layout(dialect: str) -> Layout:
    """The layout of a new block: lower case hex, ``$`` (``0x`` in C)."""
    if dialect == "c":
        return Layout(radix="0x", sep=", ")
    return Layout(directive=directive(dialect))


@dataclass(frozen=True)
class Segment:
    """Data lines between labels (or one C array): ``start`` / ``end`` are the offsets of
    the text that is replaced when writing back (from the first line's directive to the end
    of the last data line, its comment included; for C the inside of the braces)."""

    start: int
    end: int
    values: tuple[int, ...]
    indent: str = "        "
    declared: int | None = None  # C: the array's size in its declaration ([] or none: None)
    layout: Layout | None = None  # None: a new block's layout


@dataclass(frozen=True)
class Found:
    """The data at the caret: its segments (one, or two for a screen) and the dialect."""

    segments: tuple[Segment, ...]
    dialect: str

    @property
    def values(self) -> list[int]:
        return [v for s in self.segments for v in s.values]

    @property
    def start(self) -> int:
        return self.segments[0].start

    @property
    def end(self) -> int:
        return self.segments[-1].end


# -- numbers ---------------------------------------------------------------------------------
def number(token: str, *, c: bool = False) -> int | None:
    """A literal byte value (``$3c``, ``%00111100``, ``0x3c``, ``0b1``, ``60``, a C octal
    ``074``), or None."""
    t = token.strip()
    if c:
        t = t.rstrip("uU")
    if not t or len(t) > 12:
        return None
    try:
        if t[0] == "$":
            n = int(t[1:], 16) if _is_digits(t[1:], 16) else None
        elif t[0] == "%" and not c:
            n = int(t[1:], 2) if _is_digits(t[1:], 2) else None
        elif t[:2] in ("0x", "0X"):
            n = int(t[2:], 16) if _is_digits(t[2:], 16) else None
        elif t[:2] in ("0b", "0B"):
            n = int(t[2:], 2) if _is_digits(t[2:], 2) else None
        elif c and len(t) > 1 and t[0] == "0":
            n = int(t[1:], 8) if _is_digits(t[1:], 8) else None
        else:
            n = int(t) if _is_digits(t, 10) else None
    except ValueError:
        return None
    return n if n is not None and 0 <= n <= 0xFF else None


_DIGITS = {2: frozenset("01"), 8: frozenset("01234567"), 10: frozenset("0123456789"),
           16: frozenset("0123456789abcdefABCDEF")}  # fmt: skip


def _is_digits(s: str, base: int) -> bool:
    return bool(s) and all(ch in _DIGITS[base] for ch in s)


def number_style(tokens: list[str], *, c: bool = False) -> tuple[str, bool, int]:
    """The format of the first of ``tokens`` (the values of a block's first line):
    ``(radix, upper case hex, width)``. A C octal or suffixed value gives ``0x``."""
    first = tokens[0].strip() if tokens else ""
    radix, digits = ("0x", "") if c else ("$", "")
    for prefix in ("$", "%", "0x", "0X", "0b", "0B"):
        if first.startswith(prefix) and not (c and prefix in ("$", "%")):
            radix, digits = prefix, first[len(prefix) :]
            break
    else:
        if _is_digits(first, 10) and not (c and len(first) > 1 and first[0] == "0"):
            return "", False, 0
    if radix[-1:] in "xX$":
        letters = "".join(ch for t in tokens for ch in t.strip()[len(radix) :] if ch.isalpha())
        upper = bool(letters) and letters.isupper()
        width = len(digits) if _is_digits(digits, 16) else 2
    else:
        upper, width = False, len(digits) if _is_digits(digits, 2) else 8
    return radix, upper, max(1, min(width, 8))


def _format(v: int, lay: Layout) -> str:
    if lay.radix == "":
        return str(v)
    if lay.radix in ("%", "0b", "0B"):
        return f"{lay.radix}{v:0{lay.width}b}"
    digits = f"{v:0{lay.width}x}"
    return lay.radix + (digits.upper() if lay.upper else digits)


# -- assembly --------------------------------------------------------------------------------
def _code_of(line: str, dialect: str) -> str:
    """The line without its comment (``;``, and ``//`` for KickAssembler)."""
    cut = line.find(";")
    if dialect == "kickass" or cut < 0:
        slash = line.find("//")
        if slash >= 0 and (cut < 0 or slash < cut):
            cut = slash
    return line if cut < 0 else line[:cut]


def _classify(line: str, dialect: str) -> tuple[str, int, tuple[int, ...]]:
    """``("data", directive column, values)``, ``("blank", ...)`` (empty or a comment),
    ``("label", ...)``, ``("labeled", directive column, values)`` (a label and data) or
    ``("other", ...)``."""
    code = _code_of(line, dialect)
    stripped = code.strip()
    if not stripped:
        return "blank", 0, ()
    m = _DIRECTIVE.search(code)
    if m is not None:
        before = code[: m.start()]
        values: list[int] = []
        for part in code[m.end() :].split(","):
            n = number(part)
            if n is None:
                return "other", 0, ()
            values.append(n)
        if not before.strip():
            return "data", m.start(), tuple(values)
        if _LABEL.fullmatch(before.strip()) and _is_label(before.strip(), before):
            return "labeled", m.start(), tuple(values)
        return "other", 0, ()
    if _LABEL.fullmatch(stripped) and _is_label(stripped, code):
        return "label", 0, ()
    return "other", 0, ()


def _is_label(word: str, code: str) -> bool:
    if word.endswith(":"):
        return len(word) > 1
    if code[:1].isspace() or word[0] == ".":
        return False  # an indented word is an instruction / macro, a .word a directive
    return word.upper() not in op.INSTRUCTIONS


@dataclass
class _Open:
    start: int
    end: int
    values: list[int]
    indent: str  # "" until a line without a label gives one
    first: str  # the first data line (its directive and number format)
    counts: list[int] = field(default_factory=list)
    indents: list[str] = field(default_factory=list)
    tails: list[str] = field(default_factory=list)
    between: list[tuple[str, ...]] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)  # lines since the last data line
    mark: str = ""


def _mark_of(text: str) -> str:
    """The comment mark that starts a comment in ``text`` (the part after the code)."""
    semi, slash = text.find(";"), text.find("//")
    if slash >= 0 and (semi < 0 or slash < semi):
        return "//"
    return ";" if semi >= 0 else ""


def _asm_layout(cur: _Open, dialect: str) -> Layout:
    code = _code_of(cur.first, dialect)
    m = _DIRECTIVE.search(code)
    if m is None:  # cannot happen: the line was read as data
        return fresh_layout(dialect)
    rest = code[m.end() :]
    after = rest[: len(rest) - len(rest.lstrip())] or " "
    tokens = rest.split(",")
    radix, upper, width = number_style(tokens)
    sep = ", " if any(t.startswith(" ") for t in tokens[1:]) else ","
    return Layout(m.group(0), after, radix, upper, width, sep, tuple(cur.counts),
                  tuple(cur.indents), tuple(cur.tails), tuple(cur.between), cur.mark)  # fmt: skip


def find_asm(
    text: str, pos: int, dialect: str = "acme", base: int = 0
) -> tuple[list[Segment], int] | None:
    """The segments of the run of byte lines around ``pos`` in ``text`` and the index of
    the caret's segment (the one below a label line or blank line the caret is on), or
    None. A run is data, blank, comment and label lines; label lines (and a label in front
    of a data line) start a new segment. Offsets are ``base`` + offsets into ``text``."""
    pos = max(0, min(pos, len(text)))
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    caret = (start, text[start : len(text) if end < 0 else end].rstrip("\r"))
    if _classify(caret[1], dialect)[0] == "other":
        return None
    above: list[tuple[int, str]] = []
    a = start
    while a > 0 and len(above) < MAX_LINES:
        b = text.rfind("\n", 0, a - 1) + 1
        line = text[b : a - 1].rstrip("\r")
        if _classify(line, dialect)[0] == "other":
            break
        above.append((b, line))
        a = b
    below: list[tuple[int, str]] = []
    b = end + 1
    while end >= 0 and len(below) < MAX_LINES:
        e = text.find("\n", b)
        line = text[b : len(text) if e < 0 else e].rstrip("\r")
        if _classify(line, dialect)[0] == "other":
            break
        below.append((b, line))
        if e < 0:
            break
        b = e + 1
    lines = [*reversed(above), caret, *below]
    segments: list[Segment] = []
    cur: _Open | None = None
    caret_segment = 0
    total = 0

    def close() -> None:
        nonlocal cur
        if cur is not None:
            indent = cur.indent or "        "
            layout = _asm_layout(cur, dialect)
            segments.append(
                Segment(base + cur.start, base + cur.end, tuple(cur.values), indent, None, layout)
            )
            cur = None

    for i, (off, line) in enumerate(lines):
        kind, col, values = _classify(line, dialect)
        if kind in ("label", "labeled"):
            close()
        if kind == "blank" and cur is not None:
            cur.pending.append(line)
            cur.mark = cur.mark or _mark_of(line)
        if kind in ("data", "labeled"):
            total += len(values)
            if total > MAX_VALUES:
                return None
            plain = kind == "data"
            code = _code_of(line, dialect).rstrip()
            tail = line[len(code) :]
            if cur is None:
                cur = _Open(off + col, off + len(line), list(values),
                            line[:col] if plain else "", line[col:])  # fmt: skip
            else:
                cur.end = off + len(line)
                cur.values.extend(values)
                if plain and not cur.indent:
                    cur.indent = line[:col]
                cur.between.append(tuple(cur.pending))
                cur.pending = []
            cur.counts.append(len(values))
            cur.indents.append(line[:col] if plain else "")
            cur.tails.append(tail)
            cur.mark = cur.mark or _mark_of(tail)
        if i == len(above):
            caret_segment = len(segments)
    close()
    if not segments:
        return None
    return segments, min(caret_segment, len(segments) - 1)


# -- C ---------------------------------------------------------------------------------------
def _strip_c_comments(text: str) -> str | None:
    """``text`` with ``/* */`` and ``//`` comments blanked (None: an unclosed comment or a
    string / character literal, which a data array does not have)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'":
            return None
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            e = text.find("*/", i + 2)
            if e < 0:
                return None
            out.append(" ")
            i = e + 2
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            e = text.find("\n", i)
            out.append(" ")
            i = n if e < 0 else e
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _c_header(text: str, brace: int) -> tuple[int, int | None] | None:
    """For the ``{`` at ``brace``: where its declaration starts (after the previous ``;``,
    ``}`` or ``{``) and its declared size, if it is ``... name[N] = {`` / ``name[] = {``."""
    lo = max(0, brace - MAX_HEADER)
    stop = max(text.rfind(";", lo, brace), text.rfind("}", lo, brace), text.rfind("{", lo, brace))
    if stop < 0 and lo > 0:
        return None
    head = _strip_c_comments(text[stop + 1 : brace])
    if head is None:
        return None
    # drop preprocessor lines (#include ... before the first declaration)
    head = "\n".join(ln for ln in head.split("\n") if not ln.lstrip().startswith("#")).strip()
    if not head.endswith("="):
        return None
    head = head[:-1].rstrip()
    if not head.endswith("]") or "[" not in head:
        return None
    open_at = head.rfind("[")
    size_text = head[open_at + 1 : -1].strip()
    declared: int | None = None
    if size_text:
        if not _is_digits(size_text, 10) or len(size_text) > 6:
            return None
        declared = int(size_text)
    words = head[:open_at].replace("*", " ").split()
    if not words or not all(_IDENT.fullmatch(w) for w in words):
        return None
    return stop + 1, declared


def _c_values(text: str) -> tuple[int, ...] | None:
    body = _strip_c_comments(text)
    if body is None:
        return None
    parts = [p.strip() for p in body.split(",")]
    if parts and not parts[-1]:
        parts.pop()  # a trailing comma
    if len(parts) > MAX_VALUES:
        return None
    values: list[int] = []
    for p in parts:
        n = number(p, c=True)
        if n is None:
            return None
        values.append(n)
    return tuple(values)


def _c_array(text: str, brace: int) -> tuple[Segment, int] | None:
    """The array whose ``{`` is at ``brace``: its segment and where its declaration starts."""
    close = text.find("}", brace)
    if close < 0 or "{" in text[brace + 1 : close]:
        return None
    header = _c_header(text, brace)
    if header is None:
        return None
    values = _c_values(text[brace + 1 : close])
    if values is None:
        return None
    layout = _c_layout(text[brace + 1 : close])
    return Segment(brace + 1, close, values, "    ", header[1], layout), header[0]


def _c_tail(line: str) -> int:
    """Where the comment that ends ``line`` starts (with the blanks before it), or
    ``len(line)`` when the line does not end in a comment."""
    slash = line.find("//")
    if slash < 0:
        end = line.rstrip()
        if not end.endswith("*/"):
            return len(line)
        slash = end.rfind("/*", 0, len(end) - 2)
        if slash < 0 or "*/" in end[slash + 2 : -2]:
            return len(line)
    return len(line[:slash].rstrip())


def _c_layout(body: str) -> Layout:
    """The layout of a C initializer: the number format, the values on each line, each
    line's indent and trailing comment, comment-only lines between them. A comment in front
    of a line's values or across lines is not kept (the format and the counts still are)."""
    counts: list[int] = []
    indents: list[str] = []
    tails: list[str] = []
    between: list[tuple[str, ...]] = []
    pending: list[str] = []
    tokens: list[str] = []
    keep = True
    for raw in body.split("\n"):
        line = raw.rstrip("\r")
        code = _strip_c_comments(line)
        if code is None:
            keep = False
            break
        parts = [p for p in (q.strip() for q in code.split(",")) if p]
        if not parts:
            if line.strip() and counts:
                pending.append(line)
            continue
        cut = _c_tail(line)
        before = line[:cut]
        if "/*" in before or "//" in before:
            keep = False
        if counts:
            between.append(tuple(pending))
            pending = []
        tokens = tokens or parts
        counts.append(len(parts))
        indents.append(line[: len(line) - len(line.lstrip())])
        tails.append(line[cut:])
    radix, upper, width = number_style(tokens, c=True)
    sep = ", " if ", " in body or not counts else ","
    if not keep:
        return Layout("", " ", radix, upper, width, sep, tuple(counts))
    return Layout("", " ", radix, upper, width, sep, tuple(counts), tuple(indents),
                  tuple(tails), tuple(between), "")  # fmt: skip


def find_c(text: str, pos: int, base: int = 0) -> tuple[list[Segment], int] | None:
    """The C array initializer around ``pos`` (or on the caret's line after it), with the
    arrays declared right before and after it (``screen[] = {...}; colors[] = {...};``),
    and the index of the caret's array; None if the caret is not in one."""
    pos = max(0, min(pos, len(text)))
    brace = text.rfind("{", 0, pos)
    if brace >= 0 and "}" in text[brace:pos]:
        brace = -1
    if brace < 0:
        line_end = text.find("\n", pos)
        brace = text.find("{", pos, len(text) if line_end < 0 else line_end)
        if brace < 0:
            return None
    found = _c_array(text, brace)
    if found is None:
        return None
    arrays: list[Segment] = [found[0]]
    caret_index = 0
    # the one before: "...}" ";" right before this declaration
    decl_start = found[1]
    before = text[max(0, decl_start - MAX_GAP) : decl_start].rstrip()
    if before.endswith(";") and before[:-1].rstrip().endswith("}"):
        close = max(0, decl_start - MAX_GAP) + len(before[:-1].rstrip()) - 1
        open_at = text.rfind("{", max(0, close - 8 * MAX_VALUES), close)
        prev = _c_array(text, open_at) if open_at >= 0 else None
        if prev is not None and prev[0].end == close:
            arrays.insert(0, prev[0])
            caret_index = 1
    # the one after: "};" then a declaration with "= {"
    after_close = found[0].end + 1
    semi = text.find(";", after_close, after_close + MAX_GAP)
    if semi >= 0 and not text[after_close:semi].strip():
        nxt = text.find("{", semi, semi + MAX_GAP)
        if nxt >= 0 and ";" not in text[semi + 1 : nxt] and "}" not in text[semi + 1 : nxt]:
            following = _c_array(text, nxt)
            if following is not None and following[1] == semi + 1:
                arrays.append(following[0])
    shifted = [
        Segment(s.start + base, s.end + base, s.values, s.indent, s.declared, s.layout)
        for s in arrays
    ]
    return shifted, caret_index


# -- picking a charset / screen ----------------------------------------------------------------
def pick_charset(segments: list[Segment], index: int, dialect: str) -> Found | None:
    """The caret's segment as a charset: 8 to 2048 bytes, a multiple of 8."""
    seg = segments[index]
    n = len(seg.values)
    if n == 0 or n % CHAR_BYTES or n > CHARSET_BYTES:
        return None
    return Found((seg,), dialect)


def pick_screen(segments: list[Segment], index: int, dialect: str) -> Found | None:
    """The caret's segment as a screen (1000, 2000 or 2002 bytes), or it with the segment
    after (1000 screen codes, then 1000 / 1002 colours) or before it (the caret in the
    colours)."""
    sizes = [len(s.values) for s in segments]
    if (
        index + 1 < len(segments)
        and sizes[index] == CELLS
        and sizes[index + 1] in (CELLS, CELLS + 2)
    ):
        return Found((segments[index], segments[index + 1]), dialect)
    if index > 0 and sizes[index - 1] == CELLS and sizes[index] in (CELLS, CELLS + 2):
        return Found((segments[index - 1], segments[index]), dialect)
    if sizes[index] in SCREEN_SIZES:
        return Found((segments[index],), dialect)
    return None


@dataclass(frozen=True)
class Screen:
    chars: list[int]
    colors: list[int]
    border: int = DEFAULT_BORDER
    background: int = DEFAULT_BACKGROUND


def screen_of(values: list[int]) -> Screen:
    """A screen from 1000, 2000 or 2002 bytes (colours default to light blue)."""
    chars = list(values[:CELLS])
    colors = [v & 0x0F for v in values[CELLS : 2 * CELLS]] or [DEFAULT_COLOR] * CELLS
    if len(values) >= 2 * CELLS + 2:
        return Screen(chars, colors, values[2 * CELLS] & 0x0F, values[2 * CELLS + 1] & 0x0F)
    return Screen(chars, colors)


def charset_of(values: list[int]) -> list[int]:
    """2048 bytes: ``values`` padded with empty characters."""
    return list(values[:CHARSET_BYTES]) + [0] * (CHARSET_BYTES - min(len(values), CHARSET_BYTES))


# -- writing ---------------------------------------------------------------------------------
def directive(dialect: str) -> str:
    return "!byte" if dialect == "acme" else ".byte"


def guess_dialect(text: str) -> str:
    """The dialect to write in when the assembler is not known (no setting, no marker in
    the file): ``!byte`` lines around give ACME; ``.byte`` lines give KickAssembler when the
    text has ``//`` comments and no ``;``, else ca65's way (``.byte``, ``;`` comments,
    ``name:`` labels), which 64tass reads too. No data directive at all: ACME, the
    plugin's default."""
    m = _DIRECTIVE.search(text)
    if m is None or m.group(0).startswith("!"):
        return "acme"
    if "//" in text and ";" not in text:
        return "kickass"
    return "ca65"


def comment(dialect: str) -> str:
    return "//" if dialect in ("kickass", "c") else ";"


def _hex(v: int, dialect: str) -> str:
    return f"0x{v:02x}" if dialect == "c" else f"${v:02x}"


# what a block is written from: data (values, values a line, a note for each line) or a
# comment line
Row = tuple[list[int], int, list[str]] | str


def _lines(rows: list[Row], dialect: str, indent: str, lay: Layout) -> list[str]:
    """The lines of ``rows`` in the layout ``lay``: data line *i* has the original line
    *i*'s count of values, indent and comment (a line past the original ones: the row's
    values a line, ``indent`` and its note), and the original's comment lines between data
    lines stay between the same data lines."""
    c = dialect == "c"
    mark = lay.comment or comment(dialect)
    out: list[str] = []
    i = 0  # data line
    for row in rows:
        if isinstance(row, str):
            if i < len(lay.counts):
                continue  # inside the original lines: their own comment lines stay
            out.append(f"{indent}/* {row} */" if c else f"{indent}{mark} {row}")
            continue
        values, per, notes = row
        k = 0
        local = 0
        while k < len(values):
            n = max(1, lay.counts[i] if i < len(lay.counts) else per)
            chunk = values[k : k + n]
            k += n
            if 0 < i <= len(lay.between):
                out.extend(lay.between[i - 1])
            text = lay.sep.join(_format(v, lay) for v in chunk)
            line_indent = lay.indents[i] if i < len(lay.indents) else indent
            if c:
                line = f"{line_indent or indent}{text},"
            else:
                line = f"{line_indent}{lay.directive or directive(dialect)}{lay.after}{text}"
            if i < len(lay.tails):
                line += lay.tails[i]
            elif local < len(notes) and notes[local]:
                line += f"  /* {notes[local]} */" if c else f"  {mark} {notes[local]}"
            out.append(line)
            i += 1
            local += 1
    return out


def _segment_text(seg: Segment, rows: list[Row], dialect: str, eol: str) -> str:
    """The replacement of ``seg``: asm starts at the first directive (no indent on the first
    line), C fills the braces with one line each."""
    lines = _lines(rows, dialect, seg.indent, seg.layout or fresh_layout(dialect))
    if dialect == "c":
        return eol + eol.join(lines) + eol
    return eol.join([lines[0].lstrip(), *lines[1:]])


def _charset_row(data: list[int], dialect: str) -> Row:
    notes = [_hex(i, dialect) for i in range(len(data) // CHAR_BYTES)]
    return (data, CHAR_BYTES, notes)


def charset_lines(data: list[int], dialect: str, indent: str) -> list[str]:
    return _lines([_charset_row(data, dialect)], dialect, indent, fresh_layout(dialect))


def charset_edits(
    found: Found, data: list[int], eol: str = "\n"
) -> tuple[list[tuple[int, int, str]], int]:
    """The replacement for a charset read from ``found`` with the 2048 bytes ``data``: as
    many characters as were there (a C array's declared size wins), in the block's layout.
    Returns the edits (start, end, text) and the number of characters written."""
    seg = found.segments[0]
    count = len(seg.values) // CHAR_BYTES
    if seg.declared and seg.declared % CHAR_BYTES == 0 and 0 < seg.declared <= CHARSET_BYTES:
        count = seg.declared // CHAR_BYTES
    count = max(1, min(count, MAX_CHARS))
    row = _charset_row(data[: count * CHAR_BYTES], found.dialect)
    return [(seg.start, seg.end, _segment_text(seg, [row], found.dialect, eol))], count


def screen_rows(values: list[int], dialect: str, indent: str) -> list[str]:
    return _lines([(values, COLS, [])], dialect, indent, fresh_layout(dialect))


def screen_edits(
    found: Found, screen: Screen, eol: str = "\n"
) -> tuple[list[tuple[int, int, str]], str]:
    """The replacements for a screen read from ``found``: two segments get the screen codes
    and the colours (+ border and background unless a C array holds exactly 1000); one gets
    all 2002 bytes (2000 if it held 2000, the screen codes alone if it is a C array of 1000;
    an assembly block of the 1000 screen codes alone grows by a comment line, the colours
    and the border and background). Returns the edits (last first) and a note on what was
    left out ("" if nothing)."""
    d = found.dialect
    tail: Row = ([screen.border, screen.background], 2, ["border, background"])
    edits: list[tuple[int, int, str]] = []
    note = ""
    first = found.segments[0]
    chars: Row = (list(screen.chars), COLS, [])
    colors: Row = (list(screen.colors), COLS, [])
    if len(found.segments) == 2:
        second = found.segments[1]
        keep_tail = len(second.values) == CELLS + 2 or second.declared is None
        if second.declared == CELLS:
            keep_tail = False
        crows: list[Row] = [colors, tail] if keep_tail else [colors]
        edits.append((second.start, second.end, _segment_text(second, crows, d, eol)))
        edits.append((first.start, first.end, _segment_text(first, [chars], d, eol)))
        return edits, note
    size = len(first.values)
    if first.declared in SCREEN_SIZES:
        size = first.declared or size
    rows: list[Row] = [chars]
    if size == CELLS and first.declared == CELLS:
        note = "colours not written: the array holds 1000 screen codes only"
    else:
        rows += ["colours", colors]
        if size != 2 * CELLS:
            rows.append(tail)
    edits.append((first.start, first.end, _segment_text(first, rows, d, eol)))
    return edits, note


def unique_name(text: str, stem: str) -> str:
    """``stem``, or ``stem2`` ... when the text has that word already."""
    for n in range(1, 100):
        name = stem if n == 1 else f"{stem}{n}"
        if re.search(rf"(?<![\w.@]){name}(?!\w)", text) is None:
            return name
    return f"{stem}_new"


def _label(name: str, dialect: str) -> str:
    return f"{name}:" if dialect in ("kickass", "ca65") else name


def new_charset(dialect: str, data: list[int], name: str, eol: str = "\n") -> str:
    """A labelled charset block (256 characters) in the dialect, ending with a line break."""
    title = f"C64 character set: {len(data) // CHAR_BYTES} characters, 8 bytes each"
    if dialect == "c":
        lines = [f"/* {title} */", f"const unsigned char {name}[{len(data)}] = {{"]
        lines += [*charset_lines(data, dialect, "    "), "};"]
    else:
        lines = [f"{comment(dialect)} {title}", _label(name, dialect)]
        lines += charset_lines(data, dialect, "        ")
    return eol.join(lines) + eol


def new_screen(dialect: str, screen: Screen, name: str, eol: str = "\n") -> str:
    """A screen block: ``name`` with 1000 screen codes, ``name_colors`` with 1000 colours,
    the border and the background colour."""
    title = "C64 screen: 40 x 25 screen codes, then the colours, border and background"
    indent = "    " if dialect == "c" else "        "
    chars = screen_rows(screen.chars, dialect, indent)
    colors = screen_rows(screen.colors, dialect, indent)
    colors += _lines([([screen.border, screen.background], 2, ["border, background"])], dialect,
                     indent, fresh_layout(dialect))  # fmt: skip
    if dialect == "c":
        lines = [f"/* {title} */", f"const unsigned char {name}[{CELLS}] = {{", *chars, "};"]
        lines += [f"const unsigned char {name}_colors[{CELLS + 2}] = {{", *colors, "};"]
    else:
        lines = [f"{comment(dialect)} {title}", _label(name, dialect), *chars]
        lines += [_label(f"{name}_colors", dialect), *colors]
    return eol.join(lines) + eol


def blank_screen() -> Screen:
    return Screen([32] * CELLS, [DEFAULT_COLOR] * CELLS)


# -- the ROM character set -------------------------------------------------------------------
def chargen_dirs(exe: str | Path) -> list[Path]:
    """Where VICE keeps its C64 ROMs, from the emulator's resolved path: ``share/vice/C64``
    (Homebrew, Linux, the macOS app), ``lib/vice/C64``, the Windows zip's ``C64`` folder."""
    real = Path(os.path.realpath(exe))
    bin_dir = real.parent
    top = bin_dir.parent
    return [top / "share" / "vice" / "C64", top / "lib" / "vice" / "C64",
            top / "lib64" / "vice" / "C64", top / "C64", bin_dir / "C64",
            top / "Resources" / "share" / "vice" / "C64"]  # fmt: skip


def find_chargen(exe: str | Path | None) -> Path | None:
    """VICE's C64 character ROM next to the emulator ``exe`` (an absolute path found on
    PATH or named in the user settings), or None. Worker thread: it looks at files."""
    if not exe:
        return None
    for folder in chargen_dirs(exe):
        for name in ROM_NAMES:
            f = folder / name
            try:
                if f.is_file() and f.stat().st_size == ROM_SIZE:
                    return f
            except OSError:
                continue
    return None


def read_chargen(path: Path) -> tuple[list[int], list[int]] | None:
    """The upper case and the lower case set (2048 bytes each) of a 4096-byte ROM file."""
    try:
        with path.open("rb") as f:
            data = f.read(ROM_SIZE + 1)
    except OSError:
        return None
    if len(data) != ROM_SIZE:
        return None
    return list(data[:CHARSET_BYTES]), list(data[CHARSET_BYTES:])


# -- the pages' messages ---------------------------------------------------------------------
def byte_list(value: object, length: int, top: int = 0xFF) -> list[int] | None:
    """``value`` if it is a list of ``length`` ints in 0..``top`` (no bools), else None."""
    if not isinstance(value, list) or len(value) != length:
        return None
    for v in value:
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= top:
            return None
    return list(value)


def small_int(value: object, low: int, high: int) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
        return value
    return None
