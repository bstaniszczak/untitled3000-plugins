"""The 6502 code cc65 makes of a C file, for the **C64: Show 6502 Code** pane (``cview.py``).

cc65 runs on the buffer's text (unsaved edits too) in a temporary folder, in a worker
thread; a newer compile of the same tab kills it (:class:`Job`), its messages and its
assembly are capped. The assembly (``cc65 -g`` writes ``.dbg line, "file.c", N`` before
the code of each C line) is read into rows that know their C line, each instruction with
its cycles and bytes from the plugin's opcode table (``opcodes.py``, through ``parse.py``),
and sums per C line and per C function.

What the sums are: the cycles of the instructions as written, each counted once — a loop's
lines are not multiplied, a branch counts 2 (not taken) to 4 (taken to another page), an
indexed read one more when it crosses a page. A call into cc65's runtime library (``jsr
pushax``, ``jmp incsp2``) counts as the ``JSR`` / ``JMP`` only: the routine's own cycles
are not added (:data:`RUNTIME` says what the common ones do).

Standard library only; no editor API (the tests run it without the editor).
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import opcodes as op
from . import parse

TIMEOUT = 30.0  # seconds a compile may take
MAX_ASM = 4 * 1024 * 1024  # bytes of the generated assembly read
MAX_MESSAGES = 64 * 1024  # bytes of cc65's messages kept
MAX_ROWS = 20_000  # rows sent to the pane
MAX_SOURCE = 2_000_000  # characters of a buffer compiled (a bigger C file is not shown)
OPT_CHOICES = ("none", "-O", "-Oi", "-Or", "-Os")

_DBG_LINE = re.compile(r'^\s*\.dbg\s+line\s*,\s*"(?P<file>(?:[^"\\]|\\.)*)"\s*,\s*(?P<line>\d+)')
_DBG_END = re.compile(r"^\s*\.dbg\s+line\s*(?:;.*)?$")
_PROC = re.compile(r"^\s*\.proc\s+([A-Za-z_]\w*)")
_ENDPROC = re.compile(r"^\s*\.endproc\b", re.I)
_SEGMENT = re.compile(r'^\s*\.segment\s+"(\w+)"', re.I)
_DATA = re.compile(r"^\s*(?:([A-Za-z_@]\w*):\s*)?(\.(?:byte|word|addr|dword|res|dbyt)\b.*)$", re.I)
_LONG_BRANCH = re.compile(
    r"^\s*(?:([A-Za-z_@]\w*):\s*)?(jeq|jne|jcc|jcs|jmi|jpl|jvc|jvs)\s+(\S+)", re.I
)
_NAME = re.compile(r"[A-Za-z_]\w*")


@dataclass(frozen=True)
class Sum:
    """Cycles and bytes of some instructions: ``low``..``high`` cycles (``high`` with every
    page crossing and taken branch), ``size``..``size_high`` bytes (a long branch macro is
    2 or 5), ``count`` instructions."""

    low: int = 0
    high: int = 0
    size: int = 0
    size_high: int = 0
    count: int = 0

    def __add__(self, other: Sum) -> Sum:
        return Sum(self.low + other.low, self.high + other.high, self.size + other.size,
                   self.size_high + other.size_high, self.count + other.count)  # fmt: skip

    def text(self) -> str:
        """``12 cycles · 9 bytes``, ``12-16 cycles · 9 bytes``, ``… · 9-12 bytes``."""
        cyc = f"{self.low}" if self.low == self.high else f"{self.low}-{self.high}"
        size = f"{self.size}" if self.size == self.size_high else f"{self.size}-{self.size_high}"
        return f"{cyc} cycles · {size} bytes"


@dataclass
class Row:
    """One row of the pane: ``kind`` ``func`` (a C function starts; ``text`` its C name),
    ``src`` (a C line's code follows), ``label``, ``ins`` (an instruction), ``data``
    (``.byte`` …) or ``seg`` (a segment starts); ``line`` the C line (1-based) or None."""

    kind: str
    text: str
    line: int | None = None
    cost: Sum | None = None  # an instruction's cycles and bytes
    note: str = ""  # page crossing / branch / long branch
    runtime: str | None = None  # the cc65 runtime routine a JSR / JMP calls


@dataclass
class Function:
    name: str  # the C name (no leading _)
    row: int  # the index of its ``func`` row
    total: Sum = field(default_factory=Sum)


@dataclass
class Listing:
    rows: list[Row] = field(default_factory=list)
    lines: dict[int, Sum] = field(default_factory=dict)  # C line -> all its instructions
    functions: list[Function] = field(default_factory=list)
    truncated: bool = False  # more than MAX_ROWS rows (or MAX_ASM bytes): the start is shown


def _unescape(name: str) -> str:
    return re.sub(r"\\(.)", r"\1", name)


def dbg_names(name: str) -> list[str]:
    """The file a ``.dbg line`` name may mean: cc65 writes the name it was given between
    quotes, the backslashes of a Windows path as they are (``C:\\Users\\x\\main.c``); an escaped
    form (``C:\\\\Users``) is read too. The raw name first, then the unescaped one."""
    plain = _unescape(name)
    return [name] if plain == name else [name, plain]


def same_file(name: str, main_file: str) -> bool:
    """Whether a ``.dbg line`` file name is the compiled file (see :func:`dbg_names`)."""
    b = os.path.normcase(os.path.normpath(main_file))
    return any(os.path.normcase(os.path.normpath(a)) == b for a in dbg_names(name))


def parse_generated(text: str, main_file: str, *, max_rows: int = MAX_ROWS) -> Listing:
    """cc65's assembly of ``main_file`` as rows (see :class:`Row`). Code of a header (a
    ``.dbg line`` naming another file) and code outside any C line has no line."""
    lines, symbols, defined = parse.parse(text)
    raw = parse.EOL.split(text)  # as parse.parse splits it
    out = Listing()
    rows = out.rows
    line: int | None = None
    shown: int | None = None  # the C line of the last ``src`` row
    func: Function | None = None

    def add(row: Row) -> None:
        if len(rows) >= max_rows:
            out.truncated = True
            return
        rows.append(row)

    def count(row: Row) -> None:
        nonlocal shown
        if row.line is not None and row.line != shown and func is not None:
            add(Row("src", "", row.line))
            shown = row.line
        add(row)
        if row.cost is not None:
            if row.line is not None:
                out.lines[row.line] = out.lines.get(row.line, Sum()) + row.cost
            if func is not None:
                func.total = func.total + row.cost

    for n, ln in enumerate(lines):
        if out.truncated:
            break
        src = raw[n]
        m = _DBG_LINE.match(src)
        if m:
            line = int(m.group("line")) if same_file(m.group("file"), main_file) else None
            continue
        if _DBG_END.match(src):
            line = None
            continue
        m = _PROC.match(src)
        if m:
            name = m.group(1)
            func = Function(name[1:] if name.startswith("_") else name, len(rows))
            out.functions.append(func)
            add(Row("func", func.name))
            line = shown = None
            continue
        if _ENDPROC.match(src):
            func, line, shown = None, None, None
            continue
        m = _SEGMENT.match(src)
        if m:
            if func is None and m.group(1).upper() != "CODE":
                add(Row("seg", m.group(1)))
            continue
        labelled = ln.label is not None and ln.constant is None and ln.directive is None
        if labelled:
            assert ln.label is not None
            count(Row("label", ln.label[2].rstrip(":") + ":", line))
        elif ln.unnamed:
            count(Row("label", ":", line))
        if ln.mnemonic is not None:
            count(_instruction(ln, symbols, defined, line))
            continue
        m = _LONG_BRANCH.match(src)
        if m:
            if m.group(1) and not labelled:  # its label row is there already
                count(Row("label", m.group(1) + ":", line))
            note = (
                "ca65's long branch macro: a branch (2 bytes, 2 / 3 / 4 cycles), or a reversed "
                "branch over a JMP when the target is far (5 bytes, 3 / 4 or 5 cycles)"
            )
            cost = Sum(2, 5, 2, 5, 1)
            count(Row("ins", f"{m.group(2).lower()} {m.group(3)}", line, cost, note))
            continue
        m = _DATA.match(src)
        if m:
            if m.group(1):
                count(Row("label", m.group(1) + ":", line))
            add(Row("data", re.sub(r"\s+", " ", m.group(2).strip()), line if func else None))
    return out


def _instruction(
    ln: parse.Line, symbols: dict[str, int], defined: dict[str, int], line: int | None
) -> Row:
    assert ln.mnemonic is not None
    name = ln.mnemonic[2]
    operand = ln.operand[2] if ln.operand else ""
    text = f"{name.lower()} {re.sub(r'\s+', ' ', operand)}".rstrip()
    c = parse.cycles(ln, symbols)
    cost = Sum(c.low, c.high, c.size, c.size, 1) if c is not None else None
    runtime = None
    if name in ("JSR", "JMP") and is_runtime(operand, defined):
        runtime = operand.strip()
    return Row("ins", text, line, cost, c.note if c is not None else "", runtime)


def is_runtime(operand: str, defined: dict[str, int]) -> bool:
    """Whether a ``JSR`` / ``JMP`` operand is a routine of cc65's runtime library: a plain
    name that is not a C function (``_name``) nor a label of the file (``L0012``)."""
    name = operand.strip()
    return bool(_NAME.fullmatch(name)) and not name.startswith("_") and name not in defined


# -- cc65's runtime library -----------------------------------------------------------------------
# What the routines cc65's code calls most often do (cc65 keeps parameters and locals on its
# own stack, addressed through the zero page pointer ``sp``; ``A`` / ``X`` hold an int, the
# low byte in A). Only routines whose job is certain are described.
RUNTIME: dict[str, str] = {
    "pushax": "pushes the int in A / X onto the C stack (an argument or a local)",
    "pusha": "pushes the byte in A onto the C stack",
    "pusha0": "pushes A as an int (high byte 0) onto the C stack",
    "popax": "pops an int from the C stack into A / X",
    "popa": "pops a byte from the C stack into A",
    "addysp": "drops Y bytes from the C stack",
    "subysp": "reserves Y bytes on the C stack",
    "ldax0sp": "loads the int on top of the C stack into A / X",
    "ldaxysp": "loads the int at offset Y of the C stack into A / X",
    "ldaxi": "loads the int at the address in A / X into A / X",
    "ldaxidx": "loads the int at the address in A / X plus Y into A / X",
    "ldauidx": "loads the unsigned byte at the address in A / X plus Y into A / X",
    "ldaidx": "loads the signed byte at the address in A / X plus Y into A / X",
    "stax0sp": "stores A / X into the int on top of the C stack",
    "staxysp": "stores A / X into the int at offset Y of the C stack",
    "staspidx": "stores A at the address popped from the C stack plus Y",
    "leaaxsp": "loads the address of a C stack slot (sp + A / X) into A / X",
    "tosaddax": "pops an int and adds A / X to it (result in A / X)",
    "tossubax": "pops an int and subtracts A / X from it (result in A / X)",
    "tosmulax": "pops an int and multiplies it by A / X: a software loop, many cycles",
    "tosumulax": "pops an unsigned int and multiplies it by A / X: a software loop",
    "tosdivax": "pops an int and divides it by A / X: a software loop, many cycles",
    "tosudivax": "pops an unsigned int and divides it by A / X: a software loop",
    "tosmodax": "pops an int and gives the remainder of dividing it by A / X",
    "tosumodax": "pops an unsigned int and gives the remainder of dividing it by A / X",
    "tosandax": "pops an int and ANDs it with A / X",
    "tosorax": "pops an int and ORs it with A / X",
    "tosxorax": "pops an int and XORs it with A / X",
    "tosaslax": "pops an int and shifts it left by A bits",
    "tosasrax": "pops a signed int and shifts it right by A bits",
    "tosshlax": "pops an unsigned int and shifts it left by A bits",
    "tosshrax": "pops an unsigned int and shifts it right by A bits",
    "tosicmp": "pops an int and compares it with A / X (sets the flags)",
    "toseqax": "pops an int: A / X = 1 when it equals A / X, else 0",
    "tosneax": "pops an int: A / X = 1 when it differs from A / X, else 0",
    "tosltax": "pops an int: A / X = 1 when it is less than A / X (signed)",
    "tosleax": "pops an int: A / X = 1 when it is less than or equal to A / X (signed)",
    "tosgtax": "pops an int: A / X = 1 when it is greater than A / X (signed)",
    "tosgeax": "pops an int: A / X = 1 when it is greater than or equal to A / X (signed)",
    "tosultax": "pops an int: A / X = 1 when it is less than A / X (unsigned)",
    "tosuleax": "pops an int: A / X = 1 when it is less than or equal to A / X (unsigned)",
    "tosugtax": "pops an int: A / X = 1 when it is greater than A / X (unsigned)",
    "tosugeax": "pops an int: A / X = 1 when it is greater than or equal to A / X (unsigned)",
    "negax": "negates the int in A / X",
    "complax": "inverts every bit of the int in A / X (~)",
    "bnegax": "logical not of A / X (!): 1 when it was 0, else 0",
    "bnega": "logical not of A (!): 1 when it was 0, else 0",
    "axlong": "widens the signed int in A / X to a long (high word in sreg)",
    "axulong": "widens the unsigned int in A / X to a long (high word 0 in sreg)",
    "callax": "calls the function whose address is in A / X (a function pointer)",
}
_FAMILIES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"incsp([1-8])"), "drops {0} byte(s) from the C stack (arguments, locals)"),
    (re.compile(r"decsp([1-8])"), "reserves {0} byte(s) on the C stack (locals)"),
    (re.compile(r"push([0-7])"), "pushes the int {0} onto the C stack"),
    (re.compile(r"incax([1-8])"), "adds {0} to the int in A / X"),
    (re.compile(r"decax([1-8])"), "subtracts {0} from the int in A / X"),
    (re.compile(r"aslax([1-4])"), "shifts the int in A / X left by {0} bit(s)"),
    (re.compile(r"asrax([1-4])"), "shifts the signed int in A / X right by {0} bit(s)"),
    (re.compile(r"shlax([1-4])"), "shifts the unsigned int in A / X left by {0} bit(s)"),
    (re.compile(r"shrax([1-4])"), "shifts the unsigned int in A / X right by {0} bit(s)"),
    (re.compile(r"mulax(3|5|6|7|9|10)"), "multiplies the int in A / X by {0}"),
    (re.compile(r"bool(eq|ne|lt|le|gt|ge|ult|ule|ugt|uge)"),
     "turns the flags of the compare before into 0 or 1 in A / X ({0})"),
]  # fmt: skip


def runtime_help(name: str) -> str | None:
    """What the cc65 runtime routine ``name`` does, or None when it is not a common one."""
    if name in RUNTIME:
        return RUNTIME[name]
    for pattern, text in _FAMILIES:
        m = pattern.fullmatch(name)
        if m:
            return text.format(m.group(1))
    return None


def cycles_text(cost: Sum) -> str:
    """An instruction's cycles as the gutter shows them: ``4``, ``5+`` (one more on a page
    crossing), ``2+`` (a branch: more when taken)."""
    return str(cost.low) + ("+" if cost.high > cost.low else "")


def tooltip(row: Row) -> str:
    """An instruction row's tooltip: its cycles and bytes spelled out, and the runtime
    routine it calls."""
    if row.cost is None:
        return row.text
    c = row.cost
    span = f"{c.low}-{c.high}" if c.high > c.low else f"{c.low}"
    size = f"{c.size}-{c.size_high}" if c.size_high > c.size else f"{c.size}"
    tip = f"{row.text}: {span} cycles, {size} bytes"
    if row.note:
        tip += f" ({row.note})"
    if row.runtime:
        what = runtime_help(row.runtime)
        call = "calls" if row.text.startswith("jsr") else "jumps to"
        tip += f"\n{call} cc65's runtime routine {row.runtime}"
        tip += f": {what}" if what else ""
        tip += " — its own cycles are not counted"
    return tip


def mode_syntax(row: Row) -> str:
    """The addressing mode of an instruction row in the opcode table's notation."""
    name, _, operand = row.text.partition(" ")
    mode = parse.addressing_mode(name, operand, {})
    return op.MODE_SYNTAX.get(mode or "", "")


# -- running cc65 ---------------------------------------------------------------------------------
def optimize_args(opt: str) -> list[str] | None:
    """cc65's arguments for an optimisation choice (``none``, ``-O``, ``-Oi`` …, combined
    like ``-Oirs``); None for anything else."""
    opt = opt.strip()
    if opt.lower() == "none" or not opt:
        return []
    if re.fullmatch(r"-O[irs]*", opt):
        return [opt]
    return None


def compile_argv(
    cc65: str, opt: str, include_dirs: list[Path], extra: list[str], out: Path, source: Path
) -> list[str] | str:
    """cc65 compiling ``source`` into ``out`` for the C64 with ``.dbg`` line information,
    or why not."""
    opt_args = optimize_args(opt)
    if opt_args is None:
        return f"not an optimisation cc65 knows: {opt} (none, -O, -Oi, -Or, -Os)"
    inc: list[str] = []
    for folder in include_dirs:
        inc += ["--include-dir", str(folder)]
    return [cc65, "-t", "c64", *opt_args, "-g", *inc, *extra, "-o", str(out), str(source)]


class Job:
    """One compile, which the GUI thread can stop with :meth:`cancel` (when a newer compile
    of the same tab starts or the pane closes): its process is killed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self.cancelled = False

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()

    def start(
        self, argv: list[str], cwd: str, out: int, err: int
    ) -> subprocess.Popen[bytes] | None:
        with self._lock:  # a cancel comes first (nothing starts) or sees the process
            if self.cancelled:
                return None
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            self._proc = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, cwd=cwd,
                creationflags=flags,
            )  # fmt: skip
            return self._proc


@dataclass
class Result:
    listing: Listing | None = None
    error: str | None = None  # cc65 failed (its messages) or could not run
    messages: str = ""  # cc65's warnings of a good compile
    seconds: float = 0.0
    cancelled: bool = False


def _read(path: Path, limit: int) -> tuple[str, bool]:
    try:
        with path.open("rb") as f:
            data = f.read(limit + 1)
    except OSError:
        return "", False
    return data[:limit].decode("utf-8", errors="replace"), len(data) > limit


def compile_text(
    cc65: str,
    text: str,
    name: str,
    *,
    opt: str,
    include_dirs: list[Path],
    extra: list[str],
    cwd: Path | None,
    job: Job,
    timeout: float = TIMEOUT,
) -> Result:
    """Compile ``text`` (a C file called ``name``) with cc65 in a temporary folder and read
    its assembly (worker thread). Messages name the file by ``name``, not the folder."""
    started = time.monotonic()
    if len(text) > MAX_SOURCE:
        return Result(error=f"the file is over {MAX_SOURCE // 1_000_000} M characters")
    safe = re.sub(r"[^\w.-]", "_", name) or "source.c"
    with tempfile.TemporaryDirectory(prefix="c64-cview-", ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        source, out = folder / safe, folder / "out.s"
        # the buffer's own line breaks (no "\r\r\n" from Windows' text mode on a CRLF tab)
        source.write_text(text, encoding="utf-8", newline="")
        argv = compile_argv(cc65, opt, include_dirs, extra, out, source)
        if isinstance(argv, str):
            return Result(error=argv)
        run_in = str(cwd) if cwd is not None and cwd.is_dir() else tmp
        out_log, err_log = folder / "stdout.txt", folder / "stderr.txt"
        try:
            with out_log.open("wb") as fo, err_log.open("wb") as fe:
                proc = job.start(argv, run_in, fo.fileno(), fe.fileno())
                if proc is None:
                    return Result(cancelled=True)
                try:
                    code = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    return Result(error=f"cc65 ran longer than {timeout:.0f} s")
        except OSError as e:
            return Result(error=f"{argv[0]}: {e.strerror or e}")
        if job.cancelled:
            return Result(cancelled=True)
        messages = (_read(out_log, MAX_MESSAGES)[0] + _read(err_log, MAX_MESSAGES)[0]).strip()
        for prefix in {tmp, os.path.realpath(tmp)}:
            messages = messages.replace(prefix + os.sep, "")
        if safe != name:
            messages = messages.replace(safe, name)
        if code != 0:
            return Result(error=messages or f"cc65 failed (exit code {code})",
                          seconds=time.monotonic() - started)  # fmt: skip
        asm, over = _read(out, MAX_ASM)
        listing = parse_generated(asm, str(source))
        listing.truncated = listing.truncated or over
        return Result(listing, None, messages, time.monotonic() - started)
