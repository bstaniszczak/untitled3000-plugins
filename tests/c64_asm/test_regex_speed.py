"""Every regular expression of the plugin stays fast on pathological text.

Some run on the GUI thread over the first 20 000 characters of a tab (is this ``.s`` file
6502 code?), others over a line of a tab or of a tool's output. A pattern that scans a run
again from every position in it (``^\\s*`` under ``re.M`` over blank lines, a lazy ``.+?``
before ``\\s*$``, a repeated class searched from inside its own run) is quadratic and
freezes the editor on such text, so each one is tried here on 20 000 characters of blanks
and repeated tokens. The patterns are collected from the modules (compiled ones) and from
the source (``re.search(r"...")`` and the like), so a new one is covered as well.
"""

from __future__ import annotations

import ast
import importlib
import re
import time
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "c64_asm"
N = 20000
LIMIT = 0.1  # seconds for one call on N characters (a linear scan takes a few ms)
FLAGS = {"M": re.M, "MULTILINE": re.M, "I": re.I, "IGNORECASE": re.I, "S": re.S, "DOTALL": re.S}
CALLS = {"compile": 1, "search": 2, "match": 2, "fullmatch": 2, "findall": 2, "finditer": 2,
         "split": 3, "sub": 4}  # fmt: skip  # the index of the flags argument


def _modules() -> list[Path]:
    """The plugin's modules and its debugger backend's (``dbg_backend/``)."""
    return sorted(PLUGIN.glob("*.py")) + sorted((PLUGIN / "dbg_backend").glob("*.py"))


def _module_name(path: Path) -> str:
    return ".".join(path.relative_to(PLUGIN.parent).with_suffix("").parts)


def _flags(node: ast.expr | None) -> int:
    if node is None:
        return 0
    if isinstance(node, ast.Attribute) and node.attr in FLAGS:
        return FLAGS[node.attr]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flags(node.left) | _flags(node.right)
    raise AssertionError(f"unknown regex flags: {ast.unparse(node)}")


def _in_source() -> dict[tuple[str, int], str]:
    """``re.<call>("literal", ...)`` in the plugin's source."""
    found: dict[tuple[str, int], str] = {}
    for path in _modules():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            func = node.func
            if not (isinstance(func.value, ast.Name) and func.value.id == "re"):
                continue
            if func.attr not in CALLS or not node.args:
                continue
            arg = node.args[0]
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                continue  # built at run time: compiled at module level, found below
            index = CALLS[func.attr]
            flags = node.args[index] if len(node.args) > index else None
            for kw in node.keywords:
                if kw.arg == "flags":
                    flags = kw.value
            where = path.relative_to(PLUGIN).as_posix()
            found[(arg.value, _flags(flags))] = f"{where}:{node.lineno}"
    return found


def _compiled() -> dict[tuple[str, int], str]:
    """The compiled patterns of the plugin's modules (also in lists, tuples and dicts)."""
    found: dict[tuple[str, int], str] = {}

    def walk(value: object, label: str) -> None:
        if isinstance(value, re.Pattern):
            if isinstance(value.pattern, str):
                found[(value.pattern, value.flags & ~re.U)] = label
        elif isinstance(value, (list, tuple)):
            for i, item in enumerate(value):
                walk(item, f"{label}[{i}]")
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{label}[{key!r}]")

    for path in _modules():
        module = importlib.import_module(_module_name(path))
        for name, value in vars(module).items():
            walk(value, f"{_module_name(path).removeprefix('c64_asm.')}.{name}")
    return found


def _patterns() -> list[tuple[str, re.Pattern[str]]]:
    seen = {**_in_source(), **_compiled()}
    return [(label, re.compile(p, f)) for (p, f), label in sorted(seen.items(), key=lambda x: x[1])]


FILLERS = ["\n", " ", "\t", " \t\n", "\r\n", "a", "a ", "a\n", "1", "[", "a[", "(", "( ", '"',
           '"\\', "\\", ".", "a.", "a .", ":", "*", "x(1) ", "a=", ",", "@", "$", "%", "0x", "lda ",
           " jmp ", "/*", " * ", "-", "+", "#"]  # fmt: skip
# the starts of the lines the patterns look for, each followed by a long run of a filler
PREFIXES = ["", "x", "x =", "* =", ".proc", ".segment ", "  .dbg line, \"", "; ** Source: ",
            ";** Processing file: ", "Error: ", "at line 1, column 2 in ", "#define X ",
            "#include <", "struct s {", "unsigned char x", "Error - File a, line 1: ",
            "a:1:2: error: ", "a(1): Error: ", "ld65: Warning: ",
            "Unresolved external 'x' referenced in:", "  a", "type=", "line\t", "lda ", "!byte ",
            "  jeq ", "_f:"]  # fmt: skip
INPUTS = [f * (N // len(f)) for f in FILLERS]
INPUTS += [p + f * (N // len(f)) for p in PREFIXES[1:] for f in (" ", "\t", "\n", "a", "x(1) ")]
INPUTS += [p + f * (N // len(f) // 2) + "x" + f * (N // len(f) // 2) + "!" for p in PREFIXES
           for f in (" ", "a", "\n")]  # fmt: skip


def test_the_patterns_are_found() -> None:
    labels = [label for label, _ in _patterns()]
    assert len(labels) > 80
    assert {"server.py", "vicemon.py", "cstep.py"} <= {p.name for p in _modules()}
    for name in ("assemblers._CA65", "assemblers._GNU", "parse.STRING", "dbgfile._FIELD"):
        assert name in labels


@pytest.mark.parametrize(("label", "pattern"), _patterns(), ids=lambda x: str(x)[:40])
def test_no_pattern_is_slow_on_pathological_text(label: str, pattern: re.Pattern[str]) -> None:
    for text in INPUTS:
        for call in ("search", "match", "finditer"):
            start = time.perf_counter()
            if call == "finditer":
                for _ in pattern.finditer(text):
                    pass
            else:
                getattr(pattern, call)(text)
            took = time.perf_counter() - start
            assert took < LIMIT, f"{label} {call} {took:.2f} s on {text[:40]!r}…"


def test_a_long_run_of_blank_lines_is_quick_to_classify() -> None:
    """The maintainer's case: 20 000 line breaks in a .s file (is it ca65's? GNU's?)."""
    from c64_asm import assemblers as asm

    for blank in ("\n" * N, " \n" * (N // 2), "\t\r\n" * (N // 3)):
        start = time.perf_counter()
        assert not asm.looks_like_ca65(blank)
        assert not asm.s_file_is_6502(blank, "auto", c_folder=True)
        assert asm.detect(blank, asm.Settings(), {}) is None
        assert time.perf_counter() - start < LIMIT
        assert asm.looks_like_ca65(blank[: N // 2] + '.segment "CODE"\n')


def test_the_rewritten_patterns_match_as_before() -> None:
    from c64_asm import assemblers as asm
    from c64_asm import cc65, cheaders, dbgfile, listing, parse

    assert parse.STRING.findall('"a\\"b" , "c"') == ['"a\\"b"', '"c"']
    assert parse.STRING.findall('"open') == ['"open']  # not closed: to the line's end
    assert parse.ASSIGN.match("  x = $10 + 1   ").groups() == ("x", "$10 + 1")  # type: ignore[union-attr]
    assert parse.ASSIGN.match(".const y\t= 5").groups() == ("y", "5")  # type: ignore[union-attr]
    assert parse.ASSIGN.match("x equ 7").groups() == ("x", "7")  # type: ignore[union-attr]
    assert parse.ASSIGN.match("x =   ") is None
    assert parse.ORIGIN.match(" * = $0801  ").group(1) == "$0801"  # type: ignore[union-attr]
    assert parse.PROC_NAME.match(".proc  main", 5).group(1) == "main"  # type: ignore[union-attr]
    assert listing._ACME_SOURCE.match("; ****** Source: a b.asm  ").group(1) == "a b.asm"  # type: ignore[union-attr]
    m = listing._TASS_SOURCE.match(";****** Processing input file: x.asm ")
    assert m is not None and m.group(1) == "x.asm"
    m = asm._KICK_AT.match("  at line 3, column 4 in my file.asm  ")
    assert m is not None and m.group("file") == "my file.asm"
    m = cc65._REF.match("    main.c(12)  ")
    assert m is not None and m.group("file") == "main.c" and m.group("line") == "12"
    assert dbgfile._fields('id=1,name="a,b",size=2') == {"id": "1", "name": "a,b", "size": "2"}
    assert cheaders._count(" buf [ 3 ][4] ") == ("buf", 12)
    assert cheaders._count("x y") is None
    first = cheaders._LAST_DECLARATOR.search("unsigned char spr_pos[8] ")
    assert first is not None and first.group(1) == "spr_pos" and first.group(2) == "[8] "
    assert asm.detect("  !byte 1\n", asm.Settings(), {}) == "acme"
    assert asm.detect("\t.pc = $801\n", asm.Settings(), {}) == "kickass"
    assert asm.detect('  .cpu "6502"\n', asm.Settings(), {}) == "64tass"
    assert asm.looks_like_ca65("main:\t.import  foo\n")
    assert asm.looks_like_ca65("        jmp :+\n")
