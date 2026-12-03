"""Commodore BASIC V2 (the C64's BASIC) in its text form: tokenizing a listing into a
``.prg``, listing a ``.prg`` again (detokenizing), the line-number targets of GOTO / GOSUB /
THEN / ON … GOTO / RUN / LIST, renumbering, and the checks behind the diagnostics.

The text form is petcat's (VICE's BASIC tool, ``petcat -w2``): lower case letters are the
C64's normal letters, capitals its shifted characters; inside strings ``{clr}``, ``{red}``,
``{down}``, ``{$93}``, ``{147}``, ``{2 down}`` … stand for control characters. A line is
tokenized the way the C64's own input routine (CRUNCH in the BASIC ROM) does it: keywords
are found anywhere outside strings, ``REM`` and ``DATA`` (``fort`` is ``for t``),
abbreviations (``pO`` = POKE, ``?`` = PRINT) work, the text after ``DATA`` up to the next
``:`` is kept as it is. Where petcat differs from the C64 (it leaves ``?`` alone, takes the
last keyword for an abbreviation, finds keywords in DATA), this module follows the C64;
for other programs the bytes are petcat's. Control codes are also read in ``REM`` and
``DATA`` text (petcat only reads them in strings).

Pure Python, standard library only, no editor API: the plugin calls it in worker threads.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

LOAD_ADDRESS = 0x0801
MAX_LINE_NUMBER = 63999
MAX_LINE_BYTES = 255  # a tokenized line's text (the C64 itself takes 88 bytes when typing)
SCREEN_LINE = 80  # the screen editor takes two screen lines (80 characters) per BASIC line
MAX_PROGRAM = 0xA000 - LOAD_ADDRESS  # BASIC's RAM: $0801 … $9FFF
MAX_LINES = 20000  # a .prg listed: at most this many lines (a link loop would never end)
MAX_BRACE = 24  # the characters between { and } of a control code

KEYWORDS: tuple[str, ...] = (
    "end", "for", "next", "data", "input#", "input", "dim", "read", "let", "goto", "run",
    "if", "restore", "gosub", "return", "rem", "stop", "on", "wait", "load", "save",
    "verify", "def", "poke", "print#", "print", "cont", "list", "clr", "cmd", "sys", "open",
    "close", "get", "new", "tab(", "to", "fn", "spc(", "then", "not", "step", "+", "-", "*",
    "/", "^", "and", "or", ">", "=", "<", "sgn", "int", "abs", "usr", "fre", "pos", "sqr",
    "rnd", "log", "exp", "cos", "sin", "tan", "atn", "peek", "len", "str$", "val", "asc",
    "chr$", "left$", "right$", "mid$", "go",
)  # fmt: skip
TOKENS: dict[str, int] = {kw: 0x80 + i for i, kw in enumerate(KEYWORDS)}
GOTO, RUN, IF, GOSUB, REM, ON, DATA, LIST = 0x89, 0x8A, 0x8B, 0x8D, 0x8F, 0x91, 0x83, 0x9B
TO, THEN, MINUS, GO, PRINT = 0xA4, 0xA7, 0xAB, 0xCB, 0x99
# statements: a keyword of these where no statement can start reads wrong (FORT = FOR T)
STATEMENTS = frozenset(range(0x80, 0xA3))
WORD_KEYWORDS = frozenset(kw for kw in KEYWORDS if kw[0].isalpha())

# What each keyword does, in a line (the hover); the C64's own manual has the details.
DESCRIPTIONS: dict[str, str] = {
    "end": "Ends the program (READY.); CONT carries on after it.",
    "for": "Starts a loop: FOR I=1 TO 10 [STEP 2] … NEXT I.",
    "next": "Ends a FOR loop: adds the step and loops while the variable is within the limit.",
    "data": "Values for READ, kept as written up to the next colon.",
    "input#": "Reads values from an open file or device: INPUT#1,A$.",
    "input": 'Asks the user for values: INPUT "NAME";N$.',
    "dim": "Sets up arrays: DIM A(20),B$(5,5) (arrays up to 10 need no DIM).",
    "read": "Takes the next values from the DATA lines.",
    "let": "Assigns a value (LET is optional: A=1 is the same).",
    "goto": "Jumps to a line number.",
    "run": "Clears the variables and starts the program (at a line number if given).",
    "if": "IF condition THEN line number or statements: the rest of the line runs only if true.",
    "restore": "Makes the next READ start at the first DATA value again.",
    "gosub": "Calls the subroutine at a line number; RETURN comes back.",
    "return": "Returns from a GOSUB to the statement after it.",
    "rem": "A remark: the rest of the line is ignored.",
    "stop": "Stops the program with BREAK IN line; CONT carries on.",
    "on": "ON X GOTO / GOSUB a,b,c: jumps to the X-th line number of the list.",
    "wait": "WAIT address,mask[,xor]: waits until a bit of the address is set.",
    "load": 'Loads a program or file: LOAD "NAME",8[,1].',
    "save": 'Saves the program: SAVE "NAME",8.',
    "verify": "Compares the program in memory with a saved one.",
    "def": "DEF FN A(X)=expression: defines a function of one variable.",
    "poke": "POKE address,value: writes a byte (0-255) into memory.",
    "print#": "Writes to an open file or device: PRINT#1,A$.",
    "print": "Prints values; ; keeps the cursor, , goes to the next 10-column zone.",
    "cont": "Continues a program stopped by STOP, END or the RUN/STOP key.",
    "list": "Lists the program (LIST 10-50).",
    "clr": "Clears all variables (not the screen: PRINT CHR$(147) does that).",
    "cmd": "Sends the output of PRINT to an open file or device (CMD 4 for a printer).",
    "sys": "SYS address: calls a machine code routine (it returns with RTS).",
    "open": 'Opens a file or device: OPEN 1,8,2,"FILE,S,R".',
    "close": "Closes a file opened by OPEN.",
    "get": 'Reads one key from the keyboard buffer without waiting ("" if none).',
    "new": "Erases the program and the variables.",
    "tab(": "In PRINT: moves the cursor to a column.",
    "to": "In FOR: the loop's limit.",
    "fn": "Calls a function defined with DEF FN.",
    "spc(": "In PRINT: prints a number of spaces (cursor rights).",
    "then": "In IF: what follows runs when the condition is true (a line number jumps there).",
    "not": "Logical / bitwise NOT (16-bit): NOT 0 = -1.",
    "step": "In FOR: the amount added at each NEXT (default 1).",
    "+": "Adds numbers or joins strings.",
    "-": "Subtracts (or negates).",
    "*": "Multiplies.",
    "/": "Divides.",
    "^": "Raises to a power (the up arrow on the C64's keyboard).",
    "and": "Logical / bitwise AND (16-bit): true is -1, false 0.",
    "or": "Logical / bitwise OR (16-bit).",
    ">": "Greater than: -1 when true, 0 when false.",
    "=": "Assigns, or compares (-1 when equal, 0 when not).",
    "<": "Less than: -1 when true, 0 when false.",
    "sgn": "The sign of a number: -1, 0 or 1.",
    "int": "Rounds down to a whole number: INT(-1.5) = -2.",
    "abs": "The absolute value.",
    "usr": "Calls the machine code routine whose address is at $0311/$0312, with a value.",
    "fre": "The free BASIC memory (below 0: add 65536).",
    "pos": "The cursor's column.",
    "sqr": "The square root.",
    "rnd": "A random number between 0 and 1: RND(1); RND(-X) seeds, RND(0) from the clock.",
    "log": "The natural logarithm.",
    "exp": "e to the power of a number.",
    "cos": "The cosine (radians).",
    "sin": "The sine (radians).",
    "tan": "The tangent (radians).",
    "atn": "The arc tangent (radians).",
    "peek": "PEEK(address): reads a byte from memory.",
    "len": "The length of a string.",
    "str$": "A number as a string (with a leading space for positive numbers).",
    "val": "The number at the start of a string (0 if none).",
    "asc": "The PETSCII code of a string's first character.",
    "chr$": "The character of a PETSCII code: CHR$(147) clears the screen.",
    "left$": "The first characters of a string: LEFT$(A$,3).",
    "right$": "The last characters of a string: RIGHT$(A$,3).",
    "mid$": "Characters from the middle of a string: MID$(A$,2,3).",
    "go": "Only in GO TO (GO TO 100 is GOTO 100).",
}

# Control codes by name (petcat's text form, as petcat 3.10 reads them; names are case
# sensitive) and the name each byte is listed with. Generated by probing petcat.
CONTROL_CODES: dict[str, int] = {
    'CTRL-A': 0x01, 'CTRL-B': 0x02, 'stop': 0x03, 'CTRL-D': 0x04, 'WHITE': 0x05, 'WHT': 0x05,
    'white': 0x05, 'wht': 0x05, 'CTRL-F': 0x06, 'CTRL-G': 0x07, 'dish': 0x08,
    'up/lo lock on': 0x08, 'ensh': 0x09, 'up/lo lock off': 0x09, 'CTRL-K': 0x0B,
    'CTRL-L': 0x0C, 'RETURN': 0x0D, 'return': 0x0D, 'lower case': 0x0E, 'swlc': 0x0E,
    'CTRL-O': 0x0F, 'CTRL-P': 0x10, 'DOWN': 0x11, 'down': 0x11, 'REVERSE ON': 0x12,
    'RVS ON': 0x12, 'RVSON': 0x12, 'reverse on': 0x12, 'rvon': 0x12, 'HOME': 0x13,
    'home': 0x13, 'DEL': 0x14, 'del': 0x14, 'CTRL-U': 0x15, 'CTRL-V': 0x16, 'CTRL-W': 0x17,
    'CTRL-X': 0x18, 'CTRL-Y': 0x19, 'CTRL-Z': 0x1A, 'esc': 0x1B, 'RED': 0x1C, 'red': 0x1C,
    'RIGHT': 0x1D, 'rght': 0x1D, 'right': 0x1D, 'GREEN': 0x1E, 'GRN': 0x1E, 'green': 0x1E,
    'grn': 0x1E, 'BLU': 0x1F, 'BLUE': 0x1F, 'blu': 0x1F, 'blue': 0x1F, 'SPACE': 0x20,
    'space': 0x20, 'ORANGE': 0x81, 'orange': 0x81, 'orng': 0x81, 'F1': 0x85, 'f1': 0x85,
    'F3': 0x86, 'f3': 0x86, 'F5': 0x87, 'f5': 0x87, 'F7': 0x88, 'f7': 0x88, 'F2': 0x89,
    'f2': 0x89, 'F4': 0x8A, 'f4': 0x8A, 'F6': 0x8B, 'f6': 0x8B, 'F8': 0x8C, 'f8': 0x8C,
    'shift return': 0x8D, 'sret': 0x8D, 'swuc': 0x8E, 'upper case': 0x8E, 'BLACK': 0x90,
    'BLK': 0x90, 'black': 0x90, 'blk': 0x90, 'UP': 0x91, 'up': 0x91, 'RVS OFF': 0x92,
    'RVSOFF': 0x92, 'reverse off': 0x92, 'rvof': 0x92, 'clear': 0x93, 'CLR': 0x93,
    'clr': 0x93, 'INST': 0x94, 'inst': 0x94, 'BROWN': 0x95, 'brn': 0x95, 'brown': 0x95,
    'LIG.RED': 0x96, 'LT.RED': 0x96, 'lred': 0x96, 'pink': 0x96, 'GREY 1': 0x97,
    'GREY1': 0x97, 'dark gray': 0x97, 'gry1': 0x97, 'GREY 2': 0x98, 'GREY2': 0x98,
    'gray': 0x98, 'gry2': 0x98, 'LIG.GREEN': 0x99, 'lgrn': 0x99, 'light green': 0x99,
    'lt green': 0x99, 'LIG.BLUE': 0x9A, 'LT.BLUE': 0x9A, 'lblu': 0x9A, 'light blue': 0x9A,
    'GREY 3': 0x9B, 'GREY3': 0x9B, 'gry3': 0x9B, 'light gray': 0x9B, 'PUR': 0x9C,
    'PURPLE': 0x9C, 'pur': 0x9C, 'purple': 0x9C, 'LEFT': 0x9D, 'left': 0x9D, 'YEL': 0x9E,
    'YELLOW': 0x9E, 'yel': 0x9E, 'yellow': 0x9E, 'CYAN': 0x9F, 'cyan': 0x9F, 'cyn': 0x9F,
    'SHIFT-SPACE': 0xA0, 'CBM-K': 0xA1, 'CBM-I': 0xA2, 'CBM-T': 0xA3, 'CBM-@': 0xA4,
    'CBM-G': 0xA5, 'CBM-+': 0xA6, 'CBM-M': 0xA7, 'CBM-POUND': 0xA8, 'SHIFT-POUND': 0xA9,
    'CBM-N': 0xAA, 'CBM-Q': 0xAB, 'CBM-D': 0xAC, 'CBM-Z': 0xAD, 'CBM-S': 0xAE, 'CBM-P': 0xAF,
    'CBM-A': 0xB0, 'CBM-E': 0xB1, 'CBM-R': 0xB2, 'CBM-W': 0xB3, 'CBM-H': 0xB4, 'CBM-J': 0xB5,
    'CBM-L': 0xB6, 'CBM-Y': 0xB7, 'CBM-U': 0xB8, 'CBM-O': 0xB9, 'SHIFT-@': 0xBA,
    'CBM-F': 0xBB, 'CBM-C': 0xBC, 'CBM-X': 0xBD, 'CBM-V': 0xBE, 'CBM-B': 0xBF,
    'SHIFT-*': 0xC0, 'SHIFT-A': 0xC1, 'SHIFT-B': 0xC2, 'SHIFT-C': 0xC3, 'SHIFT-D': 0xC4,
    'SHIFT-E': 0xC5, 'SHIFT-F': 0xC6, 'SHIFT-G': 0xC7, 'SHIFT-H': 0xC8, 'SHIFT-I': 0xC9,
    'SHIFT-J': 0xCA, 'SHIFT-K': 0xCB, 'SHIFT-L': 0xCC, 'SHIFT-M': 0xCD, 'SHIFT-N': 0xCE,
    'SHIFT-O': 0xCF, 'SHIFT-P': 0xD0, 'SHIFT-Q': 0xD1, 'SHIFT-R': 0xD2, 'SHIFT-S': 0xD3,
    'SHIFT-T': 0xD4, 'SHIFT-U': 0xD5, 'SHIFT-V': 0xD6, 'SHIFT-W': 0xD7, 'SHIFT-X': 0xD8,
    'SHIFT-Y': 0xD9, 'SHIFT-Z': 0xDA, 'SHIFT-+': 0xDB, 'CBM--': 0xDC, 'SHIFT--': 0xDD,
    'CBM-^': 0xDE, 'SHIFT-^': 0xDE, 'CBM-*': 0xDF,
}  # fmt: skip
CONTROL_NAMES: dict[int, str] = {
    0x01: 'CTRL-A', 0x02: 'CTRL-B', 0x03: 'stop', 0x04: 'CTRL-D', 0x05: 'wht', 0x06: 'CTRL-F',
    0x07: 'CTRL-G', 0x08: 'dish', 0x09: 'ensh', 0x0B: 'CTRL-K', 0x0C: 'CTRL-L', 0x0E: 'swlc',
    0x0F: 'CTRL-O', 0x10: 'CTRL-P', 0x11: 'down', 0x12: 'rvon', 0x13: 'home', 0x14: 'del',
    0x15: 'CTRL-U', 0x16: 'CTRL-V', 0x17: 'CTRL-W', 0x18: 'CTRL-X', 0x19: 'CTRL-Y',
    0x1A: 'CTRL-Z', 0x1B: 'esc', 0x1C: 'red', 0x1D: 'rght', 0x1E: 'grn', 0x1F: 'blu',
    0x81: 'orng', 0x85: 'f1', 0x86: 'f3', 0x87: 'f5', 0x88: 'f7', 0x89: 'f2', 0x8A: 'f4',
    0x8B: 'f6', 0x8C: 'f8', 0x8D: 'sret', 0x8E: 'swuc', 0x90: 'blk', 0x91: 'up', 0x92: 'rvof',
    0x93: 'clr', 0x94: 'inst', 0x95: 'brn', 0x96: 'lred', 0x97: 'gry1', 0x98: 'gry2',
    0x99: 'lgrn', 0x9A: 'lblu', 0x9B: 'gry3', 0x9C: 'pur', 0x9D: 'left', 0x9E: 'yel',
    0x9F: 'cyn', 0xA1: 'CBM-K', 0xA2: 'CBM-I', 0xA3: 'CBM-T', 0xA4: 'CBM-@', 0xA5: 'CBM-G',
    0xA6: 'CBM-+', 0xA7: 'CBM-M', 0xA8: 'CBM-POUND', 0xA9: 'SHIFT-POUND', 0xAA: 'CBM-N',
    0xAB: 'CBM-Q', 0xAC: 'CBM-D', 0xAD: 'CBM-Z', 0xAE: 'CBM-S', 0xAF: 'CBM-P', 0xB0: 'CBM-A',
    0xB1: 'CBM-E', 0xB2: 'CBM-R', 0xB3: 'CBM-W', 0xB4: 'CBM-H', 0xB5: 'CBM-J', 0xB6: 'CBM-L',
    0xB7: 'CBM-Y', 0xB8: 'CBM-U', 0xB9: 'CBM-O', 0xBA: 'SHIFT-@', 0xBB: 'CBM-F',
    0xBC: 'CBM-C', 0xBD: 'CBM-X', 0xBE: 'CBM-V', 0xBF: 'CBM-B', 0xC0: 'SHIFT-*',
    0xDB: 'SHIFT-+', 0xDC: 'CBM--', 0xDD: 'SHIFT--', 0xDE: 'CBM-^', 0xDF: 'CBM-*',
}  # fmt: skip
# What the common control codes do (completion and hover)
CONTROL_HELP: dict[int, str] = {
    0x05: "white text", 0x0D: "return", 0x0E: "lower case character set",
    0x11: "cursor down", 0x12: "reverse on", 0x13: "cursor home", 0x14: "delete",
    0x1C: "red text", 0x1D: "cursor right", 0x1E: "green text", 0x1F: "blue text",
    0x81: "orange text", 0x8E: "upper case character set", 0x90: "black text",
    0x91: "cursor up", 0x92: "reverse off", 0x93: "clear screen", 0x94: "insert",
    0x95: "brown text", 0x96: "light red text", 0x97: "dark grey text", 0x98: "grey text",
    0x99: "light green text", 0x9A: "light blue text", 0x9B: "light grey text",
    0x9C: "purple text", 0x9D: "cursor left", 0x9E: "yellow text", 0x9F: "cyan text",
    0x08: "disable the Shift+C= case switch", 0x09: "enable the Shift+C= case switch",
}  # fmt: skip
# ASCII characters petcat writes as other PETSCII characters (the rest of 0x20-0x5D is the same)
_CHAR_BYTES = {"`": 0x40, "{": 0x5B, "|": 0x5C, "}": 0x5D, "~": 0xFF, "\\": 0x5C, "^": 0x5E,
               "_": 0x5F, "£": 0x5C, "π": 0xFF, "↑": 0x5E, "←": 0x5F}  # fmt: skip

Severity = Literal["error", "warning", "info", "hint"]


def char_byte(c: str) -> int | None:
    """The PETSCII byte of one character of the text form (None: no such character)."""
    o = ord(c)
    if 0x61 <= o <= 0x7A:
        return o - 0x20
    if 0x41 <= o <= 0x5A:
        return o + 0x80
    if c in _CHAR_BYTES:
        return _CHAR_BYTES[c]
    if 0x20 <= o <= 0x5D or o == 0x09:
        return o
    return None


def byte_text(b: int, *, quoted: bool = True) -> str:
    """One PETSCII byte in the text form (a control code in braces, ``{$xx}`` for the rest)."""
    if 0x41 <= b <= 0x5A:
        return chr(b + 0x20)
    if 0xC1 <= b <= 0xDA:
        return chr(b - 0x80)
    if b == 0xFF:
        return "~"
    if (0x20 <= b <= 0x5F and b != 0x22) or (b == 0x22 and not quoted):
        return chr(b)
    if b in CONTROL_NAMES:
        return "{" + CONTROL_NAMES[b] + "}"
    return f"{{${b:02x}}}"


def keyword_bytes(kw: str) -> bytes:
    return bytes(char_byte(c) or 0 for c in kw)


_KW_BYTES: tuple[bytes, ...] = tuple(keyword_bytes(kw) for kw in KEYWORDS)
_BY_FIRST: dict[int, list[tuple[int, bytes]]] = {}
for _t, _kw in enumerate(_KW_BYTES):
    _BY_FIRST.setdefault(_kw[0], []).append((_t, _kw))


def parse_brace(text: str, i: int) -> tuple[bytes, int] | str | None:
    """The control code at ``text[i] == "{"``: (its bytes, the index after ``}``), why it is
    no control code (a message), or None without a closing brace."""
    end = text.find("}", i + 1, i + 2 + MAX_BRACE)
    if end < 0:
        return None
    inner = text[i + 1 : end]
    count = 1
    head, _, rest = inner.partition(" ")
    if rest and head.isdigit() and not rest.startswith(" "):  # {2 down}
        count = int(head)
        inner = rest
        if not 1 <= count <= 255:
            return f"repeat count {count} out of range (1-255)"
    code: int | None = CONTROL_CODES.get(inner)
    if code is None and len(inner) == 3 and inner[0] == "$":
        try:
            code = int(inner[1:], 16)
        except ValueError:
            code = None
    if code is None and inner.isdigit() and len(inner) <= 3:
        code = int(inner)
        if code > 255:
            return f"{{{inner}}}: over 255"
    if code is None:
        return f"unknown control code {{{inner}}}"
    return bytes([code]) * count, end + 1


# -- one line -------------------------------------------------------------------------------
@dataclass(frozen=True)
class Problem:
    line: int  # 0-based source line
    start: int  # columns in that line
    end: int
    severity: Severity
    message: str
    code: str = ""


@dataclass(frozen=True)
class Piece:
    """A part of a source line: ``kind`` is lineno, keyword, string, control, comment
    (REM text), data, number, variable, op or text; ``value`` the token / control byte."""

    kind: str
    start: int
    end: int
    value: int = 0


@dataclass(frozen=True)
class Target:
    """A line number in GOTO / GOSUB / THEN / ON … / RUN / LIST: its columns and value."""

    start: int
    end: int
    number: int
    keyword: int


@dataclass
class Line:
    index: int  # 0-based source line
    text: str
    number: int | None = None
    number_span: tuple[int, int] = (0, 0)
    data: bytes = b""  # the tokenized text after the line number
    pieces: list[Piece] = field(default_factory=list)
    targets: list[Target] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    columns: list[int] = field(default_factory=list)  # data byte -> source column

    @property
    def blank(self) -> bool:
        return self.number is None and not self.text.strip()


def _match_keyword(text: str, i: int) -> tuple[int, int] | None:
    """The keyword at ``text[i]`` as the C64 finds it (the first in token order; a shifted
    letter ends an abbreviation): (token, characters)."""
    first = char_byte(text[i])
    for t, kw in _BY_FIRST.get(first or 0, ()):
        n = len(kw)
        for j in range(n):
            if i + j >= len(text):
                break
            b = char_byte(text[i + j])
            if b == kw[j]:
                if j == n - 1:
                    return 0x80 + t, n
                continue
            if b is not None and 1 <= j < n - 1 and b == kw[j] | 0x80:
                return 0x80 + t, j + 1
            break
    return None


def crunch(text: str, index: int = 0) -> Line:
    """Tokenize one source line (line number, then the statements)."""
    line = Line(index, text)
    n = len(text)
    i = 0
    while i < n and text[i] in " \t":
        i += 1
    if i < n and text[i].isdigit():
        j = i
        while j < n and text[j].isdigit():
            j += 1
        line.number = int(text[i:j]) if j - i <= 6 else 999999
        line.number_span = (i, j)
        line.pieces.append(Piece("lineno", i, j))
        i = j
        while i < n and text[i] in " \t":
            i += 1
    out = bytearray()
    cols: list[int] = []
    pieces = line.pieces
    quote = False
    mode = "code"
    run_start = -1  # a string / comment / data run being collected

    def problem(a: int, b: int, msg: str, sev: Severity = "error", code: str = "") -> None:
        line.problems.append(Problem(index, a, b, sev, msg, code))

    def emit(b: int, col: int) -> None:
        out.append(b)
        cols.append(col)

    def close_run(kind: str, end: int) -> None:
        nonlocal run_start
        if run_start >= 0 and end > run_start:
            pieces.append(Piece(kind, run_start, end))
        run_start = -1

    while i < n:
        c = text[i]
        literal = quote or mode != "code"
        if literal:
            kind = "string" if quote else ("comment" if mode == "rem" else "data")
            if run_start < 0:
                run_start = i
            if c == '"':
                emit(0x22, i)
                i += 1
                if quote:
                    quote = False
                    close_run(kind, i)
                else:
                    close_run(kind, i - 1)
                    run_start = i - 1
                    quote = True
                continue
            if c == "{":
                found = parse_brace(text, i)
                if isinstance(found, tuple):
                    close_run(kind, i)
                    for b in found[0]:
                        emit(b, i)
                    pieces.append(Piece("control", i, found[1], found[0][0]))
                    i = found[1]
                    run_start = i
                    continue
                if quote:
                    if found is None:
                        problem(i, n, "a { without } in a string (petcat: {red}, {$93}, {147})")
                    else:
                        problem(i, min(n, text.find("}", i) + 1), found)
            if mode == "data" and not quote and c == ":":
                close_run(kind, i)
                mode = "code"
                emit(0x3A, i)
                pieces.append(Piece("op", i, i + 1))
                i += 1
                continue
            b = char_byte(c)
            if b is None:
                problem(i, i + 1, f"{c!r} is no PETSCII character")
            else:
                emit(b, i)
            i += 1
            continue
        if c == '"':
            run_start = i
            quote = True
            emit(0x22, i)
            i += 1
            continue
        b = char_byte(c)
        if b is None:
            problem(i, i + 1, f"{c!r} is no PETSCII character")
            i += 1
            continue
        if c == "{" and text.find("}", i) > i:
            problem(i, text.find("}", i) + 1,
                    "a control code outside a string is not read (it stays { … }): put it in "
                    "quotes", "warning")  # fmt: skip
        if c in " \t" or b >= 0x80 or 0x30 <= b <= 0x3B:
            emit(b, i)
            i += 1
            continue
        if c == "?":
            emit(PRINT, i)
            pieces.append(Piece("keyword", i, i + 1, PRINT))
            i += 1
            continue
        found_kw = _match_keyword(text, i)
        if found_kw is None:
            emit(b, i)
            i += 1
            continue
        token, length = found_kw
        emit(token, i)
        pieces.append(Piece("keyword", i, i + length, token))
        i += length
        if token == DATA:
            mode = "data"
        elif token == REM:
            mode = "rem"
    if run_start >= 0:
        close_run("string" if quote else ("comment" if mode == "rem" else "data"), n)
    line.data = bytes(out)
    line.columns = cols
    _classify(line)
    _find_targets(line)
    return line


def _classify(line: Line) -> None:
    """Numbers, variables and operators among the plain characters (for the colours and the
    variable checks)."""
    taken = sorted((p.start, p.end) for p in line.pieces)
    data, cols, text = line.data, line.columns, line.text
    covered = bytearray(len(text) + 1)
    for a, b in taken:
        for k in range(a, min(b, len(text))):
            covered[k] = 1
    new: list[Piece] = []
    k = 0
    while k < len(data):
        b = data[k]
        col = cols[k]
        if covered[col] or b >= 0x80 or b in (0x20, 0x09):
            k += 1
            continue
        if 0x41 <= b <= 0x5A:
            j = k + 1
            while (
                j < len(data)
                and not covered[cols[j]]
                and (0x41 <= data[j] <= 0x5A or 0x30 <= data[j] <= 0x39)
            ):
                j += 1
            if j < len(data) and not covered[cols[j]] and data[j] in (0x24, 0x25):
                j += 1
            new.append(Piece("variable", col, cols[j - 1] + 1))
            k = j
            continue
        if 0x30 <= b <= 0x39 or b == 0x2E:
            j = k + 1
            while (
                j < len(data)
                and not covered[cols[j]]
                and (0x30 <= data[j] <= 0x39 or data[j] == 0x2E or data[j] == 0x45)
            ):
                j += 1
            new.append(Piece("number", col, cols[j - 1] + 1))
            k = j
            continue
        new.append(Piece("op", col, col + 1))
        k += 1
    line.pieces = sorted(line.pieces + new, key=lambda p: p.start)


def _find_targets(line: Line) -> None:
    """The line numbers after GOTO, GOSUB, GO TO, THEN, ON … GOTO / GOSUB, RUN and LIST."""
    data, cols = line.data, line.columns
    n = len(data)

    def skip(k: int) -> int:
        while k < n and data[k] == 0x20:
            k += 1
        return k

    def number(k: int, kw: int) -> int:
        """A number at ``k`` (spaces skipped): added, the index after it."""
        k = skip(k)
        j = k
        while j < n and 0x30 <= data[j] <= 0x39:
            j += 1
        if j > k and j - k <= 6:
            value = int(data[k:j].decode("ascii"))
            line.targets.append(Target(cols[k], cols[j - 1] + 1, value, kw))
        return j

    quote = False
    k = 0
    while k < n:
        b = data[k]
        if b == 0x22:
            quote = not quote
        elif quote:
            pass
        elif b in (REM, DATA):
            if b == REM:
                return
            while k < n and data[k] != 0x3A:  # DATA: to the next colon outside quotes
                if data[k] == 0x22:
                    quote = not quote
                k += 1
            quote = False
            continue
        elif b in (GOTO, GOSUB) or (b == GO and skip(k + 1) < n and data[skip(k + 1)] == TO):
            kw = b
            if b == GO:
                k = skip(k + 1)
            j = number(k + 1, kw)
            while True:  # ON X GOTO 10,20,30
                m = skip(j)
                if m < n and data[m] == 0x2C:
                    j = number(m + 1, kw)
                else:
                    break
            k = j
            continue
        elif b in (THEN, RUN):
            k = number(k + 1, b)
            continue
        elif b == LIST:
            j = number(k + 1, b)
            m = skip(j)
            if m < n and data[m] == MINUS:
                j = number(m + 1, b)
            k = j
            continue
        k += 1


# -- a program --------------------------------------------------------------------------------
@dataclass
class Program:
    lines: list[Line]  # the numbered lines, in the file's order
    problems: list[Problem]
    by_number: dict[int, Line]

    @property
    def ok(self) -> bool:
        return not any(p.severity == "error" for p in self.problems)

    def line_of_number(self, number: int) -> Line | None:
        return self.by_number.get(number)


def split_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def listing_length(line: Line) -> int:
    """The characters LIST shows for a line: the number, a space, keywords spelled out and
    each control code as one character."""
    size = len(str(line.number)) + 1 if line.number is not None else 0
    quote = False
    for b in line.data:
        if b == 0x22:
            quote = not quote
        size += len(KEYWORDS[b - 0x80]) if 0x80 <= b <= 0xCB and not quote else 1
    return size


def analyse(text: str) -> Program:
    """Tokenize every line and check the program (the diagnostics)."""
    lines: list[Line] = []
    problems: list[Problem] = []
    by_number: dict[int, Line] = {}
    last: int | None = None
    for index, src in enumerate(split_lines(text)):
        if not src.strip():
            continue
        line = crunch(src, index)
        problems += line.problems
        if line.number is None:
            problems.append(Problem(index, 0, len(src), "error",
                                    "a line without a line number", "no-number"))  # fmt: skip
            continue
        a, b = line.number_span
        if line.number > MAX_LINE_NUMBER:
            problems.append(Problem(index, a, b, "error",
                                    f"line number {line.number} over {MAX_LINE_NUMBER}",
                                    "line-number"))  # fmt: skip
        elif line.number in by_number:
            first = by_number[line.number].index + 1
            problems.append(Problem(index, a, b, "error",
                                    f"line {line.number} again (first on line {first}): the C64 "
                                    "would keep only the last", "duplicate"))  # fmt: skip
        elif last is not None and line.number < last:
            problems.append(Problem(index, a, b, "error",
                                    f"line {line.number} after line {last}: the lines must go "
                                    "up (C64: Renumber BASIC)", "order"))  # fmt: skip
        if line.number not in by_number:
            by_number[line.number] = line
        last = line.number if last is None else max(last, line.number)
        if not line.data:
            problems.append(Problem(index, a, b, "warning",
                                    f"line {line.number} is empty (typed on a C64 it deletes "
                                    "the line)", "empty"))  # fmt: skip
        if len(line.data) > MAX_LINE_BYTES - 5:
            problems.append(Problem(index, 0, len(src), "warning",
                                    f"{len(line.data)} bytes tokenized: over the 250 a BASIC "
                                    "line can hold", "long"))  # fmt: skip
        elif (size := listing_length(line)) > SCREEN_LINE:
            problems.append(Problem(index, 0, len(src), "info",
                                    f"LIST shows {size} characters: over the 80 the C64's screen "
                                    "editor takes (it runs, but cannot be edited on the C64)",
                                    "screen"))  # fmt: skip
        lines.append(line)
    for line in lines:
        for t in line.targets:
            if t.number not in by_number:
                problems.append(Problem(line.index, t.start, t.end, "warning",
                                        f"there is no line {t.number}", "target"))  # fmt: skip
    problems += variable_problems(lines)
    size = sum(len(ln.data) + 5 for ln in lines) + 2
    if size > MAX_PROGRAM:
        problems.append(Problem(0, 0, 0, "error",
                                f"the program is {size} bytes: over the {MAX_PROGRAM} of "
                                "BASIC's memory", "size"))  # fmt: skip
    problems.sort(key=lambda p: (p.line, p.start))
    return Program(lines, problems, by_number)


def link(lines: Iterable[Line], load: int = LOAD_ADDRESS) -> bytes:
    """The ``.prg``: the load address, then each line (link to the next line, line number,
    text, 0), then two zero bytes."""
    out = bytearray(load.to_bytes(2, "little"))
    addr = load
    for line in lines:
        assert line.number is not None
        size = 4 + len(line.data) + 1
        addr += size
        out += addr.to_bytes(2, "little") + (line.number & 0xFFFF).to_bytes(2, "little")
        out += line.data + b"\0"
    out += b"\0\0"
    return bytes(out)


def tokenize(text: str, load: int = LOAD_ADDRESS) -> tuple[bytes | None, Program]:
    """The ``.prg`` of a listing (None when it has errors) and the analysis."""
    program = analyse(text)
    return (link(program.lines, load) if program.ok else None), program


# -- listing a .prg -----------------------------------------------------------------------------
def detokenize_line(data: bytes) -> str:
    out: list[str] = []
    quote = False
    mode = "code"
    for b in data:
        if b == 0x22:
            quote = not quote
            out.append('"')
            continue
        if quote or mode != "code":
            if mode == "data" and not quote and b == 0x3A:
                mode = "code"
                out.append(":")
                continue
            out.append(byte_text(b))
            continue
        if 0x80 <= b <= 0xCB:
            out.append(KEYWORDS[b - 0x80])
            if b == DATA:
                mode = "data"
            elif b == REM:
                mode = "rem"
            continue
        if b >= 0x80 and not 0xC1 <= b <= 0xDA and b != 0xFF:
            out.append(f"{{${b:02x}}}")
            continue
        out.append(byte_text(b, quoted=False))
    return "".join(out)


def detokenize(prg: bytes) -> tuple[str, int]:
    """The listing of a BASIC ``.prg`` (lower case, petcat's text form) and its load
    address; ``ValueError`` when it is no BASIC program."""
    if len(prg) < 4:
        raise ValueError("too short for a BASIC program")
    load = prg[0] | prg[1] << 8
    body = prg[2:]
    lines: list[str] = []
    pos = 0
    while True:
        if pos + 2 > len(body):
            if lines:
                break  # no end marker: list what is there
            raise ValueError("no BASIC line at the start")
        nxt = body[pos] | body[pos + 1] << 8
        if nxt == 0:
            break
        if pos + 4 > len(body):
            raise ValueError("a BASIC line is cut off")
        number = body[pos + 2] | body[pos + 3] << 8
        end = body.find(b"\0", pos + 4)
        if end < 0:
            raise ValueError(f"line {number} has no end")
        if nxt <= load + pos and len(lines) == 0:
            raise ValueError("the line links do not point forward: not a BASIC program")
        lines.append(f"{number} {detokenize_line(body[pos + 4 : end])}")
        if len(lines) >= MAX_LINES:
            raise ValueError(f"over {MAX_LINES} lines")
        pos = end + 1
    return "\n".join(lines) + "\n", load


# -- renumbering ---------------------------------------------------------------------------------
def renumber(text: str, start: int = 10, step: int = 10) -> tuple[str, int] | str:
    """The listing renumbered from ``start`` by ``step``: the line numbers and every target
    (GOTO, GOSUB, GO TO, THEN, ON … GOTO / GOSUB, RUN, LIST). Returns the new text and how
    many targets pointed nowhere (left as they are), or why it cannot be renumbered."""
    if start < 0 or step < 1:
        return "the start must be 0 or more and the step 1 or more"
    program = analyse(text)
    blocking = [p for p in program.problems if p.code in ("no-number", "duplicate", "order",
                                                         "line-number")]  # fmt: skip
    if blocking:
        p = blocking[0]
        return f"line {p.line + 1}: {p.message}; fix that first"
    count = len(program.lines)
    if count and start + step * (count - 1) > MAX_LINE_NUMBER:
        return f"{count} lines from {start} by {step} go over {MAX_LINE_NUMBER}"
    mapping = {ln.number: start + step * k for k, ln in enumerate(program.lines)}
    src = split_lines(text)
    missing = 0
    for line in program.lines:
        edits: list[tuple[int, int, str]] = []
        a, b = line.number_span
        edits.append((a, b, str(mapping[line.number])))
        for t in line.targets:
            if t.number in mapping:
                edits.append((t.start, t.end, str(mapping[t.number])))
            else:
                missing += 1
        s = src[line.index]
        for a, b, new in sorted(edits, reverse=True):
            s = s[:a] + new + s[b:]
        src[line.index] = s
    eol = "\r\n" if "\r\n" in text else "\n"
    return eol.join(src), missing


# -- variables ------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Variable:
    name: str  # as written, upper case: SCORE$
    key: str  # what BASIC stores: the first two letters and the type: SC$
    array: bool
    line: int
    start: int
    end: int


def variables(lines: Iterable[Line]) -> list[Variable]:
    out: list[Variable] = []
    for line in lines:
        prev_fn = False
        for p in line.pieces:
            if p.kind == "keyword":
                prev_fn = p.value == 0xA5  # FN name: a function, not a variable
                continue
            if p.kind != "variable":
                if p.kind not in ("op",) or line.text[p.start] != " ":
                    prev_fn = prev_fn and line.text[p.start : p.end].strip() == ""
                continue
            if prev_fn:
                prev_fn = False
                continue
            name = line.text[p.start : p.end].upper()
            suffix = name[-1] if name[-1] in "$%" else ""
            stem = name[:-1] if suffix else name
            after = line.text[p.end : p.end + 1]
            out.append(Variable(name, stem[:2] + suffix, after == "(", line.index, p.start,
                                p.end))  # fmt: skip
    return out


def variable_problems(lines: list[Line]) -> list[Problem]:
    """Names that are one variable to BASIC V2 (only two letters count), and keywords found
    inside names (FORT is FOR T, TOTAL is TO TAL)."""
    problems: list[Problem] = []
    groups: dict[tuple[str, bool], dict[str, Variable]] = {}
    for v in variables(lines):
        groups.setdefault((v.key, v.array), {}).setdefault(v.name, v)
    for (key, array), names in groups.items():
        if len(names) < 2:
            continue
        all_names = sorted(names)
        for name, v in names.items():
            others = ", ".join(x for x in all_names if x != name)
            kind = "array" if array else "variable"
            problems.append(Problem(v.line, v.start, v.end, "warning",
                                    f"{name} and {others} are the same {kind} {key}: BASIC V2 "
                                    "only tells names apart by their first two letters",
                                    "same-variable"))  # fmt: skip
    for line in lines:
        problems += _keywords_in_names(line)
        problems += shifted_keywords(line)
    return problems


def _keywords_in_names(line: Line) -> list[Problem]:
    """A word written without spaces that the C64 splits around a keyword, where that reads
    wrong: a name of two or more letters touches the keyword (``score`` is SC OR E), the
    word is used like a variable (``fort=1`` without a TO, ``done$``), or a statement
    keyword lands in the middle of a statement (``x=fort+1``)."""
    data, cols, text = line.data, line.columns, line.text
    start_at: dict[int, bool] = {}  # a keyword's column -> it starts a statement
    stmt_of: dict[int, int] = {}  # a keyword's column -> its statement
    stmts: list[set[int]] = [set()]
    at_start = True
    quote = False
    for k, b in enumerate(data):
        if b == 0x22:
            quote = not quote
            at_start = False
        elif quote or b == 0x20:
            continue
        elif b == 0x3A:
            stmts.append(set())
            at_start = True
        elif 0x80 <= b <= 0xCB:
            start_at[cols[k]] = at_start
            stmt_of[cols[k]] = len(stmts) - 1
            stmts[-1].add(b)
            at_start = b == THEN
        else:
            at_start = False
    out: list[Problem] = []
    pieces = [p for p in line.pieces if p.kind in ("keyword", "variable")]
    starts = [p.start for p in pieces]
    for a, b in _words(text, line):
        inside = pieces[bisect.bisect_left(starts, a) : bisect.bisect_left(starts, b)]
        kws = [p for p in inside if p.kind == "keyword"]
        names = [p for p in inside if p.kind == "variable"]
        if not kws or not names:
            continue
        bad = any(
            v.end - v.start >= 2 and (v.end == kw.start or v.start == kw.end)
            for kw in kws
            for v in names
        )
        first = kws[0]
        toks = stmts[stmt_of.get(first.start, 0)]
        spelled = KEYWORDS[first.value - 0x80]
        if not bad and first.start == a and text[b : b + 1] in ("=", "$", "%", "("):
            bad = not (
                (first.value == 0x81 and TO in toks)
                or (first.value == IF and THEN in toks)
                or spelled.endswith(("(", "$"))
            )
        if not bad:
            bad = any(
                kw.value in STATEMENTS
                and kw.value not in (GOTO, GOSUB)
                and not start_at.get(kw.start, True)
                for kw in kws
            )
        if bad:
            parts = " ".join(text[p.start : p.end].upper() for p in inside)
            out.append(Problem(line.index, a, b, "warning",
                               f"{text[a:b].upper()} reads as {parts}: BASIC V2 finds keywords "
                               "inside names; rename it or put spaces in",
                               "keyword-in-name"))  # fmt: skip
    return out


def _words(text: str, line: Line) -> list[tuple[int, int]]:
    """Runs of letters and digits outside strings, comments and data (starting with a
    letter), with a ``$`` / ``%`` after them."""
    skip = bytearray(len(text) + 1)
    for p in line.pieces:
        if p.kind in ("string", "comment", "data", "control", "lineno"):
            for k in range(p.start, min(p.end, len(text))):
                skip[k] = 1
    out: list[tuple[int, int]] = []
    i = 0
    n = len(text)
    while i < n:
        if not skip[i] and text[i].isascii() and text[i].isalpha() and text[i].islower():
            j = i
            while (
                j < n
                and not skip[j]
                and text[j].isascii()
                and (text[j].islower() or text[j].isdigit())
            ):
                j += 1
            if j - i >= 3:
                out.append((i, j))
            i = j
        else:
            i += 1
    return out


def shifted_keywords(line: Line) -> list[Problem]:
    """Keywords written in capitals (``PRINT``): capitals are shifted characters in the
    text form, so the C64 sees no keyword."""
    out: list[Problem] = []
    text = line.text
    n = len(text)
    covered = bytearray(n + 1)
    for p in line.pieces:
        if p.kind in ("string", "comment", "data", "control"):
            for k in range(p.start, min(p.end, n)):
                covered[k] = 1
    i = 0
    while i < n:
        if not covered[i] and "A" <= text[i] <= "Z":
            j = i
            while j < n and not covered[j] and ("A" <= text[j] <= "Z" or text[j] in "$#("):
                j += 1
            word = text[i:j].lower()
            if any(word.startswith(kw) for kw in WORD_KEYWORDS if len(kw) >= 3):
                out.append(Problem(line.index, i, j, "warning",
                                   f"{text[i:j]} is in capitals: in petcat's text form capitals "
                                   f"are shifted characters, not a keyword; write {word}",
                                   "capitals"))  # fmt: skip
            i = j
        else:
            i += 1
    return out
