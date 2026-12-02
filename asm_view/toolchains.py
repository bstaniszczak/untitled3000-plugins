"""Turning a source file into assembly with line numbers, for C, C++, Rust and Go.

Pure functions: :func:`plan` builds the command (and how the source reaches it), the
parsers turn the compiler's output into :class:`Row` s that know their source line, and
:func:`parse_errors` reads the compiler's messages about the file.

* C / C++: the compiler of the user's settings, else the compiler of the file's
  ``compile_commands.json`` entry when it is a known compiler found on PATH (e.g.
  ``xtensa-esp32-elf-gcc``), else ``clang`` / ``gcc``; with ``-S -g -o -``, the source on
  stdin, and only an allow-list of the entry's flags. Lines come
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
    hint: str = ""  # added to a failed compile's message


@dataclass
class Options:
    opt: str = "-O2"
    intel: bool = True  # x86 Intel syntax (C / C++ / Rust)
    cc: str = ""  # "": the compile_commands.json entry's when trusted, else clang, gcc, cc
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
    """The nearest ``compile_commands.json``: in the file's folder and above it up to the
    project folder, each also in a ``build/`` subfolder. Without a project folder (or for a
    file outside it) only the file's own folder is searched — never up to the drive root."""
    d = source.resolve().parent
    stop = d
    if root is not None:
        top = root.resolve()
        if d == top or top in d.parents:
            stop = top
    while True:
        for cand in (d / "compile_commands.json", d / "build" / "compile_commands.json"):
            if cand.is_file():
                return cand
        if d == stop or d.parent == d:
            return None
        d = d.parent


# -- compile_commands.json -------------------------------------------------------------------
# The database belongs to the project folder, which may come from anywhere (a cloned repo), and
# the pane compiles as soon as a file is shown. So its compiler (``arguments[0]``) is run only
# when it is a known compiler that PATH resolves to the very same file (:func:`trusted_compiler`),
# and only an allow-list of its flags is kept: include paths, defines, the standard, the target
# and the flags that change code generation — nothing that loads code (``-fplugin=``, ``-Xclang
# -load``, ``-B``, ``-specs=``, ``-wrapper``, ``@file``) or writes files (``-save-temps``,
# ``-fdump-*``, ``-o``, ``-MF``).
KNOWN_COMPILER = re.compile(
    r"^(?:[a-z0-9_.]+(?:-[a-z0-9_.]+)*-)?"  # a target prefix: arm-none-eabi-, xtensa-esp32-elf-
    r"(?:gcc|g\+\+|cc|c\+\+|clang|clang\+\+)"
    r"(?:-\d+(?:\.\d+)*)?$",  # a version: gcc-13, clang++-17
    re.IGNORECASE,
)
_PATH_FLAGS = ("-I", "-isystem", "-iquote", "-idirafter", "-isysroot")  # with a folder
_VALUE_FLAGS = ("-D", "-U", "-target")  # with a value (joined, -D/-U, or the next argument)
_SAFE_EXACT = {"-ansi", "-nostdinc", "-nostdinc++", "-nostdlibinc", "-pthread"}
_SAFE_PREFIX = ("-std=", "--target=", "--std=")
_F_NAMES = {
    "exceptions", "cxx-exceptions", "rtti", "pic", "PIC", "pie", "PIE", "common", "short-enums",
    "short-wchar", "signed-char", "unsigned-char", "strict-aliasing", "function-sections",
    "data-sections", "builtin", "freestanding", "hosted", "omit-frame-pointer",
    "threadsafe-statics", "wrapv", "trapv", "delete-null-pointer-checks", "fast-math",
    "math-errno", "finite-math-only", "signed-zeros", "trapping-math", "strict-overflow",
    "strict-volatile-bitfields", "jump-tables", "plt", "ms-extensions",
    "asynchronous-unwind-tables", "unwind-tables", "inline", "inline-functions",
    "inline-small-functions", "shrink-wrap",
    "semantic-interposition", "permissive", "char8_t", "coroutines", "concepts", "stack-protector",
    "stack-protector-strong", "stack-protector-all", "zero-initialized-in-bss", "tree-vectorize",
    "vectorize", "slp-vectorize", "unroll-loops", "merge-constants", "sized-deallocation",
    "aligned-new", "gnu89-inline", "gnu-keywords", "operator-names", "visibility-inlines-hidden",
    "use-cxa-atexit", "elide-constructors", "lax-vector-conversions", "single-precision-constant",
    "short-double", "pack-struct", "dollars-in-identifiers", "access-control",
}  # fmt: skip
_F_VALUES = {
    "visibility", "cf-protection", "pack-struct", "align-functions", "align-loops",
    "align-jumps", "align-labels",
    "fp-contract", "max-type-align", "wchar-type", "abi-version", "sanitize", "no-sanitize",
    "trivial-auto-var-init", "zero-call-used-regs", "stack-protector-guard",
}  # fmt: skip
_F_FLAG = re.compile(r"^-f(?:no-)?(?P<name>[A-Za-z0-9_+-]+?)(?:=(?P<value>.*))?$")
# -m…: a fixed list of target / ISA flags (x86, ARM / AArch64, RISC-V, Xtensa as ESP-IDF uses
# them). Not -mllvm (options for LLVM, some write files) nor -masm= (the pane's choice).
_M_EXACT = {"-m16", "-m32", "-m64", "-mx32"}  # no -mno- form
# on / off: -m<name> and -mno-<name>
_M_BOOL = {
    # x86
    "mmx", "3dnow", "3dnowa", "sse", "sse2", "sse3", "ssse3", "sse4", "sse4a", "sse4.1",
    "sse4.2", "avx", "avx2", "avxvnni", "avxifma", "avxvnniint8", "avxvnniint16",
    "avxneconvert", "fma", "fma4", "f16c", "bmi", "bmi2", "popcnt", "lzcnt", "tbm", "abm", "aes",
    "vaes", "pclmul", "vpclmulqdq", "gfni", "sha", "sha512", "sm3", "sm4", "movbe", "rdrnd",
    "rdseed", "adx", "xsave", "xsaveopt", "xsavec", "xsaves", "fxsr", "cx16", "sahf", "crc32",
    "prfchw", "prefetchwt1", "clflushopt", "clwb", "rtm", "hle", "red-zone", "vzeroupper",
    "stackrealign", "80387", "fp-ret-in-387", "ieee-fp", "align-double", "omit-leaf-frame-pointer",
    "sse2avx", "general-regs-only", "retpoline", "speculative-load-hardening",
    # ARM / AArch64
    "thumb", "arm", "thumb-interwork", "unaligned-access", "strict-align", "little-endian",
    "big-endian", "long-calls", "apcs-frame", "word-relocations", "pure-code",
    "slow-flash-data", "cmse", "hard-float", "soft-float", "fix-cortex-a53-835769",
    "fix-cortex-a53-843419", "outline-atomics", "neon", "fp16",
    # RISC-V
    "relax", "save-restore", "div", "fdiv", "riscv-attribute", "plt", "explicit-relocs",
    "shorten-memrefs", "fence-tso",
    # Xtensa (ESP-IDF)
    "longcalls", "text-section-literals", "auto-litpools", "serialize-volatile",
    "target-align", "const16", "force-no-pic", "fix-esp32-psram-cache-issue",
}  # fmt: skip
# families of x86 feature names: -mavx512f, -mavx512vl …, -mamx-tile …
_M_BOOL_FAMILY = re.compile(r"^(?:avx512[a-z0-9]*|avx10\.[0-9a-z.-]+|amx-[a-z0-9-]+)$")
# -m<name>=<value>
_M_VALUES = {
    "arch", "cpu", "tune", "abi", "fpu", "float-abi", "cmodel", "fpmath", "tls-dialect",
    "prefer-vector-width", "branch-protection", "sve-vector-bits", "tp", "small-data-limit",
    "indirect-branch", "function-return", "harden-sls", "stack-protector-guard",
    "stack-protector-guard-reg", "stack-protector-guard-offset", "fix-esp32-psram-cache-strategy",
    "isa-spec", "align-data", "stringop-strategy", "fp16-format",
}  # fmt: skip
_M_VALUE = re.compile(r"^[A-Za-z0-9_.+,-]+$")
# flags that pass their next argument to another program or stage (dropped with it)
_SKIP_NEXT = {
    "-mllvm", "-Xclang", "-Xpreprocessor", "-Xassembler", "-Xlinker", "-Xanalyzer",
    "-Xopenmp-target", "-Xcuda-ptxas", "-Xcuda-fatbinary", "-Xarch_device", "-Xarch_host",
}  # fmt: skip


def safe_m_flag(a: str) -> bool:
    """``a`` is one of the known target flags: ``-m32``, ``-msse4.2`` / ``-mno-sse4.2``,
    ``-mavx512f``, ``-mlongcalls``, ``-march=…`` / ``-mcpu=…`` / ``-mfloat-abi=…`` …
    ``-mno-`` only negates a name of the list."""
    if a in _M_EXACT:
        return True
    if not a.startswith("-m"):
        return False
    name, eq, value = a[2:].partition("=")
    if eq:
        return name in _M_VALUES and bool(_M_VALUE.match(value))
    if name.startswith("no-"):
        name = name[3:]
    return name in _M_BOOL or bool(_M_BOOL_FAMILY.match(name))


@dataclass(frozen=True)
class DbEntry:
    """A ``compile_commands.json`` entry: the compiler it names (never run as such, see
    :func:`trusted_compiler`), its folder, and the flags kept by the allow-list."""

    compiler: str
    directory: Path
    flags: list[str]


def safe_flags(args: list[str], directory: Path) -> list[str]:
    """The flags of ``args`` (without the compiler) that are known to be safe: include
    paths (relative ones made absolute against ``directory``), defines, the standard, the
    target, a list of ``-m…`` (:func:`safe_m_flag`) and a set of ``-f…`` that change code
    generation. Everything else — ``-o`` / ``-c`` / ``-S``, the source file, warnings,
    response files, plugins, ``-mllvm`` / ``-Xclang`` … with their argument — is dropped."""
    out: list[str] = []
    directory = Path(os.path.abspath(directory))  # "." must not leave a relative "@x"
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if not a.startswith("-"):
            continue  # the source file, an object file, @response-file …
        if a in _SKIP_NEXT:
            i += 1  # its argument goes with it
            continue
        path_flag = next((f for f in _PATH_FLAGS if a.startswith(f)), None)
        if path_flag is not None:
            value = a[len(path_flag) :]
            if not value:
                if i >= len(args):
                    break
                value = args[i]
                i += 1
            if not value or value.startswith(("-", "@")):
                continue
            p = Path(value)
            full = str(p if p.is_absolute() else directory / p)
            if full.startswith("@"):
                continue
            out += [path_flag + full] if path_flag == "-I" else [path_flag, full]
            continue
        if a.startswith("--sysroot"):
            value = a[len("--sysroot=") :] if a.startswith("--sysroot=") else ""
            if a == "--sysroot":
                if i >= len(args):
                    break
                value = args[i]
                i += 1
            if value and not value.startswith("@"):
                p = Path(value)
                out.append("--sysroot=" + str(p if p.is_absolute() else directory / p))
            continue
        value_flag = next(
            (f for f in _VALUE_FLAGS if a == f or (f != "-target" and a.startswith(f))), None
        )
        if value_flag is not None:
            value = a[len(value_flag) :] if a != value_flag else ""
            if a == value_flag:
                if i >= len(args):
                    break
                value = args[i]
                i += 1
            if value.startswith(("@", "-")) or not value:
                continue  # an "@file" would be a response file; "-x" is another flag
            out.append("--target=" + value if value_flag == "-target" else value_flag + value)
            continue
        if a in _SAFE_EXACT or a.startswith(_SAFE_PREFIX):
            out.append(a)
            continue
        if safe_m_flag(a):
            out.append(a)
            continue
        m = _F_FLAG.match(a)
        if m is not None:
            name, val = m.group("name"), m.group("value")
            if val is None:  # -fno-builtin-memcpy too
                ok = name in _F_NAMES or name.startswith("builtin-")
            else:
                ok = name in _F_VALUES
            if ok:
                out.append(a)
    return out


MAX_DB = 16 * 1024 * 1024  # bytes: a larger compile_commands.json is not read
_db_cache: tuple[tuple[str, int, int], object] | None = None  # the last database read


def _load_db(db: Path) -> object:
    """``db`` parsed, None when unreadable or over :data:`MAX_DB`; the last one is kept
    while its size and time stay the same (a compile runs after each pause in typing)."""
    global _db_cache
    try:
        st = db.stat()
    except OSError:
        return None
    key = (str(db), st.st_mtime_ns, st.st_size)
    cached = _db_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    if st.st_size > MAX_DB:
        return None
    try:
        entries = json.loads(db.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return None
    _db_cache = (key, entries)  # one assignment: worker threads of other tabs may read it
    return entries


def entry_for(db: Path, source: Path) -> DbEntry | None:
    """The compiler, folder and safe flags (:func:`safe_flags`) the compilation database
    gives ``source``; None when it has no entry for it."""
    entries = _load_db(db)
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
        args = [str(a) for a in args]
        return DbEntry(args[0], directory, safe_flags(args[1:], directory))
    return None


def compiler_name(program: str) -> str:
    """The base name of ``program`` without a Windows ``.exe`` (either slash)."""
    base = re.split(r"[\\/]", program)[-1]
    return base[:-4] if base.lower().endswith(".exe") else base


WINDOWS_EXTS = (".exe", ".com")  # not .bat / .cmd: cmd.exe would read the arguments


def find_program(name: str, *, path: str | None = None, windows: bool | None = None) -> str | None:
    """``name`` as an absolute path to an executable, or None.

    A name with a folder must be absolute: a relative one would depend on the editor's
    current folder. A bare name is looked up in the absolute folders of PATH only — never
    in the current folder, which ``shutil.which`` (and CreateProcess) search first on
    Windows, nor through an empty or ``.`` PATH entry. On Windows only ``.exe`` / ``.com``
    files are run: a ``.bat`` / ``.cmd`` goes through ``cmd.exe``, which interprets ``&``,
    ``|`` … in the arguments (paths from the project's compile_commands.json among them)."""
    windows = os.name == "nt" if windows is None else windows
    if not name or "\0" in name:
        return None

    def candidates(base: str) -> list[str]:
        if not windows:
            return [base]
        if base.lower().endswith(WINDOWS_EXTS):
            return [base]
        return [base + ext for ext in WINDOWS_EXTS]

    def runnable(f: str) -> bool:
        if not os.path.isfile(f):
            return False
        return windows or os.access(f, os.X_OK)

    # a folder in the name: the host's separators, and on Windows also "\" and a drive ("C:x")
    if "/" in name or os.sep in name or (windows and re.search(r"[\\:]", name)):
        if not os.path.isabs(name):
            return None
        return next((f for f in candidates(name) if runnable(f)), None)
    folders = os.environ.get("PATH", os.defpath) if path is None else path
    for folder in folders.split(os.pathsep):
        folder = folder.strip().strip('"') if windows else folder
        if not folder or not os.path.isabs(folder):
            continue
        for f in candidates(os.path.join(folder, name)):
            if runnable(f):
                return f
    return None


def db_compiler_lookup(entry: DbEntry | None) -> str | None:
    """The name to look up on PATH for :func:`trusted_compiler` (None: not a known compiler)."""
    if entry is None:
        return None
    name = compiler_name(entry.compiler)
    return name if KNOWN_COMPILER.match(name) else None


def trusted_compiler(entry: DbEntry, which: Mapping[str, str | None]) -> str | None:
    """The database's compiler when it may be run: its base name is a known compiler
    (``gcc``, ``clang++``, ``arm-none-eabi-gcc``, ``xtensa-esp32-elf-gcc``, ``gcc-13`` …) and
    PATH (``which``) resolves that name to the same file the entry names. Else None."""
    name = db_compiler_lookup(entry)
    if name is None:
        return None
    on_path = which.get(name)
    if not on_path:
        return None
    named = entry.compiler
    if not re.search(r"[\\/]", named):
        return on_path  # a bare name: PATH decides
    p = Path(named)
    p = p if p.is_absolute() else entry.directory / p

    def real(x: str | Path) -> str:
        return os.path.normcase(os.path.realpath(x))

    candidates = {real(p)}
    if os.name == "nt" and not p.suffix:
        candidates.add(real(str(p) + ".exe"))
    return on_path if real(on_path) in candidates else None


def plan(
    lang: Lang,
    source: Path | None,
    opts: Options,
    *,
    which: Mapping[str, str | None],
    db_entry: DbEntry | None = None,
) -> Plan | str:
    """The command for ``lang``, or a message when no compiler is found. ``which`` maps
    program names to their full path (:func:`find_program` results) for the auto choices; for a
    ``db_entry`` it also holds its compiler's base name (see :func:`trusted_compiler`)."""
    opt = opts.opt if opts.opt in OPT_LEVELS else "-O2"
    folder = str(source.parent) if source is not None else None
    if lang in ("c", "cpp"):
        names = (
            (opts.cc, "clang", "gcc", "cc") if lang == "c" else (opts.cxx, "clang++", "g++", "c++")
        )
        what, key = ("C", "cc") if lang == "c" else ("C++", "cxx")
        compiler = None
        hint = ""
        if names[0]:  # the user's setting
            compiler = which.get(names[0]) or (names[0] if os.path.isabs(names[0]) else None)
            if compiler is None:
                return f"{names[0]} not found (setting asm_view.{key})"
        elif db_entry is not None:
            compiler = trusted_compiler(db_entry, which)
            if compiler is None:
                hint = (
                    f"compile_commands.json names {db_entry.compiler}, which is not run "
                    f"(only its flags are used); to use it, set asm_view.{key} in your user "
                    "settings"
                )
        flags = list(db_entry.flags) if db_entry else []
        if compiler is None:
            compiler = next((which.get(n) for n in names[1:] if which.get(n)), None)
        if compiler is None:
            return f"no {what} compiler found (setting asm_view.{key})"
        argv = [compiler, "-x", "c" if lang == "c" else "c++", *flags, *opts.extra]
        if folder:
            argv += ["-I", folder]
        # GCC / clang expand "@file" anywhere in argv (relative to the source's folder): no
        # argument may start with it, whatever its origin
        if any(a.startswith("@") for a in argv[1:]):
            return (
                "refused: a compiler argument starts with @ (a response file); "
                "check asm_view.cflags and the project's compile_commands.json"
            )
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
            hint=hint,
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
