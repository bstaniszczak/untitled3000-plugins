"""Building a ``.prg`` with ACME, 64tass or KickAssembler, reading their messages, and the
VICE command line that runs it (with the labels loaded into VICE's monitor). Which
assembler a source is written for (also ca65, the cc65 suite's assembler: its builds are in
``cc65.py``)."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

type Kind = Literal["acme", "64tass", "kickass", "ca65", "cc65", "basic"]
# the assemblers c64_asm.assembler may name (ca65 and cc65 / C build through cc65.py)
KINDS: tuple[Kind, ...] = ("acme", "64tass", "kickass", "ca65")


@dataclass(frozen=True)
class Build:
    kind: Kind
    argv: list[str]
    prg: Path
    # VICE monitor labels (al C:0810 .start), handed to VICE as -moncommands; None for a
    # build that writes none (BASIC): a file of that name in the folder is never passed
    labels: Path | None
    listing: Path | None = None  # address per source line (ACME report, 64tass listing)
    source: Path | None = None  # its paths are relative to this file's folder
    # C (cc65.py): the commands run one after the other (``argv`` is the first), ld65's
    # debug file, and the other files and folders the build writes
    steps: tuple[list[str], ...] = ()
    debug_info: Path | None = None
    extra_outputs: tuple[Path, ...] = ()
    symbols: Path | None = None  # ACME's --symbollist file (the build writes it, so it is checked)


@dataclass(frozen=True)
class Message:
    path: str
    line: int  # 1-based
    col: int  # 1-based, 0: unknown
    severity: Literal["error", "warning"]
    text: str


@dataclass
class Settings:
    assembler: str = "auto"  # auto, acme, 64tass, kickass, ca65
    acme: str = "acme"
    tass: str = "64tass"
    kickass_jar: str = ""  # KickAss.jar
    java: str = "java"
    output_dir: str = "build"
    extra: list[str] = field(default_factory=list)


# Directives and label forms only ca65 has (64tass has .proc / .segment too, without the
# quotes; KickAssembler's .import names a kind of file): a source with one is ca65's.
# A cheap local label (``@x:``) alone is not enough outside a .s file (_CA65_LOCAL).
_CA65 = re.compile(
    r"^[ \t]*(?:[A-Za-z_@][\w@]*:[ \t]*)?\.(?:segment[ \t]*\"|endproc\b|importzp\b|exportzp\b|"
    r"globalzp\b|export\b|import[ \t]+(?!(?:source|binary|c64|text)\b)[A-Za-z_@]|res\b|"
    r"setcpu\b|autoimport\b|macpack\b|feature\b|asciiz\b|lobytes\b|hibytes\b|"
    r"zeropage\b|rodata\b|code\b|endscope\b|endrepeat\b|endrep\b)"
    r"|^:(?:\s|$)|\s(?:jmp|b[a-z]{2})[ \t]+:[+-]+",
    re.M | re.I,
)
# ca65's cheap local label at a line start. ``@name:`` is not proof of ca65 (another
# assembler's source may have such a label), so in an .asm file this alone does not pick
# ca65 ahead of KickAssembler's or 64tass's own syntax.
_CA65_LOCAL = re.compile(r"^[ \t]*@\w+:", re.M)
# The GNU assembler's (a .s file of another CPU next to C code: not 6502 assembly)
_GNU = re.compile(
    r"^[ \t]*\.(?:globl|section|text|type|size|cfi_\w+|thumb|arm|syntax|intel_syntax|"
    r"att_syntax|p2align|balign|file|ident|long|quad|asciz|string)\b|%[re]?[a-z]{1,3}\d*\b",
    re.M,
)
_MNEMONIC_LINE = re.compile(
    r"^(?:[A-Za-z_@][\w@]*:?|:)?[ \t]+(?:adc|and|asl|bcc|bcs|beq|bit|bmi|bne|bpl|brk|bvc|"
    r"bvs|clc|cld|cli|clv|cmp|cpx|cpy|dec|dex|dey|eor|inc|inx|iny|jmp|jsr|lda|ldx|ldy|lsr|"
    r"nop|ora|pha|php|pla|plp|rol|ror|rti|rts|sbc|sec|sed|sei|sta|stx|sty|tax|tay|tsx|txa|"
    r"txs|tya)\b",
    re.M | re.I,
)
# A line's own syntax, from the start of a line: ``[ \t]*``, not ``\s*`` (which also takes
# line breaks, so a run of blank lines would be scanned again from every line in it)
_ACME_SYNTAX = re.compile(
    r"^[ \t]*!(to|source|src|byte|by|word|wo|zone|zn|pseudopc|binary)\b", re.M | re.I
)
_KICK_SYNTAX = re.compile(
    r"BasicUpstart2?[ \t]*\(|^[ \t]*\.pc[ \t]*=|^[ \t]*\.(const|var|import)\b|^[ \t]*//", re.M
)
_TASS_SYNTAX = re.compile(r"^[ \t]*\.(cpu|enc|cdef|binclude|proc|block|logical)\b", re.M | re.I)
HEAD = 20000  # the characters of a source looked at


def looks_like_ca65(text: str) -> bool:
    """Whether a source uses ca65-only syntax (``.segment "CODE"``, ``.proc`` … ``.endproc``,
    ``.import`` / ``.export``, ``.res``, cheap local labels ``@x:``, unnamed labels ``:``)."""
    head = text[:HEAD]
    return bool(_CA65.search(head) or _CA65_LOCAL.search(head))


def ca65_directives(text: str) -> bool:
    """Whether a source uses ca65's own directives or unnamed labels: :func:`looks_like_ca65`
    without the cheap local labels (``@x:``), which other assemblers' sources may have."""
    return bool(_CA65.search(text[:HEAD]))


def s_file_is_6502(text: str, assembler: str, c_folder: bool) -> bool:
    """Whether a ``.s`` file (also the GNU assembler's suffix) is C64 assembly: ca65's
    syntax, another C64 assembler's own syntax, ``c64_asm.assembler`` set to ca65, or 6502
    instructions without GNU directives in a folder with C files (a cc65 project)."""
    head = text[:HEAD]
    if assembler == "ca65" or ca65_directives(head):
        return True
    if _GNU.search(head):
        return False
    if _CA65_LOCAL.search(head):
        return True
    if detect(head, Settings(), {}) is not None:
        return True
    return c_folder and bool(_MNEMONIC_LINE.search(head))


def detect(
    text: str,
    settings: Settings,
    which: Mapping[str, str | None],
    *,
    suffix: str = "",
    c_folder: bool = False,
) -> Kind | None:
    """The assembler for a source: the setting, else the syntax (``!to`` / ``!byte`` → ACME,
    ca65's own directives → ca65, ``.cpu`` / ``.text`` with ``*=`` → 64tass,
    ``BasicUpstart2`` / ``.pc`` / ``//`` comments → KickAssembler), else the first one
    installed. A ``.s`` file (``suffix``) in a folder with C files (``c_folder``) is always
    ca65's (cc65 assembles it with the C), else ca65's unless its syntax says otherwise. A
    cheap local label (``@x:``) alone picks ca65 only for a ``.s`` file."""
    if suffix == ".s" and c_folder:
        return "ca65"
    if settings.assembler in KINDS:
        return settings.assembler  # type: ignore[return-value]
    head = text[:HEAD]
    if _ACME_SYNTAX.search(head):
        return "acme"
    if ca65_directives(head):
        return "ca65"
    if _KICK_SYNTAX.search(head):
        return "kickass"
    if _TASS_SYNTAX.search(head):
        return "64tass"
    if suffix == ".s":
        return "ca65"
    if which.get(settings.acme):
        return "acme"
    if which.get(settings.tass):
        return "64tass"
    if settings.kickass_jar and which.get(settings.java):
        return "kickass"
    return None


WINDOWS_EXTS = (".exe", ".com")  # not .bat / .cmd: cmd.exe would read the arguments


def find_program(name: str, path: str | None = None, *, windows: bool | None = None) -> str | None:
    """``name`` as an absolute path to an executable, or None.

    A name with a folder must be absolute: a relative one would depend on the editor's
    current folder. A bare name is looked up in the absolute folders of PATH only, never in
    the current folder (which ``shutil.which`` and CreateProcess search first on Windows),
    nor through an empty or ``.`` PATH entry; builds run in the source's folder. On Windows
    only ``.exe`` / ``.com`` files are run: a ``.bat`` / ``.cmd`` goes through ``cmd.exe``,
    which interprets ``&``, ``|`` ... in the arguments (file names among them)."""
    windows = os.name == "nt" if windows is None else windows
    if not name or "\0" in name:
        return None

    def candidates(base: str) -> list[str]:
        if not windows or base.lower().endswith(WINDOWS_EXTS):
            return [base]
        return [base + ext for ext in WINDOWS_EXTS]

    def runnable(f: str) -> bool:
        return os.path.isfile(f) and (windows or os.access(f, os.X_OK))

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


def inside(path: Path, folder: Path) -> bool:
    """Whether ``path``, with its symbolic links and ``..`` resolved, is ``folder`` or under it."""
    real = os.path.normcase(os.path.realpath(path))
    base = os.path.normcase(os.path.realpath(folder))
    try:
        return os.path.commonpath([real, base]) == base
    except ValueError:  # another drive (Windows)
        return False


def output_folder(source: Path, value: str, *, any_folder: bool) -> Path | None:
    """The folder a build writes ``<name>.prg`` / ``.vs`` / ``.lst`` / ``.d64`` into:
    ``value`` relative to the source's folder. Unless ``any_folder`` (the user's own setting)
    it must stay in that folder: an absolute or drive-qualified path, or ``..`` or a symbolic
    link leading out of it, give None. A project's value comes with a cloned repository and
    must not overwrite files of those names elsewhere."""
    base = source.parent
    value = value.strip()
    if any_folder:
        path = Path(value) if value else base
        return path if path.is_absolute() else base / path
    win = PureWindowsPath(value)
    if not value or win.drive or win.root or PurePosixPath(value).is_absolute():
        return None
    path = base / value
    return path if inside(path, base) else None


def linked(paths: Iterable[Path | None]) -> list[Path]:
    """The paths that are symbolic links: a build would write through them, wherever they
    point (a repository can hold ``build/game.prg`` -> a file elsewhere)."""
    return [p for p in paths if p is not None and os.path.islink(p)]


def plan(
    kind: Kind, source: Path, settings: Settings, which: Mapping[str, str | None]
) -> Build | str:
    """The command line, or why it cannot run."""
    out_dir = Path(settings.output_dir)
    if not out_dir.is_absolute():
        out_dir = source.parent / out_dir
    prg = out_dir / (source.stem + ".prg")
    labels = out_dir / (source.stem + ".vs")
    symbols = out_dir / (source.stem + ".sym")  # ACME's own symbol list, not the source's !sl
    listing: Path | None = out_dir / (source.stem + ".lst")
    if kind == "acme":
        exe = which.get(settings.acme)
        if not exe:
            return f"ACME not found (setting c64_asm.acme): {settings.acme}"
        argv = [exe, "--format", "cbm", "--outfile", str(prg), "--vicelabels", str(labels)]
        # -l too (ACME 0.97 --symbollist, older --labeldump): a source's !sl "../x"
        # would write its list wherever it says
        argv += ["-l", str(symbols)]
        argv += ["--report", str(listing), *settings.extra, str(source)]
    elif kind == "64tass":
        exe = which.get(settings.tass)
        if not exe:
            return f"64tass not found (setting c64_asm.tass): {settings.tass}"
        argv = [exe, "--cbm-prg", "-a", "-o", str(prg), "--vice-labels", "-l", str(labels)]
        argv += ["-L", str(listing), "--line-numbers", *settings.extra, str(source)]
    else:
        java = which.get(settings.java)
        if not settings.kickass_jar:
            return "KickAssembler needs its jar (setting c64_asm.kickass_jar)"
        if not os.path.isabs(settings.kickass_jar):  # the build runs in the source's folder
            return f"c64_asm.kickass_jar must be a full path: {settings.kickass_jar}"
        if not java:
            return f"java not found (setting c64_asm.java): {settings.java}"
        # -o is taken relative to -odir; the .vs symbols go to -odir too
        argv = [java, "-jar", settings.kickass_jar, str(source), "-odir", str(out_dir)]
        argv += ["-o", prg.name, "-vicesymbols", *settings.extra]
        listing = None  # no line listing: breakpoints on lines need ACME or 64tass
    sym = symbols if kind == "acme" else None
    return Build(kind, argv, prg, labels, listing, source, symbols=sym)


_ACME = re.compile(
    r"^(?P<sev>Error|Warning|Serious error) - File (?P<file>.+?), line (?P<line>\d+)"
    r"(?: \([^)]*\))?: (?P<text>.*)$"
)
# the plugin's own --outfile / --symbollist next to a !to / !sl in the source
ACME_NOISE = {
    "Output file already chosen.",
    "Label dump file already chosen.",
    "Symbol list file already chosen.",
    "Symbol list file name already chosen.",  # ACME 0.97's wording
}
_TASS = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+): (?P<sev>error|warning|fatal): (?P<text>.*)$"
)
_KICK_HEAD = re.compile(r"^[ \t]*(?P<sev>Error|Warning): (?P<text>.*)$")
_KICK_AT = re.compile(r"^[ \t]*at line (?P<line>\d+), column (?P<col>\d+) in (?P<file>.*\S)[ \t]*$")


def parse_messages(kind: Kind, output: str) -> list[Message]:
    out: list[Message] = []
    lines = output.splitlines()
    for i, raw in enumerate(lines):
        if kind == "acme":
            m = _ACME.match(raw)
            if m and m.group("text") in ACME_NOISE:
                continue
            if m:
                sev = "warning" if m.group("sev") == "Warning" else "error"
                out.append(Message(m.group("file"), int(m.group("line")), 0, sev, m.group("text")))
        elif kind == "64tass":
            m = _TASS.match(raw)
            if m:
                sev = "warning" if m.group("sev") == "warning" else "error"
                out.append(
                    Message(
                        m.group("file"),
                        int(m.group("line")),
                        int(m.group("col")),
                        sev,
                        m.group("text"),
                    )
                )
        else:
            m = _KICK_HEAD.match(raw)
            if m:
                for nxt in lines[i + 1 : i + 4]:
                    at = _KICK_AT.match(nxt)
                    if at:
                        sev = "warning" if m.group("sev") == "Warning" else "error"
                        out.append(
                            Message(
                                at.group("file"),
                                int(at.group("line")),
                                int(at.group("col")),
                                sev,
                                m.group("text"),
                            )
                        )
                        break
    return out[:200]


# VICE runs the autostart in warp mode by default (AutostartWarp): the machine boots and
# loads at full speed. The plugin asks for 100 % throughout; c64_asm.vice_args come after
# these, so ["-warp"] or ["-autostart-warp"] turn it back on.
REAL_SPEED = ["+warp", "+autostart-warp"]


def vice_argv(vice: str, prg: Path, labels: Path | None, extra: list[str]) -> list[str]:
    """``x64sc`` autostarting ``prg`` (injected into RAM) at 100 % speed, the labels in its
    monitor."""
    argv = [vice, "-autostartprgmode", "1", *REAL_SPEED, *extra]
    if labels is not None and labels.exists():
        argv += ["-moncommands", str(labels)]
    return [*argv, str(prg)]
