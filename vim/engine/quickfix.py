"""The quickfix list (``:help quickfix``): ``:make`` / ``:grep`` output read into entries,
``:cnext`` / ``:cprevious`` … walking them.

The output is read with a fixed set of formats instead of Vim's ``'errorformat'``: what
compilers, linters, ``grep -n`` and ``rg --vimgrep`` print (``file:line:col: text``,
``file:line: text``), MSVC / C# (``file(line,col): text``) and Python tracebacks
(``File "file", line N``). Lines that match none of them are skipped.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Literal

type Kind = Literal["error", "warning", "info"]
MAX_ENTRIES = 10_000
# 'makeprg' / 'grepprg' of the engine alone; the glue replaces both with the programs'
# absolute paths (see :func:`makeprg` / :func:`grepprg`), or "" when they are not installed
DEFAULTS = {"makeprg": "make", "grepprg": "grep -rn $* ."}
RG_GREPPRG = "rg --vimgrep $*"


def makeprg(make: str | None) -> str:
    """The default ``'makeprg'``: ``make``'s path, already quoted for the shell; "" when it
    is not installed (:make then says so instead of letting the shell find a ``make.bat``
    in the project folder)."""
    return make or ""


def grepprg(rg: str | None, grep: str | None = None) -> str:
    """The default ``'grepprg'``: ``rg --vimgrep`` when ripgrep is installed, else
    ``grep -rn``; ``rg`` / ``grep`` are the programs' paths, already quoted for the shell.
    "" when neither is installed (:grep then says so: a bare ``grep`` would let ``cmd.exe``
    run a ``grep.bat`` from the project folder)."""
    if rg:
        return f"{rg} --vimgrep $*"
    if grep:
        return f"{grep} -rn $* ."
    return ""


_FILE = r"(?P<file>(?:[A-Za-z]:[\\/])?[^:\n\t\"<>|]+?)"
FORMATS = [
    re.compile(rf"^{_FILE}:(?P<line>\d+):(?P<col>\d+):?\s*(?P<text>.*)$"),
    re.compile(rf"^{_FILE}:(?P<line>\d+):\s*(?P<text>.*)$"),
    re.compile(rf"^{_FILE}\((?P<line>\d+)(?:,(?P<col>\d+))?\)\s*:\s*(?P<text>.*)$"),
    re.compile(r'^\s*File "(?P<file>[^"]+)", line (?P<line>\d+)(?P<text>.*)$'),
]
_WARNING = re.compile(r"\bwarning\b", re.IGNORECASE)
_INFO = re.compile(r"^\s*(note|info|hint)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Entry:
    path: str  # absolute when the command's folder was known
    line: int  # 1-based, as printed
    col: int  # 1-based; 0: none
    text: str
    kind: Kind = "error"


def parse(output: str, base: str | None, *, grep: bool = False) -> list[Entry]:
    """The entries in a command's output (at most :data:`MAX_ENTRIES`); see :func:`read`."""
    return read(output, base, grep=grep)[0]


def read(output: str, base: str | None, *, grep: bool = False) -> tuple[list[Entry], bool]:
    """The entries in a command's output, and whether there were more than
    :data:`MAX_ENTRIES` (the rest is dropped). Relative paths are taken from ``base``.
    ``grep``: every match is an ``info`` entry, its text the matching line, and its column
    (a byte offset in ``rg --vimgrep``, ``git grep --column``) becomes a character one."""
    out: list[Entry] = []
    for raw in output.replace("\r\n", "\n").split("\n"):
        if not raw.strip():
            continue
        if len(out) >= MAX_ENTRIES:  # one more entry: the list was cut
            if any(rx.match(raw) for rx in FORMATS):
                return out, True
            continue
        for rx in FORMATS:
            m = rx.match(raw)
            if m is None:
                continue
            path = m.group("file").strip()
            if not path or path.startswith(("-", " ")) or "://" in raw[: m.end("file") + 3]:
                continue
            if base is not None and not os.path.isabs(path):
                path = os.path.normpath(os.path.join(base, path))
            col = m.groupdict().get("col")
            text = m.group("text").strip()
            if rx is FORMATS[3]:
                text = "Traceback: " + text.lstrip(", ").strip() if text else "Traceback"
            column = int(col) if col else 0
            if grep and column > 1 and rx is FORMATS[0]:
                column = char_column(_line_text(raw, m.end("col")), column)
            kind: Kind = "info" if grep else _kind(text)
            out.append(Entry(path, int(m.group("line")), column, text, kind))
            break
    return out, False


def _line_text(raw: str, col_end: int) -> str:
    """The matched line after ``file:line:col:`` (its leading blanks kept)."""
    return raw[col_end + 1 :] if raw[col_end : col_end + 1] == ":" else raw[col_end:]


def char_column(line: str, byte_col: int) -> int:
    """A 1-based byte column in the UTF-8 ``line`` as a 1-based character column."""
    if line.isascii():
        return byte_col
    head = line.encode("utf-8")[: byte_col - 1]
    return len(head.decode("utf-8", errors="ignore")) + 1


def _kind(text: str) -> Kind:
    if _INFO.match(text):
        return "info"
    return "warning" if _WARNING.search(text) else "error"


def command(prg: str, args: str) -> str:
    """``'makeprg'`` / ``'grepprg'`` with the arguments: in place of ``$*``, else after it."""
    if "$*" in prg:
        return prg.replace("$*", args)
    return f"{prg} {args}".rstrip()


def listing(entries: list[Entry], index: int) -> str:
    """``:clist``: one numbered row per entry, the current one marked."""
    rows = []
    for i, e in enumerate(entries):
        where = f"{e.path}:{e.line}" + (f" col {e.col}" if e.col else "")
        mark = ">" if i == index else " "
        rows.append(f"{mark}{i + 1:3} {where}: {e.text}")
    return "\n".join(rows) + "\n"
