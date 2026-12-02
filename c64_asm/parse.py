"""Reading 6502 assembly line by line, for the three usual C64 assemblers' syntax (ACME,
64tass, KickAssembler): labels, instructions and their addressing mode, directives,
constants, comments — enough for colours, cycle counts, hovers and completion. Not an
assembler: macros and expressions beyond simple arithmetic are not evaluated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import opcodes as op

NUMBER = re.compile(r"\$[0-9A-Fa-f]+|%[01]+|\b\d+\b|'[^']'")
STRING = re.compile(r'"(?:\\.|[^"\\])*"')
WORD = re.compile(r"[A-Za-z_.@!][\w.@]*")
ASSIGN = re.compile(
    r"^\s*(?:\.(?:const|var|label|equ)\s+)?([A-Za-z_.@][\w.@]*)\s*(?:=|\.?equ\b|:=)\s*(.+)$",
    re.IGNORECASE,
)
LABEL = re.compile(r"^([A-Za-z_.@!][\w.@]*|[+-]+)(:?)")
ORIGIN = re.compile(r"^\s*\*\s*=\s*(.+)$")


@dataclass
class Line:
    number: int  # 0-based
    label: tuple[int, int, str] | None = None  # (start, end, name) — columns
    mnemonic: tuple[int, int, str] | None = None  # upper case name
    operand: tuple[int, int, str] | None = None
    directive: tuple[int, int, str] | None = None
    comment: int | None = None  # column where the comment starts
    constant: tuple[str, str] | None = None  # name = expression
    mode: str | None = None
    tokens: list[tuple[int, int, str]] = field(default_factory=list)  # (start, end, class)


def _comment_start(text: str) -> int | None:
    """The column of a ``;`` or ``//`` comment outside strings and character literals."""
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch == '"' or (ch == "'" and i + 2 < len(text) and text[i + 2] == "'"):
            quote = ch
        elif ch == ";" or text.startswith("//", i):
            return i
        i += 1
    return None


def parse_line(number: int, text: str) -> Line:
    line = Line(number)
    cut = _comment_start(text)
    if cut is not None:
        line.comment = cut
        line.tokens.append((cut, len(text), "comment"))
    code = text[:cut] if cut is not None else text
    # the patterns end in (.+)$ on the stripped text: a lazy (.+?)\s*$ is quadratic on a long
    # run of spaces, and this runs on the GUI thread at file open
    trimmed = code.rstrip()
    m = ASSIGN.match(trimmed)
    if m and m.group(1).upper() not in op.INSTRUCTIONS:
        start = m.start(1)
        line.label = (start, m.end(1), m.group(1))
        line.constant = (m.group(1), m.group(2))
        line.tokens.append((start, m.end(1), "label"))
        _operand_tokens(line, m.start(2), m.group(2))
        return _sorted(line)
    if ORIGIN.match(trimmed):
        star = code.index("*")
        line.directive = (star, star + 1, "*=")
        line.tokens.append((star, star + 1, "directive"))
        rest = code.index("=", star) + 1
        _operand_tokens(line, rest, code[rest:])
        return _sorted(line)
    col = 0
    if code and not code[0].isspace():
        m = LABEL.match(code)
        if m:
            name, colon = m.group(1), m.group(2)
            instruction = name.upper() in op.INSTRUCTIONS and not colon
            directive = (_is_directive(name) or name in KICK_MACROS) and not colon
            if not instruction and not directive:
                line.label = (0, m.end(1), name)
                line.tokens.append((0, m.end(1), "label"))
                col = m.end()
    rest = code[col:]
    m = re.match(r"\s*([A-Za-z_.!][\w.]*)", rest)
    if not m:
        return _sorted(line)
    word, start = m.group(1), col + m.start(1)
    end = start + len(word)
    if word.upper() in op.INSTRUCTIONS:
        line.mnemonic = (start, end, word.upper())
        line.tokens.append((start, end, "mnemonic"))
        operand = code[end:]
        stripped = operand.strip()
        if stripped:
            o_start = end + (len(operand) - len(operand.lstrip()))
            line.operand = (o_start, o_start + len(stripped), stripped)
            _operand_tokens(line, o_start, stripped)
    elif word.startswith((".", "!")) or word in KICK_MACROS:
        line.directive = (start, end, word)
        line.tokens.append((start, end, "directive"))
        _operand_tokens(line, end, code[end:])
    elif line.label is None and not code[0].isspace():
        line.label = (start, end, word)
        line.tokens.append((start, end, "label"))
    return _sorted(line)


KICK_MACROS = {"BasicUpstart", "BasicUpstart2"}


def _is_directive(word: str) -> bool:
    return word.startswith((".", "!")) and word[1:].lower() in DIRECTIVE_NAMES


DIRECTIVE_NAMES = {
    # ACME
    "to",
    "source",
    "src",
    "binary",
    "bin",
    "byte",
    "by",
    "08",
    "word",
    "wo",
    "16",
    "be16",
    "le16",
    "24",
    "32",
    "fill",
    "fi",
    "align",
    "skip",
    "text",
    "tx",
    "pet",
    "raw",
    "scr",
    "scrxor",
    "macro",
    "if",
    "ifdef",
    "ifndef",
    "for",
    "do",
    "while",
    "zone",
    "zn",
    "cpu",
    "set",
    "initmem",
    "pseudopc",
    "realpc",
    "warn",
    "error",
    "serious",
    "eof",
    "endoffile",
    "addr",
    "address",
    "convtab",
    "ct",
    "sl",
    "symbollist",
    "xor",
    # 64tass
    "include",
    "binclude",
    "enc",
    "cdef",
    "edef",
    "logical",
    "here",
    "proc",
    "pend",
    "block",
    "bend",
    "endif",
    "else",
    "elsif",
    "rept",
    "next",
    "endm",
    "endmacro",
    "function",
    "endf",
    "segment",
    "send",
    "section",
    "dsection",
    "page",
    "endp",
    "null",
    "shift",
    "shiftl",
    "ptext",
    "char",
    "sint",
    "lint",
    "long",
    "dword",
    "dint",
    "rta",
    "offs",
    "as",
    "al",
    "xs",
    "xl",
    "autsiz",
    "mansiz",
    "var",
    "let",
    "const",
    "comment",
    "endc",
    "weak",
    "endweak",
    "struct",
    "ends",
    "union",
    "endu",
    "dstruct",
    "dunion",
    # KickAssembler
    "pc",
    "import",
    "importonce",
    "print",
    "printnow",
    "label",
    "namespace",
    "filenamespace",
    "pseudocommand",
    "return",
    "eval",
    "encoding",
    "assert",
    "asserterror",
    "watch",
    "break",
    "memblock",
    "plugin",
    "modify",
    "disk",
    "file",
    "fillword",
    "lohifill",
    "zp",
    "define",
    "importbinary",
}


def _operand_tokens(line: Line, start: int, text: str) -> None:
    for m in STRING.finditer(text):
        line.tokens.append((start + m.start(), start + m.end(), "string"))
    strings = [(m.start(), m.end()) for m in STRING.finditer(text)]
    for m in NUMBER.finditer(text):
        if any(a <= m.start() < b for a, b in strings):
            continue
        line.tokens.append((start + m.start(), start + m.end(), "number"))


def _sorted(line: Line) -> Line:
    line.tokens.sort()
    if line.mnemonic is not None:
        line.mode = addressing_mode(line.mnemonic[2], line.operand[2] if line.operand else "", {})
    return line


# -- values and modes --------------------------------------------------------------------------
def value(expr: str, symbols: dict[str, int]) -> int | None:
    """A simple expression's value: numbers ($ff, %1010, 42, 'a'), constants, ``<`` / ``>``
    (low / high byte), ``+ - * /`` between them. None when it cannot be worked out."""
    expr = expr.strip()
    if not expr:
        return None
    if expr[0] in "<>" and len(expr) > 1:
        v = value(expr[1:], symbols)
        if v is None:
            return None
        return v & 0xFF if expr[0] == "<" else (v >> 8) & 0xFF
    if expr.startswith("(") and expr.endswith(")") and _balanced(expr[1:-1]):
        return value(expr[1:-1], symbols)
    depth = 0
    for i in range(len(expr) - 1, 0, -1):  # the last + / - outside parentheses
        ch = expr[i]
        depth += ch == ")"
        depth -= ch == "("
        if depth == 0 and ch in "+-" and expr[i - 1] not in "+-*/(<>":
            a, b = value(expr[:i], symbols), value(expr[i + 1 :], symbols)
            if a is None or b is None:
                return None
            return a + b if ch == "+" else a - b
    for i in range(len(expr) - 1, 0, -1):
        if expr[i] in "*/":
            a, b = value(expr[:i], symbols), value(expr[i + 1 :], symbols)
            if a is None or b is None or (expr[i] == "/" and b == 0):
                return None
            return a * b if expr[i] == "*" else a // b
    if re.fullmatch(r"\$[0-9A-Fa-f]+", expr):
        return int(expr[1:], 16)
    if re.fullmatch(r"0x[0-9A-Fa-f]+", expr):
        return int(expr[2:], 16)
    if re.fullmatch(r"%[01]+", expr):
        return int(expr[1:], 2)
    if re.fullmatch(r"\d+", expr):
        return int(expr)
    if re.fullmatch(r"'.'", expr):
        return ord(expr[1])
    return symbols.get(expr)


def _balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        depth += (ch == "(") - (ch == ")")
        if depth < 0:
            return False
    return depth == 0


def addressing_mode(mnemonic: str, operand: str, symbols: dict[str, int]) -> str | None:
    """The mode an operand selects (None: the instruction has no such mode). A plain
    address is zero page when its value is known and below $100, else absolute."""
    ins = op.INSTRUCTIONS.get(mnemonic.upper())
    if ins is None:
        return None
    o = re.sub(r"\s+", "", operand)
    modes = ins.modes
    if ins.branch:
        return op.REL
    if not o:
        return op.IMP if op.IMP in modes else (op.ACC if op.ACC in modes else None)
    if o.upper() == "A" and op.ACC in modes:
        return op.ACC
    if o.startswith("#"):
        return op.IMM if op.IMM in modes else None
    low = o.lower()
    if low.startswith("(") and low.endswith(",x)"):
        return op.INDX if op.INDX in modes else None
    if low.startswith("(") and low.endswith("),y"):
        return op.INDY if op.INDY in modes else None
    if low.startswith("(") and low.endswith(")") and _balanced(o[1:-1]):
        return op.IND if op.IND in modes else None
    index = ""
    if low.endswith((",x", ",y")):
        index, o = low[-1], o[:-2]
    v = value(o, symbols)
    zero_page = v is not None and 0 <= v <= 0xFF
    if index == "x":
        candidates = [op.ZPX, op.ABSX] if zero_page else [op.ABSX, op.ZPX]
    elif index == "y":
        candidates = [op.ZPY, op.ABSY] if zero_page else [op.ABSY, op.ZPY]
    else:
        candidates = [op.ZP, op.ABS] if zero_page else [op.ABS, op.ZP]
    return next((c for c in candidates if c in modes), None)


@dataclass(frozen=True)
class Cycles:
    low: int
    high: int
    size: int
    note: str  # "page crossing +1", "branch: +1 taken, +1 page" …


def cycles(line: Line, symbols: dict[str, int]) -> Cycles | None:
    if line.mnemonic is None:
        return None
    ins = op.INSTRUCTIONS[line.mnemonic[2]]
    mode = addressing_mode(ins.name, line.operand[2] if line.operand else "", symbols)
    if mode is None:
        return None
    o = ins.modes[mode]
    if ins.branch:
        return Cycles(2, 4, 2, "2 not taken, 3 taken, 4 taken to another page")
    if o.page:
        return Cycles(o.cycles, o.cycles + 1, op.SIZE[mode], "+1 when the index crosses a page")
    return Cycles(o.cycles, o.cycles, op.SIZE[mode], "")


def parse(text: str) -> tuple[list[Line], dict[str, int], dict[str, int]]:
    """The lines, the constants' values and where each label / constant is defined."""
    lines = [parse_line(i, t) for i, t in enumerate(text.splitlines())]
    symbols: dict[str, int] = {}
    defined: dict[str, int] = {}
    for _ in range(2):  # constants that use later constants
        for ln in lines:
            if ln.label is not None:
                defined.setdefault(ln.label[2].rstrip(":"), ln.number)
            if ln.constant is not None:
                v = value(ln.constant[1], symbols)
                if v is not None:
                    symbols[ln.constant[0]] = v
    for ln in lines:
        if ln.mnemonic is not None:
            ln.mode = addressing_mode(ln.mnemonic[2], ln.operand[2] if ln.operand else "", symbols)
    return lines, symbols, defined
