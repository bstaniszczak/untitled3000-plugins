"""Structured BASIC (``.sbas`` files): BASIC V2 without line numbers, compiled into a
normal numbered BASIC V2 listing (then tokenized by :mod:`basic`).

* Labels: ``name:`` at the start of a line; ``GOTO name``, ``GOSUB name``, ``IF … THEN
  name``, ``ON k GOTO a, b, c``, ``RUN name``. No line numbers in the source.
* Keywords and names in any case (``PRINT`` = ``print``); strings and DATA text keep
  petcat's text form (capitals are shifted characters, ``{clr}`` …).
* Free indentation, blank lines, comments after ``'`` (dropped), ``REM`` (kept, or dropped
  with ``strip_rem``), a ``\\`` at the end of a line continues it on the next.
* Long names (``score``, ``player_x$``) become unique two-letter BASIC V2 names (``sc``,
  ``pl$``), the type suffix kept, never a keyword; names of one or two characters stay.
  ``ti``, ``ti$`` and ``st`` are the C64's.
* ``const NAME = 53280`` (a number, ``$d020`` / ``%1010``, or a string) is put in where the
  name is used; ``$hex`` and ``%binary`` numbers become decimal.
* Blocks: ``IF cond THEN`` … [``ELSEIF cond THEN`` …] [``ELSE`` …] ``END IF``;
  ``DO`` [``WHILE`` / ``UNTIL`` cond] … ``LOOP`` [``WHILE`` / ``UNTIL`` cond], ``WHILE``
  cond … ``WEND``, ``EXIT DO`` / ``EXIT WHILE``: lowered to IF … THEN / GOTO.
* Statements of several source lines share a numbered line (joined with ``:``) up to 80
  characters, except at a jump target, after an IF line (the rest of the line belongs to
  the IF), after GOTO / RETURN / END / RUN / STOP / REM.

Pure Python, no editor API.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import basic

RESERVED = frozenset({"do", "loop", "while", "until", "wend", "exit", "else", "elseif",
                      "endif", "const"})  # fmt: skip
SYSTEM_NAMES = frozenset({"ti", "st"})  # the C64's TI / TI$ / ST: kept as they are
TWO_LETTER_KEYWORDS = frozenset(kw for kw in basic.KEYWORDS if len(kw) == 2 and kw.isalpha())
TERMINAL = frozenset({"goto", "return", "end", "run", "stop", "rem", "go"})
REF_WIDTH = 5  # the digits a line number may take (packing measures label references so)
MAX_SOURCE_LINES = 20000


@dataclass
class Tok:
    kind: str  # kw, name, num, str, op, colon, word (a structured word), raw, ref
    text: str
    line: int  # 0-based source line
    col: int
    end: int = 0  # the column after it (in its line)
    label: str = ""  # ref: the label


@dataclass
class Item:
    """One source line's statements (or a generated one) on their way into a numbered line."""

    toks: list[Tok]
    line: int  # its source line
    labels: list[str] = field(default_factory=list)
    ends_line: bool = False  # nothing may follow it on its numbered line


@dataclass
class GenLine:
    number: int
    text: str
    parts: list[tuple[int, int, int]]  # (start, end) columns of the text, source line


@dataclass
class Output:
    text: str = ""  # the numbered listing
    lines: list[GenLine] = field(default_factory=list)
    by_source: dict[int, int] = field(default_factory=dict)  # source line -> line number
    names: dict[str, str] = field(default_factory=dict)  # source name -> BASIC name
    labels: dict[str, int] = field(default_factory=dict)  # label -> line number
    label_lines: dict[str, int] = field(default_factory=dict)  # label -> source line
    consts: dict[str, str] = field(default_factory=dict)
    problems: list[basic.Problem] = field(default_factory=list)
    refs: list[Tok] = field(default_factory=list)  # label references (go to definition)

    @property
    def ok(self) -> bool:
        return not any(p.severity == "error" for p in self.problems)

    def source_of(self, number: int) -> int | None:
        """The (first) source line of a BASIC line number."""
        for gl in self.lines:
            if gl.number == number:
                return gl.parts[0][2] if gl.parts else None
        return None

    def basic_name(self, name: str) -> str:
        """``score$`` -> ``sc$`` (the name as written in BASIC)."""
        low = name.lower()
        suffix = low[-1] if low[-1:] in ("$", "%") else ""
        stem = low[:-1] if suffix else low
        return self.names.get(stem, stem) + suffix


# -- lexing ---------------------------------------------------------------------------------
def _logical_lines(text: str) -> list[list[tuple[int, str]]]:
    """Source lines joined where one ends with ``\\`` (outside a string or comment): each
    logical line is a list of (source line, its text)."""
    out: list[list[tuple[int, str]]] = []
    pending: list[tuple[int, str]] = []
    for index, src in enumerate(basic.split_lines(text)[:MAX_SOURCE_LINES]):
        cut = _code_end(src)
        if src[:cut].rstrip().endswith("\\"):
            body = src[:cut].rstrip()
            pending.append((index, body[:-1]))
            continue
        pending.append((index, src))
        out.append(pending)
        pending = []
    if pending:
        out.append(pending)
    return out


def _code_end(src: str) -> int:
    """Where the code of a line ends: at a ``'`` outside a string (or the end)."""
    quote = False
    low = src.lower()
    for i, c in enumerate(src):
        if c == '"':
            quote = not quote
        elif not quote and c == "'":
            return i
        elif not quote and low.startswith("rem", i) and (i == 0 or not low[i - 1].isalnum()):
            return len(src)  # REM text is the rest of the line
    return len(src)


def lex(parts: list[tuple[int, str]], problems: list[basic.Problem]) -> list[Tok]:
    toks: list[Tok] = []

    def problem(line: int, a: int, b: int, msg: str, sev: basic.Severity = "error") -> None:
        problems.append(basic.Problem(line, a, b, sev, msg))

    data_mode = False
    for index, src in parts:
        n = len(src)
        i = 0
        while i < n:
            c = src[i]
            if data_mode:  # DATA: kept as written up to a colon outside quotes
                j = i
                quote = False
                while j < n and (quote or src[j] not in ":'"):
                    if src[j] == '"':
                        quote = not quote
                    j += 1
                toks.append(Tok("raw", src[i:j].rstrip(), index, i, j))
                i = j
                if j >= n or src[j] == "'":
                    break
                data_mode = False
                continue
            if c in " \t":
                i += 1
                continue
            if c == "'":
                break
            if c == '"':
                j = src.find('"', i + 1)
                j = n if j < 0 else j + 1
                toks.append(Tok("str", src[i:j], index, i, j))
                i = j
                continue
            if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
                j = i
                while j < n and (src[j].isdigit() or src[j] == "."):
                    j += 1
                if j < n and src[j] in "eE":
                    k = j + 1
                    if k < n and src[k] in "+-":
                        k += 1
                    if k < n and src[k].isdigit():
                        j = k
                        while j < n and src[j].isdigit():
                            j += 1
                toks.append(Tok("num", src[i:j].lower(), index, i, j))
                i = j
                continue
            if (
                c in "$%"
                and i + 1 < n
                and (
                    (c == "$" and src[i + 1] in "0123456789abcdefABCDEF")
                    or (c == "%" and src[i + 1] in "01")
                )
            ):
                j = i + 1
                digits = "0123456789abcdefABCDEF" if c == "$" else "01"
                while j < n and src[j] in digits:
                    j += 1
                value = int(src[i + 1 : j], 16 if c == "$" else 2)
                if value > 0xFFFF:
                    problem(index, i, j, f"{src[i:j]} is over 65535")
                toks.append(Tok("num", str(value), index, i, j))
                i = j
                continue
            if c.isascii() and (c.isalpha() or c == "_"):
                j = i
                while j < n and src[j].isascii() and (src[j].isalnum() or src[j] == "_"):
                    j += 1
                low = src[i:j].lower()
                nxt = src[j : j + 1]
                if nxt in ("$", "(", "#") and low + nxt in basic.TOKENS:
                    toks.append(Tok("kw", low + nxt, index, i, j + 1))
                    i = j + 1
                    continue
                if low in basic.TOKENS:
                    toks.append(Tok("kw", low, index, i, j))
                    i = j
                    if low == "rem":
                        toks.append(Tok("raw", src[j:], index, j, n))
                        i = n
                    elif low == "data":
                        data_mode = True
                    continue
                if low in RESERVED:
                    toks.append(Tok("word", low, index, i, j))
                    i = j
                    continue
                if nxt in ("$", "%"):
                    j += 1
                    low += nxt
                toks.append(Tok("name", low, index, i, j))
                i = j
                continue
            if c == "?":
                toks.append(Tok("kw", "print", index, i, i + 1))
                i += 1
                continue
            if c == ":":
                toks.append(Tok("colon", ":", index, i, i + 1))
                i += 1
                continue
            if c in "<>=" and src[i + 1 : i + 2] in ("<", ">", "=") and c != src[i + 1]:
                toks.append(Tok("op", src[i : i + 2], index, i, i + 2))
                i += 2
                continue
            if c in "+-*/^(),;#<>=@&.[]!\\|" or c == "~":
                toks.append(Tok("op", c, index, i, i + 1))
                i += 1
                continue
            problem(index, i, i + 1, f"{c!r} cannot be used here")
            i += 1
    return toks


# -- names ----------------------------------------------------------------------------------
def _stem(name: str) -> str:
    return name[:-1] if name[-1:] in ("$", "%") else name


def _usable(code: str, taken: set[str]) -> bool:
    return (
        code not in taken
        and code not in TWO_LETTER_KEYWORDS
        and code not in SYSTEM_NAMES
        and code.isascii()
        and code[:1].isalpha()
        and all(ch.isalnum() for ch in code)
    )


def map_names(names: list[str]) -> dict[str, str]:
    """Each source name (without its suffix, in order of appearance) -> a unique BASIC V2
    name of one or two characters. Short valid names stay; long ones take their first
    letter and the next letter that is free, else any free pair."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    for stem in names:  # short names first: they keep their spelling
        if len(stem) <= 2 and (stem in SYSTEM_NAMES or _usable(stem, set())):
            out[stem] = stem
            taken.add(stem)
    letters = "abcdefghijklmnopqrstuvwxyz"
    for stem in names:
        if stem in out:
            continue
        clean = "".join(ch for ch in stem if ch.isalnum())
        first = clean[0] if clean and clean[0].isalpha() else "a"
        options = [first + ch for ch in clean[1:]]
        options += [first + ch for ch in letters + "0123456789"]
        options += [a + b for a in letters for b in letters + "0123456789"]
        code = next((o for o in options if _usable(o, taken)), None)
        if code is None:  # 26 * 36 names: more than a program has
            code = "zz"
        out[stem] = code
        taken.add(code)
    return out


# -- compiling ------------------------------------------------------------------------------
class _Compiler:
    def __init__(self, text: str, start: int, step: int, pack: bool, strip_rem: bool) -> None:
        self.start, self.step, self.pack, self.strip_rem = start, step, pack, strip_rem
        self.out = Output()
        self.problems = self.out.problems
        self.logical = _logical_lines(text)
        self.lines: list[list[Tok]] = [lex(parts, self.problems) for parts in self.logical]
        self.items: list[Item] = []
        self.pending_labels: list[str] = []
        self.counter = 0
        self.used: set[str] = set()  # the labels some jump goes to
        self.blocks: list[dict[str, object]] = []

    def problem(self, tok: Tok, msg: str, sev: basic.Severity = "error", code: str = "") -> None:
        self.problems.append(basic.Problem(tok.line, tok.col, tok.end or tok.col + 1, sev, msg,
                                           code))  # fmt: skip

    def new_label(self) -> str:
        self.counter += 1
        return f"\0{self.counter}"

    # pass 1: labels and constants
    def collect(self) -> None:
        for toks in self.lines:
            if len(toks) >= 2 and toks[0].kind == "name" and toks[1].kind == "colon":
                name = toks[0].text
                if name in self.out.label_lines:
                    first = self.out.label_lines[name] + 1
                    self.problem(toks[0], f"label {name} again (first on line {first})",
                                 code="duplicate-label")  # fmt: skip
                elif name[-1] in "$%":
                    self.problem(toks[0], f"a label cannot end with {name[-1]}")
                else:
                    self.out.label_lines[name] = toks[0].line
            if toks and toks[0].kind == "word" and toks[0].text == "const":
                ok = (
                    len(toks) >= 4
                    and toks[1].kind == "name"
                    and toks[2].text == "="
                    and (
                        (len(toks) == 4 and toks[3].kind in ("num", "str"))
                        or (len(toks) == 5 and toks[3].text == "-" and toks[4].kind == "num")
                    )
                )
                if not ok:
                    self.problem(toks[0], "const NAME = a number or a string")
                    continue
                value = "".join(t.text for t in toks[3:])
                self.out.consts[toks[1].text] = value

    # pass 2: statements into items
    def compile(self) -> None:
        self.collect()
        names: list[str] = []
        for toks in self.lines:
            for t in toks:
                if t.kind == "name" and t.text not in self.out.consts:
                    stem = _stem(t.text)
                    if stem in self.out.label_lines:
                        continue
                    if stem not in names:
                        names.append(stem)
        self.out.names = map_names(names)
        for toks in self.lines:
            self.line(toks)
        for b in self.blocks:
            tok = b["tok"]
            assert isinstance(tok, Tok)
            self.problem(tok, f"{tok.text.upper()} without its end "
                         f"({'END IF' if b['kind'] == 'if' else 'LOOP / WEND'})")  # fmt: skip
        self.check_assigned()
        self.number()

    def emit(self, toks: list[Tok], line: int, ends: bool = False) -> None:
        item = Item(toks, line, self.pending_labels, ends)
        self.pending_labels = []
        self.items.append(item)

    def place(self, label: str) -> None:
        self.pending_labels.append(label)

    def ref(self, label: str, tok: Tok) -> Tok:
        self.used.add(label)
        return Tok("ref", label, tok.line, tok.col, tok.end, label)

    def line(self, toks: list[Tok]) -> None:
        if not toks:
            return
        if len(toks) >= 2 and toks[0].kind == "name" and toks[1].kind == "colon":
            if toks[0].text in self.out.label_lines:
                self.place(toks[0].text)
            toks = toks[2:]
            if not toks:
                return
        head = toks[0]
        word = head.text if head.kind in ("word", "kw") else ""
        if word == "const":
            return
        # block IF
        if word == "if" and toks[-1].kind == "kw" and toks[-1].text == "then" and len(toks) > 2:
            nxt = self.new_label()
            end = self.new_label()
            self.blocks.append({"kind": "if", "tok": head, "next": nxt, "end": end})
            self.cond_jump(toks[1:-1], nxt, head, negate=True)
            return
        if (
            word in ("elseif", "else")
            or (word == "end" and len(toks) == 2 and toks[1].text == "if")
            or word == "endif"
        ):
            self.block_if(toks, word)
            return
        if word in ("do", "while"):
            top, end = self.new_label(), self.new_label()
            self.place(top)
            self.blocks.append({"kind": "loop", "tok": head, "top": top, "end": end,
                                "wend": word == "while"})  # fmt: skip
            cond = toks[1:]
            if word == "while":
                cond = [Tok("word", "while", head.line, head.col), *toks[1:]]
            if cond:
                self.loop_cond(cond, end, head, at_top=True)
            return
        if word in ("loop", "wend"):
            block = self.blocks.pop() if self.blocks and self.blocks[-1]["kind"] == "loop" else None
            if block is None:
                self.problem(head, f"{word.upper()} without DO / WHILE")
                return
            if (word == "wend") != bool(block["wend"]):
                self.problem(head, "WHILE ends with WEND, DO with LOOP")
            top, end = str(block["top"]), str(block["end"])
            if len(toks) > 1:
                self.loop_cond(toks[1:], top, head, at_top=False)
            else:
                self.emit([Tok("kw", "goto", head.line, head.col), self.ref(top, head)],
                          head.line, ends=True)  # fmt: skip
            self.place(end)
            return
        if word == "exit":
            loop = next((b for b in reversed(self.blocks) if b["kind"] == "loop"), None)
            if loop is None:
                self.problem(head, "EXIT outside DO … LOOP / WHILE … WEND")
                return
            self.emit([Tok("kw", "goto", head.line, head.col), self.ref(str(loop["end"]), head)],
                      head.line, ends=True)  # fmt: skip
            return
        if head.kind == "word":
            self.problem(head, f"{head.text.upper()} cannot start a statement here")
            return
        self.statements(toks)

    def block_if(self, toks: list[Tok], word: str) -> None:
        head = toks[0]
        block = self.blocks[-1] if self.blocks and self.blocks[-1]["kind"] == "if" else None
        if block is None:
            self.problem(head, f"{' '.join(t.text for t in toks[:2]).upper()} without IF … THEN")
            return
        end = str(block["end"])
        if word in ("elseif", "else"):
            if block.get("else"):
                self.problem(head, "ELSE already came in this IF")
                return
            if not self.falls_out():
                self.emit([Tok("kw", "goto", head.line, head.col), self.ref(end, head)],
                          head.line, ends=True)  # fmt: skip
            self.place(str(block["next"]))
            cond = toks[1:]
            if word == "else" and cond and cond[0].text == "if":
                cond = cond[1:]
                word = "elseif"
            if word == "elseif":
                if not cond or cond[-1].text != "then" or len(cond) < 2:
                    self.problem(head, "ELSEIF condition THEN")
                    return
                nxt = self.new_label()
                block["next"] = nxt
                self.cond_jump(cond[:-1], nxt, head, negate=True)
            else:
                if len(toks) > 1:
                    self.problem(toks[1], "ELSE stands alone on its line")
                block["else"] = True
                block["next"] = None
            return
        self.blocks.pop()
        if block.get("next"):
            self.place(str(block["next"]))
        self.place(end)

    def falls_out(self) -> bool:
        """The branch so far ends with a GOTO / RETURN / END … that always runs (not under
        an IF, no label in between): the jump past the rest of the IF block is not needed."""
        if not self.items or self.pending_labels:
            return False
        toks = self.items[-1].toks
        if any(t.kind == "kw" and t.text == "if" for t in toks):
            return False
        last = max((i for i, t in enumerate(toks) if t.kind == "colon"), default=-1)
        first = toks[last + 1] if last + 1 < len(toks) else None
        return (
            first is not None
            and first.kind == "kw"
            and first.text in ("goto", "return", "end", "run", "stop")
        )

    def cond_jump(self, cond: list[Tok], label: str, at: Tok, negate: bool) -> None:
        """``IF (cond)=0 THEN label`` (negate) or ``IF cond THEN label``."""
        if not cond:
            self.problem(at, "a condition is missing")
            return
        body = self.expression(cond)
        line = at.line
        if negate:
            toks = [Tok("kw", "if", line, at.col), Tok("op", "(", line, at.col), *body,
                    Tok("op", ")", line, at.col), Tok("kw", "=", line, at.col),
                    Tok("num", "0", line, at.col)]  # fmt: skip
        else:
            toks = [Tok("kw", "if", line, at.col), *body]
        toks += [Tok("kw", "then", line, at.col), self.ref(label, at)]
        self.emit(toks, line, ends=True)

    def loop_cond(self, cond: list[Tok], label: str, at: Tok, at_top: bool) -> None:
        kind = cond[0].text if cond[0].kind == "word" else ""
        if kind not in ("while", "until"):
            self.problem(cond[0], "WHILE or UNTIL and a condition")
            return
        # at the top: leave when WHILE is false / UNTIL is true; at the bottom: loop back
        # when WHILE is true / UNTIL is false
        negate = (kind == "while") == at_top
        self.cond_jump(cond[1:], label, cond[0], negate=negate)

    def expression(self, toks: list[Tok]) -> list[Tok]:
        out: list[Tok] = []
        for t in toks:
            if t.kind == "name" and t.text in self.out.consts:
                out.append(Tok("num" if self.out.consts[t.text][0] != '"' else "str",
                               self.out.consts[t.text], t.line, t.col, t.end))  # fmt: skip
            elif t.kind == "name" and t.text in self.out.label_lines:
                self.problem(t, f"{t.text} is a label, not a value")
                out.append(t)
            else:
                out.append(t)
        return out

    def statements(self, toks: list[Tok]) -> None:
        out: list[Tok] = []
        i = 0
        n = len(toks)
        stmt_start = True
        last_head = ""
        has_if = False
        while i < n:
            t = toks[i]
            if t.kind == "colon":
                out.append(t)
                stmt_start = True
                i += 1
                continue
            stmt_start_before = stmt_start
            if stmt_start:
                last_head = t.text if t.kind == "kw" else ""
                if self.strip_rem and t.kind == "kw" and t.text == "rem":
                    while out and out[-1].kind == "colon":
                        out.pop()
                    break
            stmt_start = t.kind == "kw" and t.text == "then"
            if t.kind == "kw" and t.text == "if":
                has_if = True
            if t.kind == "kw" and (
                t.text in ("goto", "gosub", "run")
                or (t.text == "go" and i + 1 < n and toks[i + 1].text == "to")
            ):
                out.append(t)
                i += 1
                if t.text == "go":
                    out.append(toks[i])
                    i += 1
                i = self.targets(toks, i, out, many=t.text != "run", optional=t.text == "run")
                continue
            if t.kind == "kw" and t.text == "then":
                out.append(t)
                i += 1
                if i < n and toks[i].kind == "num":
                    self.problem(toks[i], "no line numbers in structured BASIC: jump to a label")
                elif (
                    i < n
                    and toks[i].kind == "name"
                    and toks[i].text in self.out.label_lines
                    and (i + 1 >= n or toks[i + 1].text not in ("=", "("))
                ):
                    out.append(self.ref(toks[i].text, toks[i]))
                    self.out.refs.append(self.ref(toks[i].text, toks[i]))
                    i += 1
                    stmt_start = False
                continue
            if (
                t.kind == "kw"
                and t.text == "restore"
                and i + 1 < n
                and toks[i + 1].kind in ("name", "num")
            ):
                self.problem(toks[i + 1], "RESTORE in BASIC V2 takes no line: it always starts "
                             "again at the first DATA")  # fmt: skip
            if t.kind == "word" and t.text == "exit" and stmt_start_before:
                loop = next((b for b in reversed(self.blocks) if b["kind"] == "loop"), None)
                if loop is None:
                    self.problem(t, "EXIT outside DO … LOOP / WHILE … WEND")
                else:
                    out += [Tok("kw", "goto", t.line, t.col, t.end), self.ref(str(loop["end"]), t)]
                    last_head = "goto"
                i += 1
                if i < n and toks[i].kind == "word" and toks[i].text in ("do", "while"):
                    i += 1
                continue
            if t.kind == "word":
                self.problem(t, f"{t.text.upper()} cannot be used inside a statement")
            out.append(t)
            i += 1
        out = self.expression(out)
        if not out:
            return
        ends = (
            has_if or last_head in TERMINAL or any(t.kind == "kw" and t.text == "rem" for t in out)
        )
        self.emit(out, toks[0].line, ends=ends)

    def targets(self, toks: list[Tok], i: int, out: list[Tok], many: bool, optional: bool) -> int:
        n = len(toks)
        while True:
            if i >= n or toks[i].kind not in ("name", "num"):
                if not optional:
                    at = toks[i] if i < n else toks[-1]
                    self.problem(at, "a label is missing")
                return i
            t = toks[i]
            if t.kind == "num":
                self.problem(t, "no line numbers in structured BASIC: jump to a label")
                out.append(t)
            elif t.text not in self.out.label_lines:
                self.problem(t, f"there is no label {t.text}", code="label")
                out.append(Tok("bad", t.text, t.line, t.col, t.end))
            else:
                ref = self.ref(t.text, t)
                out.append(ref)
                self.out.refs.append(ref)
            i += 1
            if many and i < n and toks[i].text == ",":
                out.append(toks[i])
                i += 1
                continue
            return i

    # variables used before they get a value (in the order of the text)
    def check_assigned(self) -> None:
        assigned: set[str] = set()
        warned: set[str] = set()
        for item in self.items:
            toks = item.toks
            stmt: list[Tok] = []
            for t in [*toks, Tok("colon", ":", 0, 0)]:
                if t.kind == "colon" or (t.kind == "kw" and t.text == "then"):
                    self._assign_statement(stmt, assigned, warned)
                    stmt = []
                else:
                    stmt.append(t)

    def _assign_statement(self, stmt: list[Tok], assigned: set[str], warned: set[str]) -> None:
        if not stmt:
            return
        head = stmt[0]
        targets: set[int] = set()
        if head.kind == "name":
            targets.add(0)
        elif head.kind == "kw" and head.text in ("let", "for") and len(stmt) > 1:
            targets.add(1)
        elif head.kind == "kw" and head.text in ("input", "input#", "read", "get", "dim"):
            depth = 0
            for k, t in enumerate(stmt[1:], 1):
                if t.text == "(":
                    depth += 1
                elif t.text == ")":
                    depth -= 1
                elif t.kind == "name" and depth == 0:
                    targets.add(k)
        elif head.kind == "kw" and head.text == "def":
            return  # DEF FN name(x)=…: x is the function's own
        for k, t in enumerate(stmt):
            if t.kind != "name":
                continue
            key = t.text
            if k in targets:
                assigned.add(key)
            elif key not in assigned and key not in warned and _stem(key) not in SYSTEM_NAMES:
                if k > 0 and stmt[k - 1].kind == "kw" and stmt[k - 1].text == "fn":
                    continue
                warned.add(key)
                self.problem(t, f"{t.text} is used before it gets a value (it starts as "
                             f"{'an empty string' if key.endswith('$') else '0'})", "warning",
                             "unassigned")  # fmt: skip

    # packing and numbers
    def text_of(self, toks: list[Tok], numbers: dict[str, int] | None) -> tuple[str, list[int]]:
        """The BASIC text of tokens, with a space only where two words would run together;
        and the column each token starts at."""
        out = ""
        cols: list[int] = []
        prev = ""
        for t in toks:
            if t.kind == "ref":
                s = str(numbers.get(t.label, 0)) if numbers is not None else "9" * REF_WIDTH
            elif t.kind == "name":
                s = self.out.basic_name(t.text)
            else:
                s = t.text
            if t.kind == "raw":
                s = s if not prev or s.startswith(" ") else " " + s.lstrip()
                if t.text.strip() == "":
                    s = ""
            elif (
                prev
                and s
                and (prev[-1].isalnum() or prev[-1] in "$%.")
                and (s[0].isalnum() or s[0] == ".")
            ):
                s = " " + s
            cols.append(len(out) + (1 if s.startswith(" ") else 0))
            out += s
            prev = s or prev
        return out, cols

    def landing(self, label: str) -> bool:
        """A label that starts a new line: the user's own (a place to stop at, shown on hover)
        and the generated ones some jump goes to; unused generated ones cost nothing."""
        return not label.startswith("\0") or label in self.used

    def number(self) -> None:
        # group the items into numbered lines
        groups: list[list[Item]] = []
        size = 0
        for item in self.items:
            text, _ = self.text_of(item.toks, None)
            length = _shown_length(text)
            new = (
                not groups
                or not self.pack
                or any(self.landing(lab) for lab in item.labels)
                or groups[-1][-1].ends_line
                or REF_WIDTH + 1 + size + 1 + length > basic.SCREEN_LINE
            )
            if new:
                groups.append([item])
                size = length
            else:
                groups[-1].append(item)
                size += 1 + length
        # labels at the very end: a line with END to land on
        if any(self.landing(lab) for lab in self.pending_labels):
            groups.append([Item([Tok("kw", "end", 0, 0)], self.items[-1].line if self.items
                                else 0, self.pending_labels)])  # fmt: skip
            self.pending_labels = []
        # drop empty marker items that share a group with others
        numbers: dict[str, int] = {}
        number = self.start
        numbered: list[tuple[int, list[Item]]] = []
        for group in groups:
            real = [it for it in group if it.toks]
            if not real:  # a label on an empty marker: lands on the next line's number
                for it in group:
                    for lab in it.labels:
                        numbers[lab] = number
                continue
            for it in group:
                for lab in it.labels:
                    numbers[lab] = number
            numbered.append((number, real))
            number += self.step
        last = numbered[-1][0] if numbered else self.start
        if last > basic.MAX_LINE_NUMBER:
            self.problems.append(basic.Problem(0, 0, 0, "error",
                                               f"the program needs line numbers up to {last}: "
                                               "over 63999 (a smaller start or step)"))  # fmt: skip
        for lab, n in numbers.items():
            if not lab.startswith("\0"):
                self.out.labels[lab] = n
        lines_text: list[str] = []
        for n, items in numbered:
            text = ""
            parts: list[tuple[int, int, int]] = []
            for it in items:
                body, _ = self.text_of(it.toks, numbers)
                if text:
                    text += ":"
                parts.append((len(str(n)) + 1 + len(text), len(str(n)) + 1 + len(text)
                              + len(body), it.line))  # fmt: skip
                text += body
                self.out.by_source.setdefault(it.line, n)
            self.out.lines.append(GenLine(n, text, parts))
            lines_text.append(f"{n} {text}")
        # source lines of block words (ELSE, END IF, LOOP …) and labels: the next line
        self.out.text = "\n".join(lines_text) + ("\n" if lines_text else "")
        self.map_back()

    def map_back(self) -> None:
        """The numbered listing's own problems (tokenizing, lengths) on the source lines."""
        program = basic.analyse(self.out.text)
        for p in program.problems:
            if p.code in ("target", "same-variable", "keyword-in-name", "capitals"):
                continue  # the compiler's names and labels: cannot happen / told already
            gl = self.out.lines[p.line] if p.line < len(self.out.lines) else None
            if gl is None:
                continue
            src = gl.parts[0][2] if gl.parts else 0
            for a, b, line in gl.parts:
                if a <= p.start < b:
                    src = line
            self.problems.append(basic.Problem(src, 0, 0, p.severity,
                                               f"BASIC line {gl.number}: {p.message}",
                                               p.code))  # fmt: skip


def _shown_length(text: str) -> int:
    """Characters LIST shows (a control code in braces is one)."""
    size = 0
    i = 0
    while i < len(text):
        if text[i] == "{":
            end = text.find("}", i)
            if 0 < end - i <= basic.MAX_BRACE + 1:
                size += 1
                i = end + 1
                continue
        size += 1
        i += 1
    return size


def compile_text(
    text: str, *, start: int = 10, step: int = 10, pack: bool = True, strip_rem: bool = False
) -> Output:
    """Compile structured BASIC into a numbered listing (see the module's notes)."""
    c = _Compiler(text, max(0, start), max(1, step), pack, strip_rem)
    c.compile()
    c.out.problems.sort(key=lambda p: (p.line, p.start))
    return c.out


def pieces(text: str) -> list[tuple[int, int, int, str]]:
    """The colours of a structured file: (line, start, end, kind) with kind keyword,
    variable, number, string, control, comment, data or label."""
    out: list[tuple[int, int, int, str]] = []
    problems: list[basic.Problem] = []
    for parts in _logical_lines(text):
        toks = lex(parts, problems)
        prev = ""
        for k, t in enumerate(toks):
            kind = {"kw": "keyword", "word": "keyword", "name": "variable", "num": "number",
                    "str": "string"}.get(t.kind, "")  # fmt: skip
            if t.kind == "name" and k + 1 < len(toks) and toks[k + 1].kind == "colon" and k == 0:
                kind = "label"
            if t.kind == "raw":
                kind = "comment" if prev == "rem" else "data"
            if kind:
                out.append((t.line, t.col, t.end, kind))
            if t.kind == "str":
                src = next(s for i, s in parts if i == t.line)
                i = t.col
                while True:
                    i = src.find("{", i, t.end)
                    if i < 0:
                        break
                    found = basic.parse_brace(src, i)
                    if isinstance(found, tuple):
                        out.append((t.line, i, found[1], "control"))
                        i = found[1]
                    else:
                        i += 1
            prev = t.text if t.kind == "kw" else ""
        for index, src in parts:
            cut = _comment_at(src)
            if cut is not None:
                out.append((index, cut, len(src), "comment"))
    return out


def _comment_at(src: str) -> int | None:
    """The column of a ``'`` comment (outside strings, not in REM / DATA text)."""
    quote = False
    low = src.lower()
    for i, c in enumerate(src):
        if c == '"':
            quote = not quote
        elif quote:
            continue
        elif c == "'":
            return i
        elif low.startswith(("rem", "data"), i) and (i == 0 or not low[i - 1].isalnum()):
            return None
    return None
