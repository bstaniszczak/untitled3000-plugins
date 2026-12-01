"""Turning a source file into assembly with line numbers, for C, C++, Rust and Go.

Pure functions: :func:`plan` builds the command (and how the source reaches it), the
parsers turn the compiler's output into :class:`Row` s that know their source line, and
:func:`parse_errors` reads the compiler's messages about the file.

* C / C++: ``clang`` / ``gcc`` (or the compiler of the file's ``compile_commands.json``
  entry, e.g. ``xtensa-esp32-elf-gcc``) with ``-S -g -o -``, the source on stdin. Lines come
  from the ``.loc`` directives; only text sections are kept, without the directives and
  the assembler's own labels.
* Rust: ``rustc --crate-type lib --emit asm`` on a copy of the file (``pub`` / used items
  are kept; a single file, no Cargo dependencies). Lines from ``.loc`` as for C.
* Go: ``go build -gcflags=-S`` on a copy of the file in a temporary folder (the standard
  library only); Go's own listing carries ``(file:line)`` per instruction.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

type Lang = Literal["c", "cpp", "rust", "go"]
LANG_OF = {
    ".c": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".c++": "cpp", ".rs": "rust",
    ".go": "go",
}  # fmt: skip
OPT_LEVELS = ("-O0", "-O1", "-O2", "-O3", "-Os")
MAX_ROWS = 20_000
STDIN_NAMES = {"<stdin>", "-", ""}


@dataclass(frozen=True)
class Row:
    text: str
    line: int | None = None  # 1-based source line of the file shown, None: none / another file
    kind: Literal["label", "instr"] = "instr"


@dataclass(frozen=True)
class Plan:
    """How to compile: ``argv`` run in ``cwd``; the source goes to stdin (``stdin``) or is
    written to ``copy_as`` inside a temporary folder that ``{tmp}`` in ``argv`` names."""

    lang: Lang
    argv: list[str]
    stdin: bool = True
    copy_as: str | None = None
    asm_file: str | None = None  # the assembly is written here (relative to {tmp})
    cwd: str | None = None
    label: str = ""  # shown in the pane: "clang -O2", "rustc opt-level=2" …
    intel: bool = False  # the Intel / AT&T choice applies (an x86 target)
    output_on_stderr: bool = False  # Go prints the listing on stderr


@dataclass
class Options:
    opt: str = "-O2"
    intel: bool = True  # x86 Intel syntax (C / C++ / Rust)
    cc: str = ""  # "": the compile_commands.json entry's, else clang, gcc, cc
    cxx: str = ""
    rustc: str = "rustc"
    go: str = "go"
    extra: list[str] = field(default_factory=list)  # more flags for C / C++
    edition: str = "2021"


def lang_of(path: Path | None, syntax: str) -> Lang | None:
    if path is not None and path.suffix.lower() in LANG_OF:
        return LANG_OF[path.suffix.lower()]  # type: ignore[return-value]
    return "cpp" if syntax == "cpp" and path is None else None


def find_compile_commands(source: Path, root: Path | None) -> Path | None:
    """The nearest ``compile_commands.json``: in the file's folder and above it (up to the
    project folder), each also in a ``build/`` subfolder."""
    stop = root.resolve() if root is not None else None
    d = source.resolve().parent
    while True:
        for cand in (d / "compile_commands.json", d / "build" / "compile_commands.json"):
            if cand.is_file():
                return cand
        if d == stop or d.parent == d:
            return None
        d = d.parent


DROP_WITH_ARG = {"-o", "-MF", "-MT", "-MQ", "-Xclang"}
DROP = re.compile(r"^(-c|-S|-E|-M[DMG]?|-MMD|-MP|-g.*|-O.*|-W[a-z]*,.*|-fdiagnostics-color.*)$")


def entry_for(db: Path, source: Path) -> tuple[str, list[str]] | None:
    """The compiler and the flags (include paths, defines, standard, target …) the
    compilation database gives ``source``; None when it has no entry for it."""
    try:
        entries = json.loads(db.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    want = os.path.normcase(str(source.resolve()))
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        directory = Path(str(e.get("directory", ".")))
        f = Path(str(e.get("file", "")))
        f = f if f.is_absolute() else directory / f
        if os.path.normcase(str(f.resolve())) != want:
            continue
        args = e.get("arguments")
        if not isinstance(args, list):
            try:
                args = shlex.split(str(e.get("command", "")), posix=os.name != "nt")
            except ValueError:
                return None
        if not args:
            return None
        flags: list[str] = []
        it = iter(args[1:])
        for a in it:
            if a in DROP_WITH_ARG:
                next(it, None)
                continue
            if DROP.match(a) or os.path.normcase(a) in (want, os.path.normcase(str(e.get("file")))):
                continue
            if a.startswith(("-I", "-isystem", "-iquote")) and len(a) > 2 and a[2:3] != "s":
                p = Path(a[2:])
                if not p.is_absolute():
                    a = "-I" + str(directory / p)
            flags.append(a)
        return str(args[0]), flags
    return None


def plan(
    lang: Lang,
    source: Path | None,
    opts: Options,
    *,
    which: Mapping[str, str | None],
    db_entry: tuple[str, list[str]] | None = None,
) -> Plan | str:
    """The command for ``lang``, or a message when no compiler is found. ``which`` maps
    program names to their full path (``shutil.which`` results) for the auto choices."""
    opt = opts.opt if opts.opt in OPT_LEVELS else "-O2"
    folder = str(source.parent) if source is not None else None
    if lang in ("c", "cpp"):
        names = (
            (opts.cc, "clang", "gcc", "cc") if lang == "c" else (opts.cxx, "clang++", "g++", "c++")
        )
        compiler = db_entry[0] if db_entry and not names[0] else None
        flags = list(db_entry[1]) if db_entry else []
        if compiler is None:
            compiler = next((which.get(n) for n in names if n and which.get(n)), None)
        if compiler is None:
            what, key = ("C", "cc") if lang == "c" else ("C++", "cxx")
            return f"no {what} compiler found (setting asm_view.{key})"
        argv = [compiler, "-x", "c" if lang == "c" else "c++", *flags, *opts.extra]
        if folder:
            argv += ["-I", folder]
        x86 = _x86(compiler, flags)
        argv += [opt, "-g", "-S", "-o", "-", "-fno-asynchronous-unwind-tables"]
        if opts.intel and x86:
            argv.append("-masm=intel")
        argv.append("-")
        name = Path(compiler).name
        return Plan(
            lang,
            argv,
            cwd=folder,
            label=f"{name} {opt}" + (" · Intel" if opts.intel and x86 else ""),
            intel=x86,
        )
    if lang == "rust":
        rustc = which.get(opts.rustc) or (opts.rustc if os.path.isabs(opts.rustc) else None)
        if rustc is None:
            return "rustc not found (setting asm_view.rustc)"
        level = {"-O0": "0", "-O1": "1", "-O2": "2", "-O3": "3", "-Os": "s"}[opt]
        argv = [rustc, "--crate-type", "lib", "--edition", opts.edition, "-C", f"opt-level={level}",
                "-C", "debuginfo=1", "--emit", "asm={tmp}/out.s", "{tmp}/src.rs"]  # fmt: skip
        x86 = _host_x86()
        if opts.intel and x86:
            argv[1:1] = ["-C", "llvm-args=-x86-asm-syntax=intel"]
        return Plan(lang, argv, stdin=False, copy_as="src.rs", asm_file="out.s", cwd="{tmp}",
                    label=f"rustc opt-level={level}", intel=x86)  # fmt: skip
    go = which.get(opts.go) or (opts.go if os.path.isabs(opts.go) else None)
    if go is None:
        return "go not found (setting asm_view.go)"
    gcflags = "-S -N -l" if opt == "-O0" else "-S"
    argv = [go, "build", f"-gcflags={gcflags}", "-o", "{tmp}/out.bin", "{tmp}/main.go"]
    return Plan("go", argv, stdin=False, copy_as="main.go", cwd="{tmp}", output_on_stderr=True,
                label="go build" + (" -N -l" if opt == "-O0" else ""))  # fmt: skip


def _x86(compiler: str, flags: list[str]) -> bool:
    name = Path(compiler).name.lower()
    target = " ".join(flags).lower()
    if any(t in name or t in target for t in ("xtensa", "riscv", "arm", "aarch64", "avr", "esp")):
        return False
    return _host_x86()


def _host_x86() -> bool:
    import platform

    return platform.machine().lower() in ("x86_64", "amd64", "i386", "i686")


# -- GNU / LLVM assembly ----------------------------------------------------------------------
_FILE = re.compile(r'^\s*\.file\s+(\d+)\s+"([^"]*)"(?:\s+"([^"]*)")?')
_LOC = re.compile(r"^\s*\.loc\s+(\d+)\s+(\d+)")
# CodeView (clang for the MSVC target, the default on Windows): .cv_file N "path" …,
# .cv_loc FUNC FILE LINE COL
_CV_FILE = re.compile(r'^\s*\.cv_file\s+(\d+)\s+"([^"]*)"')
_CV_LOC = re.compile(r"^\s*\.cv_loc\s+\d+\s+(\d+)\s+(\d+)")
_SECTION = re.compile(r"^\s*(?:\.section\s+(\S+)|\.(text|data|bss|rodata)\b)")
_LABEL = re.compile(r"^(\S.*?):\s*(?:(?:#|;|//|@)\s.*)?$")  # demangled names have :: ( ) ,
# the assembler's own labels: clang's Ltmp / Lfunc_* / Lloh …, gcc's .LFB / .LFE / .LVL /
# .LBB2 / .LBE2 (lexical blocks); clang's basic blocks (.LBB0_2) and gcc's .L3 stay
DROP_LABELS = re.compile(
    r"^\.?L(tmp|func_begin|func_end|cfi|debug|info|section|line|names|addr|str|abbrev|cu|set"
    r"|loh|FB\d|FE\d|VL|LVL|text|BE\d|BB\d+$|LST|ASF)"
)
COMMENT = re.compile(r"\s+(#|;|//|@)\s.*$")


def _text_section(name: str) -> bool:
    """``.text``, ``.text.hot``, Mach-O ``__TEXT,__text,regular,…``."""
    parts = name.strip('"').lower().split(",")
    return parts[0].startswith(".text") or parts[0] == "text" or parts[1:2] == ["__text"]


def _is_main(name: str, main: set[str]) -> bool:
    """A file name of the shown file: ``<stdin>`` / ``-`` / the copy's name, also as the last
    part of a path with ``/`` or ``\\`` (``C:\\work\\<stdin>``)."""
    return name in main or re.split(r"[\\/]+", name)[-1] in main


def parse_gas(asm: str, main: set[str]) -> list[Row]:
    """Rows of GNU / LLVM assembly: instructions and the labels of functions and blocks in
    text sections, each instruction with the source line of the last ``.loc`` of a file
    named in ``main`` (``<stdin>`` or the copy's name)."""
    files: dict[str, bool] = {}
    line: int | None = None
    in_text = True
    rows: list[Row] = []
    for raw in asm.splitlines():
        m = _FILE.match(raw)
        if m:
            name = m.group(3) if m.group(3) is not None else m.group(2)
            files[m.group(1)] = _is_main(name, main)
            continue
        m = _CV_FILE.match(raw)
        if m:
            files["cv" + m.group(1)] = _is_main(m.group(2), main)
            continue
        m = _CV_LOC.match(raw)
        if m:
            n = int(m.group(2))
            line = n if n > 0 and files.get("cv" + m.group(1), False) else None
            continue
        m = _LOC.match(raw)
        if m:
            n = int(m.group(2))
            line = n if n > 0 and files.get(m.group(1), False) else None
            continue
        m = _SECTION.match(raw)
        if m:
            in_text = _text_section(m.group(1) or m.group(2))
            continue
        if not in_text:
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", ";", "//", "@")):
            continue
        m = _LABEL.match(raw)
        if m and not raw[0].isspace():
            if not DROP_LABELS.match(m.group(1)):
                rows.append(Row(m.group(1) + ":", None, "label"))
            continue
        if stripped.startswith("."):
            continue  # a directive
        rows.append(Row(COMMENT.sub("", stripped.replace("\t", " ")), line))
        if len(rows) >= MAX_ROWS:
            break
    return rows


# -- Go's listing ----------------------------------------------------------------------------
_GO_FUNC = re.compile(r"^(\S+) STEXT\b")
_GO_SYM = re.compile(r"^\S+ S[A-Z]+\b")
_GO_INSTR = re.compile(r"^\t0x[0-9a-f]+ \d+ \(([^)]*):(\d+)\)\t(.*)$")


def parse_go(listing: str, main_file: str) -> list[Row]:
    rows: list[Row] = []
    in_func = False
    for raw in listing.splitlines():
        m = _GO_FUNC.match(raw)
        if m:
            in_func = True
            rows.append(Row(m.group(1) + ":", None, "label"))
            continue
        if _GO_SYM.match(raw):
            in_func = False
            continue
        if not in_func:
            continue
        m = _GO_INSTR.match(raw)
        if m is None:
            continue
        same = os.path.basename(m.group(1)) == main_file
        text = re.sub(r"\s+", " ", m.group(3)).strip()
        if text.startswith(("PCDATA", "FUNCDATA")):
            continue
        rows.append(Row(text, int(m.group(2)) if same else None))
        if len(rows) >= MAX_ROWS:
            break
    return rows


# -- the compiler's messages about the file ---------------------------------------------------
@dataclass(frozen=True)
class Message:
    line: int  # 1-based
    col: int
    severity: Literal["error", "warning"]
    text: str


_GCC_MSG = re.compile(
    r"^(?P<file>.*?):(?P<line>\d+):(?P<col>\d+): (?P<sev>fatal error|error|warning): (?P<text>.*)$"
)
_RUST_HEAD = re.compile(r"^(?P<sev>error|warning)(?:\[\w+\])?: (?P<text>.*)$")
_RUST_AT = re.compile(r"^\s*--> (?P<file>.*?):(?P<line>\d+):(?P<col>\d+)$")
_GO_MSG = re.compile(r"^(?P<file>[^\s:][^:]*\.go):(?P<line>\d+):(?P<col>\d+): (?P<text>.*)$")


def parse_errors(lang: Lang, output: str, main: set[str]) -> list[Message]:
    out: list[Message] = []
    lines = output.splitlines()
    for i, raw in enumerate(lines):
        if lang in ("c", "cpp"):
            m = _GCC_MSG.match(raw)
            if m and (m.group("file") in main or os.path.basename(m.group("file")) in main):
                sev = "warning" if m.group("sev") == "warning" else "error"
                out.append(Message(int(m.group("line")), int(m.group("col")), sev, m.group("text")))
        elif lang == "rust":
            m = _RUST_HEAD.match(raw)
            if m and i + 1 < len(lines):
                at = _RUST_AT.match(lines[i + 1])
                if at and os.path.basename(at.group("file")) in main:
                    out.append(Message(int(at.group("line")), int(at.group("col")),
                                       m.group("sev"), m.group("text")))  # type: ignore[arg-type]  # fmt: skip
        else:
            m = _GO_MSG.match(raw)
            if m and os.path.basename(m.group("file")) in main:
                out.append(
                    Message(int(m.group("line")), int(m.group("col")), "error", m.group("text"))
                )
    return out[:200]
