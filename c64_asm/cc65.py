"""C for the C64 with the cc65 suite: finding cc65 / ca65 / ld65 and their library folder,
the command lines of a build, reading their messages, and the files the plugin writes on
request (clangd's ``compile_flags.txt``, a starter ``main.c``).

What a build compiles: the C file (``.c``) or header (``.h``) being edited and every other
``.c`` and ca65 ``.s`` file of the same folder (not its subfolders), so a small multi-file
cc65 project builds with one key; a loose file builds alone. An ``X.s`` next to an ``X.c``
is skipped (cc65's own output, compiling it again would define every symbol twice).

A pure assembly program (ca65 ``.s`` files, no ``.c`` in the folder) builds from every
``.s`` file of the folder with ca65 and ld65's stock ``c64-asm.cfg`` and cc65's BASIC
header (``-u __EXEHDR__``: ``10 SYS 2061``, the code starts at $080D), see
:func:`asm_plan`.

The plugin runs cc65, ca65 and ld65 itself rather than ``cl65``: ``cl65`` writes its
temporary ``X.s`` next to the source, which would overwrite (and delete) a hand-written
``X.s`` there. The ``c64_asm.cl65`` setting names the suite: its folder holds the other
three programs (as in every cc65 install).
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from . import assemblers as asm

C_SUFFIXES = {".c", ".h"}
TARGET = "c64"
# a folder with more sources than this is not "a small project in a folder"
MAX_SOURCES = 64
OPTIMIZE = re.compile(r"-O[irs]*")
# the generated assembly of a C file is read to map ld65's messages back to C lines
MAX_GENERATED = 8 * 1024 * 1024
# cc65-only headers: a C file including one of them is a C64 / cc65 file
CC65_HEADERS = (
    "c64.h",
    "cbm.h",
    "peekpoke.h",
    "6502.h",
    "c128.h",
    "cc65.h",
    "_vic2.h",
    "_sid.h",
    "_6526.h",
    "joystick.h",
    "tgi.h",
    "mouse.h",
    "em.h",
    "serial.h",
)
_CC65_INCLUDE = re.compile(
    r"^[ \t]*#[ \t]*include[ \t]*[<\"](?:"
    + "|".join(re.escape(h) for h in CC65_HEADERS)
    + r")[>\"]",
    re.M,
)
# ld65 takes one -C / -t: when the user's ld65_args name a configuration or target, the
# plugin's -C is left out
LD65_CONFIG_ARGS = {"-C", "--config", "-t", "--target"}
MARKER = "__CC65__"  # in compile_flags.txt / .clangd: the folder was set up for cc65


@dataclass
class CSettings:
    cl65: str = "cl65"
    optimize: str = "-O"  # -O, -Oi, -Or, -Os (or combined, -Oirs), or "none"
    cc65_args: list[str] = field(default_factory=list)
    ld65_args: list[str] = field(default_factory=list)
    output_dir: str = "build"


@dataclass(frozen=True)
class Suite:
    cc65: str
    ca65: str
    ld65: str
    home: Path  # the library folder: include/, asminc/, lib/, cfg/


def looks_like_cc65(text: str) -> bool:
    """Whether a C file's text is cc65 code: it includes a cc65-only header (``c64.h``,
    ``conio.h`` is not enough: other compilers have one) or names ``__CC65__``."""
    head = text[:20000]
    return bool(_CC65_INCLUDE.search(head)) or MARKER in head or "__C64__" in head


def find_suite(cl65: str, *, windows: bool | None = None) -> Suite | str:
    """cc65, ca65 and ld65 from the folder of ``cl65`` (a name looked up in PATH's absolute
    folders, or a full path) and the install's library folder, or why not. Without the
    library folder nothing runs: the tools would look for ``c64.cfg`` / ``c64.lib`` / headers
    in the project's folder (their working folder) instead of the install."""
    exe = asm.find_program(cl65, windows=windows)
    if exe is None:
        return (
            f"cl65 not found (setting c64_asm.cl65): {cl65}; install cc65 "
            "(cc65.github.io) or name its cl65 with a full path"
        )
    folder = Path(exe).parent
    tools: dict[str, str] = {}
    for name in ("cc65", "ca65", "ld65"):
        found = asm.find_program(str(folder / name), windows=windows)
        if found is None:
            return f"{name} is not next to {exe}: the cc65 suite looks incomplete"
        tools[name] = found
    home = library_home(exe)
    if home is None:
        return (
            f"cc65's library folder (include/c64.h, lib/c64.lib, cfg/c64.cfg) not found for "
            f"{exe}: set the CC65_HOME environment variable to it (an absolute path) or point "
            "c64_asm.cl65 at the cl65 of a complete cc65 install; nothing is run without it"
        )
    return Suite(tools["cc65"], tools["ca65"], tools["ld65"], home)


def _is_home(path: Path) -> bool:
    return (path / "include" / "c64.h").is_file()


def library_home(cl65: str, env: Mapping[str, str] | None = None) -> Path | None:
    """cc65's library folder (``include/``, ``lib/``, ``cfg/``, ``asminc/``) for the
    ``cl65`` at that path: ``CC65_HOME``, then the install's own layout (``share/cc65`` next
    to ``bin/``, as Homebrew and Linux packages have it, or the folder above ``bin\\``, as
    the Windows snapshot zip has it, also through a symbolic link), then what ``cl65
    --print-target-path`` says. Never a folder of the project."""
    env = os.environ if env is None else env
    candidates: list[Path] = []
    home = env.get("CC65_HOME", "")
    if home and os.path.isabs(home):
        candidates.append(Path(home))
    for exe in (Path(cl65), Path(os.path.realpath(cl65))):
        top = exe.parent.parent
        candidates += [top / "share" / "cc65", top / "share" / "cc65-2", top]
    if os.name != "nt":
        candidates += [Path("/usr/share/cc65"), Path("/usr/local/share/cc65")]
    for c in candidates:
        if _is_home(c):
            return c
    try:
        out = subprocess.run(
            [cl65, "--print-target-path"],
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    target = Path(out.splitlines()[0]) if out else None
    if target is not None and target.is_absolute() and _is_home(target.parent):
        return target.parent
    return None


def sources_for(source: Path) -> tuple[list[Path], list[Path]] | str:
    """The ``.c`` and ``.s`` files a build of ``source`` compiles (see the module's doc), and
    the ``.s`` files skipped because a ``.c`` of that name is there."""
    folder = source.parent
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError as e:
        return f"cannot list {folder}: {e}"
    c_files = [p for p in entries if p.suffix.lower() == ".c" and p.is_file()]
    stems = {p.stem.lower() for p in c_files}
    s_files, skipped = [], []
    for p in entries:
        if p.suffix.lower() == ".s" and p.is_file():
            (skipped if p.stem.lower() in stems else s_files).append(p)
    if source.suffix.lower() == ".c" and source not in c_files:
        c_files.insert(0, source)
    if not c_files:
        return f"no .c file in {folder}"
    if len(c_files) + len(s_files) > MAX_SOURCES:
        return (
            f"{folder} has over {MAX_SOURCES} .c / .s files; build it with a makefile (the "
            "plugin builds small projects: one folder)"
        )
    return c_files + s_files, skipped


def own_config(settings: CSettings) -> bool:
    """Whether the user's ``ld65_args`` name a configuration or target (ld65 takes one)."""
    return any(a in LD65_CONFIG_ARGS or a.startswith(("--config=", "--target="))
               for a in settings.ld65_args)  # fmt: skip


def has_c_files(folder: Path) -> bool:
    """Whether ``folder`` holds a ``.c`` file (worker thread: it lists the folder). A
    ``.s`` file there is part of a cc65 C program, so it is ca65's."""
    try:
        with os.scandir(folder) as entries:
            for n, entry in enumerate(entries):
                if n > 4096:
                    return False
                if entry.name.lower().endswith(".c") and entry.is_file():
                    return True
    except OSError:
        return False
    return False


def asm_sources_for(source: Path) -> list[Path] | str:
    """The ``.s`` files of a pure ca65 program: every one in ``source``'s folder (not its
    subfolders); files a source includes should be named ``.inc``."""
    folder = source.parent
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError as e:
        return f"cannot list {folder}: {e}"
    found = [p for p in entries if p.suffix.lower() == ".s" and p.is_file()]
    if source.suffix.lower() == ".s" and source not in found:
        found.insert(0, source)
    if not found:
        return f"no .s file in {folder}"
    if len(found) > MAX_SOURCES:
        return (
            f"{folder} has over {MAX_SOURCES} .s files; build it with a makefile (the "
            "plugin builds small projects: one folder)"
        )
    return found


def asm_plan(
    source: Path, sources: list[Path], suite: Suite, settings: CSettings, out_dir: Path
) -> asm.Build:
    """A pure ca65 program: each ``.s`` assembled by ca65 (``-t c64 -g``) into ``obj/``,
    linked by ld65 with the stock ``c64-asm.cfg`` and cc65's BASIC header (``-u
    __EXEHDR__``, from ``c64.lib``), the debug file, VICE labels and a map. With a
    ``-C`` / ``--config`` (or ``-t``) of the user's own in ``c64_asm.ld65_args`` that is
    used instead (and no BASIC header is asked for). The install's configuration and
    ``c64.lib`` go by their full paths, as in :func:`plan`.

    The entry file (``main.s``, else the edited file) is linked first: the BASIC header's
    ``SYS 2061`` enters the start of the ``CODE`` segment, which is the first object's."""
    names = [p for p in sources if p.suffix.lower() == ".s"]
    main = next((p for p in names if p.stem.lower() == "main"), None)
    entry = main or (source if source in sources else sources[0])
    sources = [entry, *(p for p in sources if p != entry)]
    name = (main or source).stem
    obj = out_dir / "obj"
    prg = out_dir / f"{name}.prg"
    dbg, lbl, mapfile = (out_dir / f"{name}{ext}" for ext in (".dbg", ".lbl", ".map"))
    home = suite.home
    asminc = ["--include-dir", str(home / "asminc")]
    libs = ["--lib-path", str(home / "lib"), "--cfg-path", str(home / "cfg")]
    config = [] if own_config(settings) else [
        "-C", str(home / "cfg" / "c64-asm.cfg"), "-u", "__EXEHDR__"]  # fmt: skip
    steps: list[list[str]] = []
    objects: list[str] = []
    for src in sources:
        src = src.absolute()
        out = obj / f"{src.stem}.s.o"
        steps.append([suite.ca65, "-t", TARGET, "-g", *asminc, "-o", str(out), str(src)])
        objects.append(str(out))
    steps.append([suite.ld65, *config, *libs, "-o", str(prg), "--dbgfile", str(dbg),
                  "-Ln", str(lbl), "-m", str(mapfile), *settings.ld65_args, *objects,
                  str(home / "lib" / f"{TARGET}.lib")])  # fmt: skip
    return asm.Build("ca65", steps[0], prg, lbl, None, source, steps=tuple(steps),
                     debug_info=dbg, extra_outputs=(mapfile, obj))  # fmt: skip


def program_name(source: Path, sources: list[Path]) -> str:
    """``main`` when the folder has a ``main.c``, else the edited ``.c`` file's name, else
    the first ``.c`` file's."""
    names = [p for p in sources if p.suffix.lower() == ".c"]
    if any(p.stem.lower() == "main" for p in names):
        return next(p.stem for p in names if p.stem.lower() == "main")
    if source.suffix.lower() == ".c":
        return source.stem
    return names[0].stem


def plan(
    source: Path, sources: list[Path], suite: Suite, settings: CSettings, out_dir: Path
) -> asm.Build | str:
    """The build's steps: each ``.c`` compiled by cc65 into ``obj/<name>.c.s`` and assembled
    by ca65, each ``.s`` assembled, all linked by ld65 into ``<program>.prg`` with the debug
    file (``.dbg``), VICE labels (``.lbl``) and a map (``.map``) — every path absolute, so
    the debug file names the sources by their full paths. The install's include folders,
    linker configuration (``-C``, unless the user's ``ld65_args`` name one) and ``c64.lib``
    are passed by their full paths: ld65 looks in its working folder (the source's) first
    for a configuration or library given by name."""
    opt = settings.optimize.strip()
    if opt.lower() == "none" or not opt:
        opt_args: list[str] = []
    elif OPTIMIZE.fullmatch(opt):
        opt_args = [opt]
    else:
        return f"c64_asm.cc65_optimize must be -O, -Oi, -Or, -Os (or e.g. -Oirs) or none: {opt}"
    name = program_name(source, sources)
    obj = out_dir / "obj"
    prg = out_dir / f"{name}.prg"
    dbg, lbl, mapfile = (out_dir / f"{name}{ext}" for ext in (".dbg", ".lbl", ".map"))
    home = suite.home
    inc = ["--include-dir", str(home / "include")]
    asminc = ["--include-dir", str(home / "asminc")]
    libs = ["--lib-path", str(home / "lib"), "--cfg-path", str(home / "cfg")]
    config = [] if own_config(settings) else ["-C", str(home / "cfg" / f"{TARGET}.cfg")]
    steps: list[list[str]] = []
    objects: list[str] = []
    for src in sources:
        src = src.absolute()
        if src.suffix.lower() == ".c":
            generated = obj / f"{src.stem}.c.s"
            out = obj / f"{src.stem}.c.o"
            steps.append([suite.cc65, "-t", TARGET, *opt_args, "-g", *inc, *settings.cc65_args,
                          "-o", str(generated), str(src)])  # fmt: skip
            steps.append([suite.ca65, "-t", TARGET, "-g", *asminc, "-o", str(out),
                          str(generated)])  # fmt: skip
        else:
            out = obj / f"{src.stem}.s.o"
            steps.append([suite.ca65, "-t", TARGET, "-g", *asminc, "-o", str(out), str(src)])
        objects.append(str(out))
    steps.append([suite.ld65, *config, *libs, "-o", str(prg), "--dbgfile", str(dbg),
                  "-Ln", str(lbl), "-m", str(mapfile), *settings.ld65_args, *objects,
                  str(home / "lib" / f"{TARGET}.lib")])  # fmt: skip
    return asm.Build("cc65", steps[0], prg, lbl, None, source, steps=tuple(steps),
                     debug_info=dbg, extra_outputs=(mapfile, obj))  # fmt: skip


# -- messages ------------------------------------------------------------------------------------
# cc65 2.18: "file(5): Error: text"; newer cc65: "file:5: Error: text" (maybe with a column);
# ca65 "file(5): Error: text"; ld65 "ld65: Warning: file(45): text" / "ld65: Error: text"
_MSG = re.compile(
    r"^(?P<file>.+?)(?:\((?P<line>\d+)\)|:(?P<line2>\d+)(?::(?P<col>\d+))?):\s*"
    r"(?P<sev>Error|Warning|Fatal|Note|error|warning|fatal|note):\s*(?P<text>.*)$"
)
_LD = re.compile(r"^ld65: (?P<sev>Error|Warning): (?P<rest>.*)$")
_LD_AT = re.compile(r"^(?P<file>.+?)\((?P<line>\d+)\): (?P<text>.*)$")
_UNRESOLVED = re.compile(r"^Unresolved external '(?P<name>[^']+)' referenced in:[ \t]*+$")
_REF = re.compile(r"^[ \t]++(?P<file>.+?)\((?P<line>\d++)\)[ \t]*+$")


def parse_messages(output: str) -> list[asm.Message]:
    """cc65's, ca65's and ld65's errors and warnings. A message without a place (most of
    ld65's) has the path ``""``."""
    out: list[asm.Message] = []
    lines = output.splitlines()
    for i, raw in enumerate(lines):
        m = _LD.match(raw)
        if m:
            sev = "warning" if m.group("sev") == "Warning" else "error"
            at = _LD_AT.match(m.group("rest"))
            if at:
                out.append(asm.Message(at.group("file"), int(at.group("line")), 0, sev,
                                       at.group("text")))  # fmt: skip
            else:
                out.append(asm.Message("", 0, 0, sev, m.group("rest")))
            continue
        m = _UNRESOLVED.match(raw)
        if m:
            text = f"Unresolved external '{m.group('name')}' (not defined in any source)"
            for nxt in lines[i + 1 : i + 21]:
                ref = _REF.match(nxt)
                if ref is None:
                    break
                out.append(asm.Message(ref.group("file"), int(ref.group("line")), 0, "error",
                                       text))  # fmt: skip
            continue
        m = _MSG.match(raw)
        if m:
            sev_word = m.group("sev").lower()
            sev = "warning" if sev_word in ("warning", "note") else "error"
            line = int(m.group("line") or m.group("line2"))
            col = int(m.group("col") or 0)
            out.append(asm.Message(m.group("file"), line, col, sev, m.group("text")))
    return out[:200]


_DBG_LINE = re.compile(r'^\s*\.dbg\s+line\s*,\s*"(?P<file>(?:[^"\\]|\\.)*)"\s*,\s*(?P<line>\d+)')


def map_generated(generated: Path, line: int) -> tuple[str, int] | None:
    """The C file and line a line of cc65's generated assembly came from: the last
    ``.dbg line, "file.c", N`` above it. None when the file is too big or has none."""
    try:
        if generated.stat().st_size > MAX_GENERATED:
            return None
        text = generated.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found: tuple[str, int] | None = None
    for n, raw in enumerate(text.splitlines(), start=1):
        if n > line:
            break
        m = _DBG_LINE.match(raw)
        if m:
            found = (m.group("file"), int(m.group("line")))
        elif raw.strip().startswith(".dbg") and raw.split()[1:2] == ["line"]:
            found = None  # ".dbg line" alone ends the C line
    return found


def dbg_file(name: str, cwd: Path) -> str:
    """The file a ``.dbg line`` name means: cc65 writes the name it was given as it is (the
    backslashes of a Windows path single); an escaped form (doubled backslashes) is read too.
    The raw name when that file is there, else the unescaped one when it is, else the raw."""
    plain = re.sub(r"\\(.)", r"\1", name)
    for candidate in (name, plain):
        if (cwd / candidate).is_file():
            return candidate
    return name


def place_messages(
    messages: list[asm.Message], source: Path, obj: Path, cwd: Path
) -> list[asm.Message]:
    """Messages on files the user edits: one on cc65's generated assembly (``obj/x.c.s``:
    ld65's unresolved externals, ca65's errors in inline ``asm``) goes to its C line; one
    without a place, or on a file that is not there (a library module), goes to the first
    line of ``source`` with its place in the text."""
    out: list[asm.Message] = []
    obj_real = os.path.normcase(os.path.realpath(obj))
    for m in messages:
        path = Path(m.path) if m.path else None
        if path is not None and not path.is_absolute():
            path = cwd / path
        if path is not None and os.path.normcase(os.path.realpath(path.parent)) == obj_real:
            mapped = map_generated(path, m.line)
            if mapped is not None:
                name = dbg_file(mapped[0], cwd)
                out.append(asm.Message(name, mapped[1], 0, m.severity, m.text))
                continue
        if path is None or not path.is_file():
            where = f"{m.path}({m.line}): " if m.path else ""
            out.append(asm.Message(str(source), 1, 0, m.severity, where + m.text))
            continue
        out.append(asm.Message(str(path), m.line, m.col, m.severity, m.text))
    return out


# -- files written on request ---------------------------------------------------------------------
def version_number(version_text: str) -> int | None:
    """``__CC65__`` for ``cc65 V2.18``: major * 0x100 + minor * 0x10 (as cc65 defines it)."""
    m = re.search(r"V(\d+)\.(\d+)", version_text)
    return int(m.group(1)) * 0x100 + int(m.group(2)) * 0x10 if m else None


def compile_flags(home: Path, cc65_version: int | None = None) -> str:
    """clangd's ``compile_flags.txt`` for cc65 code: cc65's headers instead of the system's,
    its predefined macros, and its keywords (``__fastcall__``, ``asm`` …) defined away so
    clangd does not flag them. One argument per line, as clangd reads the file."""
    flags = [
        "-xc",
        "-std=c99",
        "-nostdinc",
        f"-isystem{home / 'include'}",
        f"-D__CC65__={hex(cc65_version or 0x320)}",
        "-D__C64__=1",
        "-D__CBM__=1",
        "-D__CC65_STD_C89__=1",
        "-D__CC65_STD_C99__=2",
        "-D__CC65_STD_CC65__=3",
        "-D__CC65_STD__=3",
        "-D__fastcall__=",
        "-D__cdecl__=",
        "-D__near__=",
        "-D__far__=",
        "-D__huge__=",
        "-D__asm__(...)=",
        "-Dasm(...)=",
        "-D__A__=0",
        "-D__AX__=0",
        "-D__EAX__=0",
        "-Wno-main-return-type",
        "-ferror-limit=0",  # the errors .clangd hides would otherwise stop clangd early
    ]
    return "\n".join(flags) + "\n"


def clangd_config() -> str:
    """clangd's ``.clangd`` next to ``compile_flags.txt``: cc65's ``c64.h`` declares its
    drivers as ``extern void c64_..._drv[];``, which cc65 accepts and clang rejects (an array
    of ``void``); the error is hidden so the user's own code is checked."""
    return (
        f"# Written by C64: Set Up C Project for cc65 ({MARKER}).\n"
        "# cc65's c64.h declares its drivers as arrays of void, which clang rejects.\n"
        "Diagnostics:\n"
        "  Suppress:\n"
        "    - array_incomplete_or_sizeless_type\n"
    )


STARTER = """\
/* main.c: a first C64 program for cc65.
** Ctrl+F5 builds it and runs it in VICE; F9 sets a breakpoint, F5 debugs.
*/
#include <conio.h>
#include <c64.h>

static unsigned char presses;

int main(void)
{
    bordercolor(COLOR_BLUE);
    bgcolor(COLOR_BLACK);
    textcolor(COLOR_LIGHTBLUE);
    clrscr();
    cputsxy(2, 2, "hello from cc65!");
    cputsxy(2, 4, "press a key to change the border");
    for (;;) {
        if (kbhit()) {
            cgetc();
            ++presses;
            VIC.bordercolor = presses & 15;
        }
    }
    return 0;
}
"""
