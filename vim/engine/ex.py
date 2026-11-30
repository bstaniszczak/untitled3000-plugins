"""Ex commands (the ``:`` command line). Pure: they work on the engine and its buffer and
return :class:`~.core.Effects` for what only the editor can do (save, close, open a file).

Ranges (``:help cmdline-ranges``): ``%`` ``.`` ``$`` ``N`` ``'a`` (any mark) ``/pat/`` ``?pat?``
with ``+N`` / ``-N`` offsets, separated by ``,`` (or ``;``: the next address counts from the
previous one). Command names may be abbreviated as in Vim (``:s``, ``:noh``, ``:sor``).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .motions import first_nonblank
from .search import PatternError, compile_pattern, replacer

if TYPE_CHECKING:
    from .core import Buffer, Effects, Engine


class ExError(Exception):
    pass


@dataclass
class ExCmd:
    name: str
    bang: bool
    arg: str
    first: int  # 0-based lines
    last: int
    has_range: bool
    count: int | None = None
    extra: dict[str, str] = field(default_factory=dict)


# (full name, shortest abbreviation)
NAMES = [
    ("substitute", "s"), ("global", "g"), ("vglobal", "v"), ("delete", "d"), ("yank", "y"),
    ("move", "m"), ("copy", "co"), ("t", "t"), ("join", "j"), ("put", "pu"), ("normal", "norm"),
    ("nohlsearch", "noh"), ("sort", "sor"), ("registers", "reg"), ("display", "di"),
    ("write", "w"), ("wall", "wa"), ("wq", "wq"), ("wqall", "wqa"), ("xit", "x"), ("xall", "xa"),
    ("exit", "exi"), ("quit", "q"), ("qall", "qa"), ("quitall", "quita"), ("edit", "e"),
    ("enew", "ene"), ("saveas", "sav"), ("bnext", "bn"), ("bprevious", "bp"), ("bNext", "bN"),
    ("buffer", "b"), ("bdelete", "bd"), ("tabnext", "tabn"), ("tabprevious", "tabp"),
    ("tabNext", "tabN"), ("tabnew", "tabnew"), ("tabclose", "tabc"), ("tabonly", "tabo"),
    ("set", "se"), ("undo", "u"), ("redo", "red"), ("help", "h"), ("retab", "ret"),
    ("left", "le"), ("right", "ri"), ("center", "ce"), ("update", "up"), ("mark", "ma"),
    ("marks", "marks"), ("delmarks", "delm"), ("jumps", "ju"), ("changes", "changes"),
    ("k", "k"),
]  # fmt: skip
SYMBOLS = {"&": "&", "&&": "&&", "<": "<", ">": ">", "!": "!", "=": "="}


def resolve_name(word: str) -> str | None:
    for full, short in NAMES:
        if full.startswith(word) and len(word) >= len(short):
            return full
    return None


def complete(prefix: str) -> list[str]:
    """Command names for <Tab> on the command line."""
    return sorted({full for full, _ in NAMES if full.startswith(prefix)})


# -- parsing ----------------------------------------------------------------------------------
_ADDR = re.compile(
    r"\s*([.$]|\d+|'[<>a-zA-Z'`.^\[\]]|/(?:\\.|[^/])*/?|\?(?:\\.|[^?])*\??)?((?:\s*[+-]\d*)*)"
)


def parse_range(eng: Engine, buf: Buffer, text: str) -> tuple[int | None, int | None, str, bool]:
    """(first, last, rest of the line, whether a range was given); lines 0-based."""
    cur = eng.cursor(buf)[0]
    last = buf.line_count() - 1
    if text.startswith("%"):
        return 0, last, text[1:], True
    addrs: list[int] = []
    pos = 0
    base = cur
    while True:
        m = _ADDR.match(text, pos)
        if m is None or (not m.group(1) and not m.group(2).strip()):
            break
        addrs.append(_address(eng, buf, m.group(1), m.group(2), base))
        pos = m.end()
        stripped = text[pos:].lstrip()
        if stripped.startswith((",", ";")):
            sep = stripped[0]
            pos = len(text) - len(stripped) + 1
            if sep == ";":
                base = addrs[-1]
            continue
        break
    if not addrs:
        return None, None, text, False
    first, final = (addrs[0], addrs[0]) if len(addrs) == 1 else (addrs[-2], addrs[-1])
    for n in (first, final):
        if n < 0 or n > last:
            raise ExError("E16: Invalid range")
    if first > final:
        first, final = final, first
    return first, final, text[pos:], True


def _address(eng: Engine, buf: Buffer, atom: str | None, offsets: str, base: int) -> int:
    last = buf.line_count() - 1
    if not atom or atom == ".":
        n = base
    elif atom == "$":
        n = last
    elif atom.isdigit():
        n = int(atom) - 1 if int(atom) > 0 else 0
    elif atom.startswith("'"):
        spot = eng.get_mark(atom[1])
        if spot is None:
            raise ExError("E20: Mark not set")
        if spot[0] != eng.buffer_key:
            raise ExError("E20: Mark not set (it is in another file)")
        n = spot[1][0]
    else:
        forward = atom[0] == "/"
        pat = atom[1:-1] if len(atom) > 1 and atom[-1] == atom[0] else atom[1:]
        n = _search_line(eng, buf, pat or (eng.last_search or ("", True))[0], base, forward)
    for sign, num in re.findall(r"([+-])(\d*)", offsets):
        delta = int(num) if num else 1
        n += delta if sign == "+" else -delta
    return n


def _search_line(eng: Engine, buf: Buffer, pat: str, base: int, forward: bool) -> int:
    rx = eng.compile(pat)
    count = buf.line_count()
    order = range(base + 1, base + 1 + count) if forward else range(base - 1, base - 1 - count, -1)
    for i in order:
        line = i % count
        if rx.search(buf.line(line)):
            eng.last_search = (pat, forward)
            return line
    raise ExError(f"E486: Pattern not found: {pat}")


def parse(eng: Engine, buf: Buffer, text: str) -> ExCmd:
    text = text.lstrip(": \t")
    first, last, rest, has_range = parse_range(eng, buf, text)
    rest = rest.lstrip()
    cur = eng.cursor(buf)[0]
    if first is None or last is None:
        first = last = cur
    m = re.match(r"([A-Za-z]+|&&|[&<>!=~]+)(!?)\s*(.*)", rest, re.S)
    if not m:
        if rest.strip():
            raise ExError(f"E492: Not an editor command: {rest.strip()}")
        return ExCmd("goto", False, "", first, last, has_range)
    word, bang, arg = m.group(1), m.group(2) == "!", m.group(3)
    if word[0] in "<>":
        if set(word) != {word[0]}:
            raise ExError(f"E492: Not an editor command: {rest}")
        return ExCmd(word[0], False, arg, first, last, has_range, extra={"n": str(len(word))})
    if word in SYMBOLS:
        name = SYMBOLS[word]
    elif re.fullmatch(r"[a-z_]+\.[a-z_]+", rest.split()[0] if rest.split() else ""):
        cid = rest.split()[0]
        return ExCmd(
            "editor_command",
            False,
            rest[len(cid) :].strip(),
            first,
            last,
            has_range,
            extra={"id": cid},
        )
    else:
        # :s/x/y/ and :g/x/ — the delimiter follows the name directly
        sm = re.match(r"(s|substitute|g|global|v|vglobal)([^A-Za-z0-9\s\\\"|])(.*)", rest, re.S)
        if sm:
            name = resolve_name(sm.group(1)) or sm.group(1)
            return ExCmd(name, False, sm.group(2) + sm.group(3), first, last, has_range)
        sm = re.match(r"(g|global)!(.*)", rest, re.S)
        if sm:
            return ExCmd("vglobal", False, sm.group(2), first, last, has_range)
        resolved = resolve_name(word)
        if resolved is None and len(word) == 2 and word[0] == "k":  # :ka
            return ExCmd("k", False, word[1], first, last, has_range)
        if resolved is None:
            raise ExError(f"E492: Not an editor command: {word}")
        name = resolved
    count = None
    cm = re.match(r"(?:([\"a-zA-Z0-9_\-])\s+)?(\d+)\s*$", arg)
    if name in ("delete", "yank", "join", "<", ">") and cm:
        count = int(cm.group(2))
        arg = cm.group(1) or ""
    return ExCmd(
        name, bang, arg.strip() if name not in ("normal",) else arg, first, last, has_range, count
    )


# -- running ----------------------------------------------------------------------------------
def run(eng: Engine, buf: Buffer, text: str) -> Effects:
    from .core import Effects

    if text.strip() in ("", ":"):
        return Effects()
    try:
        cmd = parse(eng, buf, text)
        handler = HANDLERS.get(cmd.name)
        if handler is None:
            return Effects(message=f":{cmd.name} is not supported yet")
        return handler(eng, buf, cmd)
    except (ExError, PatternError) as e:
        return Effects(message=str(e))


def _counted(cmd: ExCmd, buf: Buffer) -> tuple[int, int]:
    """``:d 3`` / ``:y a 3``: a count starts at the range's last line."""
    if cmd.count:
        first = cmd.last
        return first, min(first + cmd.count - 1, buf.line_count() - 1)
    return cmd.first, cmd.last


def _goto(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    line = cmd.last
    cur = eng.cursor(buf)
    if line != cur[0]:
        eng.push_jump(cur)
    eng.goto(buf, (line, first_nonblank(buf.line(line))))
    return Effects()


def _delete_yank(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    first, last = _counted(cmd, buf)
    reg = cmd.arg[:1] or None
    span = eng.line_range(buf, first, last)
    return eng.apply_op("d" if cmd.name == "delete" else "y", reg, span, buf, 1)


def _shift(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    first, last = _counted(cmd, buf)
    span = eng.line_range(buf, first, last)
    return eng.apply_op(cmd.name, None, span, buf, int(cmd.extra.get("n", "1")))


def _join(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Cmd, Effects

    first, last = _counted(cmd, buf) if cmd.count else (cmd.first, cmd.last)
    if not cmd.has_range and not cmd.count:
        last = first + 1
    n = max(last - first + 1, 2)
    eng.goto(buf, (first, 0))
    eng.run_action(Cmd(action="gJ" if cmd.bang else "J", count=n), buf)
    return Effects()


def _put(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    reg = eng.registers.get(cmd.arg[:1] or None)
    if not reg.text:
        return Effects(message="E353: Nothing in register")
    text = reg.text if reg.linewise else reg.text + buf.eol()
    line = cmd.last
    eol = buf.eol()
    if cmd.bang:
        at = buf.line_start(line)
        buf.replace(at, at, text)
        target = line
    elif line + 1 < buf.line_count():
        at = buf.line_start(line + 1)
        buf.replace(at, at, text)
        target = line + 1
    else:
        at = buf.line_start(line) + len(buf.line(line))
        buf.replace(at, at, eol + text[: -len(eol)] if text.endswith(eol) else eol + text)
        target = line + 1
    eng.goto(buf, (target, first_nonblank(buf.line(target))))
    return Effects()


def _move_copy(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    dest_text = cmd.arg.strip()
    if not dest_text:
        raise ExError("E14: Invalid address")
    if dest_text == "0":
        dest = -1
    else:
        d, _, rest, _ = parse_range(eng, buf, dest_text)
        if d is None or rest.strip():
            raise ExError("E14: Invalid address")
        dest = d
    first, last = cmd.first, cmd.last
    eol = buf.eol()
    lines = [buf.line(i) for i in range(first, last + 1)]
    if cmd.name == "move":
        if first <= dest < last:
            raise ExError("E134: Cannot move a range of lines into itself")
        if dest == last or dest == first - 1:
            return Effects()
    block = eol.join(lines)
    # insert after dest, then (move) delete the original, keeping offsets right
    if cmd.name == "move" and dest > last:
        _insert_after(buf, dest, block)
        _delete_lines(buf, first, last)
        target = dest
    else:
        if cmd.name == "move":
            _delete_lines(buf, first, last)
        _insert_after(buf, dest, block)
        target = dest + len(lines)
    target = max(0, min(target, buf.line_count() - 1))
    eng.goto(buf, (target, first_nonblank(buf.line(target))))
    return Effects()


def _insert_after(buf: Buffer, dest: int, block: str) -> None:
    eol = buf.eol()
    if dest < 0:
        buf.replace(0, 0, block + eol)
    elif dest + 1 < buf.line_count():
        at = buf.line_start(dest + 1)
        buf.replace(at, at, block + eol)
    else:
        at = buf.line_start(dest) + len(buf.line(dest))
        buf.replace(at, at, eol + block)


def _delete_lines(buf: Buffer, first: int, last: int) -> None:
    if last + 1 < buf.line_count():
        buf.replace(buf.line_start(first), buf.line_start(last + 1), "")
    elif first > 0:
        a = buf.line_start(first - 1) + len(buf.line(first - 1))
        buf.replace(a, buf.length(), "")
    else:
        buf.replace(0, buf.length(), "")


def _split_pattern(arg: str) -> tuple[str, str | None, str]:
    """``/pat/rep/flags`` with any delimiter → (pat, rep or None, flags)."""
    if not arg:
        return "", None, ""
    delim = arg[0]
    parts: list[str] = []
    cur = ""
    i = 1
    while i < len(arg):
        ch = arg[i]
        if ch == "\\" and i + 1 < len(arg):
            cur += arg[i : i + 2] if arg[i + 1] != delim else delim
            i += 2
            continue
        if ch == delim and len(parts) < 2:
            parts.append(cur)
            cur = ""
            i += 1
            continue
        cur += ch
        i += 1
    parts.append(cur)
    pat = parts[0]
    rep = parts[1] if len(parts) > 1 else None
    flags = parts[2] if len(parts) > 2 else ""
    return pat, rep, flags


def _substitute(eng: Engine, buf: Buffer, cmd: ExCmd, *, again: str | None = None) -> Effects:
    from .core import Effects

    if again is not None:  # :& / :&&
        if eng.last_substitute is None:
            raise ExError("E35: No previous regular expression")
        pat, rep, old_flags = eng.last_substitute
        flags = (old_flags if again == "&&" else "") + cmd.arg.strip()
    else:
        pat, rep_opt, flags = _split_pattern(cmd.arg)
        if not pat:
            if eng.last_search is None:
                raise ExError("E35: No previous regular expression")
            pat = eng.last_search[0]
        rep = rep_opt if rep_opt is not None else ""
        if rep == "~" and eng.last_substitute is not None:
            rep = eng.last_substitute[1]
        eng.last_substitute = (pat, rep, flags)
    count_flag = re.search(r"\s+(\d+)$", flags)
    first, last = cmd.first, cmd.last
    if count_flag:
        first = last
        last = min(first + int(count_flag.group(1)) - 1, buf.line_count() - 1)
        flags = flags[: count_flag.start()]
    if "c" in flags:
        return Effects(message=":s with the c (confirm) flag is not supported yet")
    ignorecase = eng.options["ignorecase"]
    if "i" in flags:
        ignorecase = True
    if "I" in flags:
        ignorecase = False
    rx = compile_pattern(pat, ignorecase=ignorecase, smartcase=eng.options["smartcase"]).regex
    eng.last_search = (pat, True)
    eng.hl_on = True
    eol = buf.eol()
    fn = replacer(rep, eol)
    limit = 0 if "g" in flags else 1
    total = 0
    changed_lines = 0
    last_changed = None
    new_lines: list[str] = []
    for line_no in range(first, last + 1):
        text = buf.line(line_no)
        new, n = rx.subn(fn, text, count=limit)
        if n:
            total += n
            changed_lines += 1
            last_changed = line_no
        new_lines.append(new)
    if total == 0:
        if "e" in flags:
            return Effects()
        raise ExError(f"E486: Pattern not found: {pat}")
    if "n" in flags:
        matches = f"{total} match{'es' if total != 1 else ''}"
        lines_word = f"{changed_lines} line{'s' if changed_lines != 1 else ''}"
        return Effects(message=f"{matches} on {lines_word}")
    a = buf.line_start(first)
    b = buf.line_start(last) + len(buf.line(last))
    buf.replace(a, b, eol.join(new_lines))
    idx = (last_changed if last_changed is not None else first) - first
    # the last line of the last substitution (a \r in the replacement adds lines)
    target = first + idx + sum(x.count(eol) for x in new_lines[: idx + 1])
    target = min(target, buf.line_count() - 1)
    eng.goto(buf, (target, first_nonblank(buf.line(target))))
    msg = None
    if total > 1:
        msg = f"{total} substitutions on {changed_lines} line{'s' if changed_lines != 1 else ''}"
    return Effects(message=msg)


def _global(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    invert = cmd.name == "vglobal"
    pat, sub = _split_one(cmd.arg)
    if not pat:
        if eng.last_search is None:
            raise ExError("E35: No previous regular expression")
        pat = eng.last_search[0]
    sub = sub.strip()
    rx = eng.compile(pat)
    eng.last_search = (pat, True)
    first, last = (cmd.first, cmd.last) if cmd.has_range else (0, buf.line_count() - 1)
    targets = [i for i in range(first, last + 1) if bool(rx.search(buf.line(i))) != invert]
    if not targets:
        return Effects(message=f"Pattern not found: {pat}")
    sub = sub or "p"
    eff = Effects()
    if re.match(r"m(ove)?\b|m\d|m\$|m0", sub):
        # :g/x/m0 and friends: top-down, adjusting the lines still to come
        pending = list(targets)
        while pending:
            line = pending.pop(0)
            eng.goto(buf, (line, 0))
            dest_m = re.match(r"m(?:ove)?\s*(\S+)", sub)
            eff = run(eng, buf, sub)
            if eff.message and eff.message.startswith("E"):
                return eff
            dest = -1 if dest_m and dest_m.group(1) == "0" else eng.cursor(buf)[0] - 1
            pending = [t - 1 if line < t <= dest else t for t in pending]
        return Effects()
    if sub == "p" or sub.startswith("p"):
        lines = "\n".join(f"{i + 1:>5}  {buf.line(i)}" for i in targets)
        return Effects(show_text=("Vim :global", lines + "\n"))
    for line in reversed(targets):  # bottom-up: earlier line numbers stay valid
        if line >= buf.line_count():
            continue
        eng.goto(buf, (line, 0))
        eff = run(eng, buf, sub)
        if eff.message and eff.message.startswith("E"):
            return eff
    return Effects()


def _split_one(arg: str) -> tuple[str, str]:
    """``/pat/command`` → (pat, command): only the first pattern is delimited."""
    if not arg:
        return "", ""
    delim = arg[0]
    i = 1
    pat = ""
    while i < len(arg):
        ch = arg[i]
        if ch == "\\" and i + 1 < len(arg):
            pat += arg[i : i + 2] if arg[i + 1] != delim else delim
            i += 2
            continue
        if ch == delim:
            return pat, arg[i + 1 :]
        pat += ch
        i += 1
    return pat, ""


def _normal(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    keys = split_keys(cmd.arg)
    lines = range(cmd.first, cmd.last + 1) if cmd.has_range else [eng.cursor(buf)[0]]
    for line in lines:  # top-down, like Vim
        if line >= buf.line_count():
            break
        if cmd.has_range:
            eng.goto(buf, (line, 0))
        eng.type_keys(keys, buf)
    return Effects()


def split_keys(text: str) -> list[str]:
    """``dw<Esc>A;`` → ``["d", "w", "<Esc>", "A", ";"]``."""
    return re.findall(r"<[A-Za-z][A-Za-z0-9-]*>|.", text, re.S)


def _sort(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    first, last = (cmd.first, cmd.last) if cmd.has_range else (0, buf.line_count() - 1)
    flags = cmd.arg
    lines = [buf.line(i) for i in range(first, last + 1)]

    def key(s: str) -> tuple[bool, int, str]:
        if "n" in flags:
            m = re.search(r"-?\d+", s)
            return (m is not None, int(m.group()) if m else 0, "")
        return (False, 0, s.lower() if "i" in flags else s)

    out = sorted(lines, key=key, reverse=cmd.bang)
    if "u" in flags:
        seen: set[tuple[bool, int, str]] = set()
        uniq = []
        for s in out:
            k = key(s)
            if k not in seen:
                seen.add(k)
                uniq.append(s)
        out = uniq
    a = buf.line_start(first)
    b = buf.line_start(last) + len(buf.line(last))
    buf.replace(a, b, buf.eol().join(out))
    eng.goto(buf, (first, 0))
    return Effects()


def _set(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    aliases = {"ic": "ignorecase", "scs": "smartcase", "hls": "hlsearch", "is": "incsearch",
               "ws": "wrapscan", "tw": "textwidth"}  # fmt: skip
    msgs = []
    for word in cmd.arg.split():
        if "=" in word:  # a number option: tw=72
            name, _, raw = word.partition("=")
            name = aliases.get(name, name)
            if not isinstance(eng.options.get(name), int) or isinstance(eng.options[name], bool):
                raise ExError(f"E518: Unknown option: {word}")
            if not raw.isdigit():
                raise ExError(f"E521: Number required after =: {word}")
            eng.options[name] = int(raw)
            continue
        if aliases.get(word.rstrip("?"), word.rstrip("?")) == "textwidth":
            msgs.append(f"  textwidth={eng.options['textwidth']}")
            continue
        query = word.endswith("?")
        toggle = word.endswith("!")
        name = word.rstrip("?!")
        value = True
        if name.startswith("no") and (name[2:] in aliases or name[2:] in eng.options):
            name, value = name[2:], False
        name = aliases.get(name, name)
        if name not in eng.options:
            raise ExError(f"E518: Unknown option: {word}")
        if query:
            msgs.append(("  " if eng.options[name] else "no") + name)
            continue
        eng.options[name] = (not eng.options[name]) if toggle else value
    eff = Effects(message=" ".join(msgs) if msgs else None)
    if not eng.options["hlsearch"]:
        eff.highlight = []
    return eff


def _registers(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    rows = ["Type Name Content"]
    order = ['"', "0", *"123456789", "-", *"abcdefghijklmnopqrstuvwxyz"]
    for name in order:
        reg = eng.registers.regs.get(name)
        if reg and reg.text:
            shown = reg.text.replace("\r", "").replace("\n", "^J")
            rows.append(f'  {"l" if reg.linewise else "c"}  "{name}   {shown[:200]}')
    return Effects(show_text=("Vim registers", "\n".join(rows) + "\n"))


def _mark(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    """``:mark a`` / ``:k a`` / ``:ka``: the mark on the range's last line, column 0."""
    from .core import Effects

    name = cmd.arg.strip()
    if len(name) != 1:
        return Effects(
            message="E471: Argument required" if not name else "E488: Trailing characters"
        )
    return eng.set_mark(name, (cmd.last, 0))


def _marks(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    wanted = set(cmd.arg.replace(" ", ""))
    rows = ["mark line  col file/text"]
    names = ["'", *"abcdefghijklmnopqrstuvwxyz", *"ABCDEFGHIJKLMNOPQRSTUVWXYZ", *'".^[]<>']
    for name in names:
        if wanted and name not in wanted:
            continue
        spot = eng.get_mark(name)
        if spot is None:
            continue
        key, (line, col) = spot
        if key == eng.buffer_key:
            where = buf.line(line).strip() if line < buf.line_count() else ""
        else:
            where = key
        rows.append(f" {name} {line + 1:>6} {col:>4} {where[:120]}")
    if len(rows) == 1:
        return Effects(message="E283: No marks matching" if wanted else "E283: No marks set")
    return Effects(show_text=("Vim marks", "\n".join(rows) + "\n"))


def _delmarks(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    """``:delm a b``, ``:delm a-d``, ``:delm!`` (every a-z of this buffer)."""
    from .core import Effects

    if cmd.bang:
        for name in "abcdefghijklmnopqrstuvwxyz":
            eng.marks.local.pop(name, None)
        return Effects()
    arg = cmd.arg.replace(" ", "")
    if not arg:
        return Effects(message="E471: Argument required")
    names: list[str] = []
    for m in re.finditer(r"(\w)-(\w)|(.)", arg):
        if m.group(1):
            names += [chr(c) for c in range(ord(m.group(1)), ord(m.group(2)) + 1)]
        else:
            names.append(m.group(3))
    for name in names:
        if name.isupper():
            eng.shared.global_marks.pop(name, None)
        else:
            eng.marks.local.pop("'" if name == "`" else name, None)
    return Effects()


def _jumps(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    jl = eng.shared.jumps
    rows = [" jump line  col file/text"]
    for i, (key, (line, col)) in enumerate(jl.spots):
        here = key == eng.buffer_key and line < buf.line_count()
        text = buf.line(line).strip() if here else key
        rows.append(f"{'>' if i == jl.index else ' '}{abs(jl.index - i):>4} {line + 1:>5} "
                    f"{col:>4} {text[:120]}")  # fmt: skip
    if jl.index >= len(jl.spots):
        rows.append(">")
    return Effects(show_text=("Vim jumps", "\n".join(rows) + "\n"))


def _changes(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    m = eng.marks
    rows = ["change line  col text"]
    for i, (line, col) in enumerate(m.changes):
        text = buf.line(line).strip() if line < buf.line_count() else ""
        rows.append(f"{'>' if i == m.change_index else ' '}{abs(m.change_index - i):>5} "
                    f"{line + 1:>5} {col:>4} {text[:120]}")  # fmt: skip
    if m.change_index >= len(m.changes):
        rows.append(">")
    return Effects(show_text=("Vim changes", "\n".join(rows) + "\n"))


def _simple(
    *commands: str, message: str | None = None
) -> Callable[[Engine, Buffer, ExCmd], Effects]:
    def handler(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
        from .core import Effects

        return Effects(commands=list(commands), message=message)

    return handler


def _write(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    if cmd.arg:
        return Effects(message="writing to another file: use :saveas")
    return Effects(commands=["file.save"])


def _quit(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    msg = "the editor asks about unsaved changes (:q! cannot skip that yet)" if cmd.bang else None
    return Effects(commands=["file.close"], message=msg)


def _edit(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    if not cmd.arg:
        return Effects(
            message=":e! (reload) is not supported yet" if cmd.bang else "E32: No file name"
        )
    return Effects(open_path=cmd.arg)


def _buffer(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    if cmd.arg.isdigit():
        return Effects(commands=[f"view.select_tab:{int(cmd.arg) - 1}"])
    return Effects(message=":b with a name is not supported yet (use :b N)")


def _tabnext(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    if cmd.arg.isdigit():
        return Effects(commands=[f"view.select_tab:{int(cmd.arg) - 1}"])
    return Effects(commands=["view.next_tab"])


def _editor_command(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    return Effects(commands=[cmd.extra["id"]])


def _nohlsearch(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    eng.hl_on = False
    return Effects(highlight=[])


def _undo(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    return Effects(commands=["editor.undo" if cmd.name == "undo" else "editor.redo"])


def _align(eng: Engine, buf: Buffer, cmd: ExCmd) -> Effects:
    from .core import Effects

    width = int(cmd.arg) if cmd.arg.isdigit() else (0 if cmd.name == "left" else 80)
    for line in range(cmd.first, cmd.last + 1):
        text = buf.line(line).strip()
        if cmd.name == "left":
            new = " " * width + text
        elif cmd.name == "right":
            new = text.rjust(width)
        else:
            new = (" " * max((width - len(text)) // 2, 0) + text) if text else ""
        start = buf.line_start(line)
        buf.replace(start, start + len(buf.line(line)), new)
    eng.goto(buf, (cmd.last, first_nonblank(buf.line(cmd.last))))
    return Effects()


HANDLERS: dict[str, Callable[[Engine, Buffer, ExCmd], Effects]] = {
    "goto": _goto,
    "mark": _mark,
    "k": _mark,
    "marks": _marks,
    "delmarks": _delmarks,
    "jumps": _jumps,
    "changes": _changes,
    "substitute": _substitute,
    "&": lambda e, b, c: _substitute(e, b, c, again="&"),
    "&&": lambda e, b, c: _substitute(e, b, c, again="&&"),
    "global": _global,
    "vglobal": _global,
    "delete": _delete_yank,
    "yank": _delete_yank,
    "<": _shift,
    ">": _shift,
    "join": _join,
    "put": _put,
    "move": _move_copy,
    "copy": _move_copy,
    "t": _move_copy,
    "normal": _normal,
    "nohlsearch": _nohlsearch,
    "sort": _sort,
    "set": _set,
    "registers": _registers,
    "display": _registers,
    "write": _write,
    "update": _write,
    "wall": _simple("file.save_all"),
    "wq": _simple("file.save", "file.close"),
    "xit": _simple("file.save", "file.close"),
    "exit": _simple("file.save", "file.close"),
    "wqall": _simple("file.save_all", "file.close_all"),
    "xall": _simple("file.save_all", "file.close_all"),
    "quit": _quit,
    "qall": _simple("file.close_all"),
    "quitall": _simple("file.close_all"),
    "edit": _edit,
    "enew": _simple("file.new"),
    "tabnew": _simple("file.new"),
    "saveas": _simple("file.save_as"),
    "bnext": _simple("view.next_tab"),
    "bprevious": _simple("view.prev_tab"),
    "bNext": _simple("view.prev_tab"),
    "buffer": _buffer,
    "bdelete": _simple("file.close"),
    "tabnext": _tabnext,
    "tabprevious": _simple("view.prev_tab"),
    "tabNext": _simple("view.prev_tab"),
    "tabclose": _simple("file.close"),
    "tabonly": _simple("tab.close_others"),
    "undo": _undo,
    "redo": _undo,
    "help": _simple("help.open_docs"),
    "left": _align,
    "right": _align,
    "center": _align,
    "editor_command": _editor_command,
}
