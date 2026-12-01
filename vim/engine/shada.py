"""What Vim remembers between sessions (``:help shada``, ``viminfo``): the registers, the
command-line and search histories, the last search and substitute, and the file marks
``A``-``Z``. Only plain JSON data comes in or goes out; the glue keeps it in the plugin's
storage.

The limits follow Vim's defaults: a register over :data:`MAX_REGISTER` characters is not
kept (``s10``), the histories keep their last :data:`MAX_HISTORY` entries. Marks of
untitled tabs (no path) and the clipboard registers are never kept. Anything malformed in
stored data is skipped, so an old or damaged store never stops the plugin.
"""

from __future__ import annotations

from typing import Any

from .core import Register, Shared

VERSION = 1
MAX_REGISTER = 10_000  # characters
MAX_HISTORY = 100
KEPT_REGISTERS = '"0123456789-abcdefghijklmnopqrstuvwxyz'


def dump(shared: Shared) -> dict[str, Any]:
    """The state to keep, as JSON data."""
    regs: dict[str, list[Any]] = {}
    for name in KEPT_REGISTERS:
        reg = shared.registers.regs.get(name)
        if reg is not None and reg.text and len(reg.text) <= MAX_REGISTER:
            regs[name] = [reg.text, reg.linewise, reg.block]
    marks = {
        name: [key, line, col]
        for name, (key, (line, col)) in shared.global_marks.items()
        if not key.startswith("#")  # an untitled tab is gone after a restart
    }
    out: dict[str, Any] = {
        "version": VERSION,
        "registers": regs,
        "ex_history": shared.ex_history[-MAX_HISTORY:],
        "search_history": shared.search_history[-MAX_HISTORY:],
        "marks": marks,
    }
    if shared.last_search is not None:
        out["last_search"] = list(shared.last_search)
    if shared.last_substitute is not None:
        out["last_substitute"] = list(shared.last_substitute)
    return out


def load(shared: Shared, data: Any) -> None:
    """Restore what :func:`dump` kept. What this session already has (a register yanked or
    a mark set before the store was read) stays."""
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return
    regs = data.get("registers")
    if isinstance(regs, dict):
        for name, value in regs.items():
            if (
                name in KEPT_REGISTERS
                and name not in shared.registers.regs
                and isinstance(value, list)
                and len(value) == 3
                and isinstance(value[0], str)
                and isinstance(value[1], bool)
                and isinstance(value[2], bool)
            ):
                shared.registers.regs[name] = Register(value[0], value[1], value[2])
    for attr in ("ex_history", "search_history"):
        stored = data.get(attr)
        if isinstance(stored, list):
            have: list[str] = getattr(shared, attr)
            old = [e for e in stored if isinstance(e, str) and e and e not in have]
            have[:0] = old
            del have[:-MAX_HISTORY]
    marks = data.get("marks")
    if isinstance(marks, dict):
        for name, value in marks.items():
            if (
                isinstance(name, str)
                and len(name) == 1
                and "A" <= name <= "Z"
                and name not in shared.global_marks
                and isinstance(value, list)
                and len(value) == 3
                and isinstance(value[0], str)
                and value[0]
                and _ints(value[1:])
            ):
                shared.global_marks[name] = (value[0], (value[1], value[2]))
    search = data.get("last_search")
    if (
        shared.last_search is None
        and isinstance(search, list)
        and len(search) == 2
        and isinstance(search[0], str)
        and isinstance(search[1], bool)
    ):
        shared.last_search = (search[0], search[1])
    sub = data.get("last_substitute")
    if (
        shared.last_substitute is None
        and isinstance(sub, list)
        and len(sub) == 3
        and all(isinstance(v, str) for v in sub)
    ):
        shared.last_substitute = (sub[0], sub[1], sub[2])


def _ints(values: list[Any]) -> bool:
    return all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in values)
