"""Stepping by C lines (cc65 programs): over, into and out, on top of single 6502 steps.

The line table comes from ld65's debug file (``DebugInfo.line_table`` on the editor side):
the address ranges of every C line, the first address of each range (a *line start*) and
the C functions. A step runs instructions one at a time — a ``JSR`` as one step that runs
the whole subroutine (VICE's "next"), except a step *into* a C function — until:

* **over**: the program is at a line start of another line (or back at the start it began
  on after running something: a loop of one line goes round once), with the 6502 stack
  pointer no deeper than at the start (cc65 keeps parameters and locals on its own
  software stack, so the hardware stack holds only return addresses: at the lines of one
  call of a function it is always the same); or the function returned (the stack pointer
  is higher) into a C line;
* **into**: as over, but a ``JSR`` to a C function is followed, so the next line may be in
  the called function; library code (no C lines) is run through;
* **out**: the current function returned into a C line (the stack pointer is higher than at
  the start).

A user breakpoint reached on the way stops the step. Each single step is a round trip to
VICE; after :data:`MAX_STEPS` of them (a long loop in one line, waiting for a key) the
caller sets temporary breakpoints on the line starts and lets the program run (see
``server``), and a subroutine that does not return within the wait does the same.

Python 3.10+, standard library only (the backend runs in the plugin's environment).
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Any, Protocol

MAX_STEPS = 3000
JSR = 0x20
MODES = ("over", "into", "out")


class Machine(Protocol):
    def regs(self) -> tuple[int, int]:
        """PC and SP."""
        ...

    def read(self, address: int, length: int) -> bytes: ...

    def advance(self, over: bool) -> bool:
        """One instruction (``over``: a JSR runs to its return). False: the CPU did not stop
        again in time (a subroutine that does not return yet) and is still running."""
        ...


class Lines:
    """The line table: which C line holds an address, the line starts, the functions."""

    def __init__(self, table: dict[str, Any]) -> None:
        ranges = [(int(a), int(b), int(n)) for a, b, n in table.get("ranges", [])]
        self.starts: set[int] = {int(a) for a in table.get("starts", [])}
        self.functions = sorted((int(a), int(b)) for a, b in table.get("functions", []))
        self._fstarts = [a for a, _ in self.functions]
        self.line_ranges: dict[int, list[tuple[int, int]]] = {}
        best: dict[int, tuple[int, int]] = {}  # address -> (size, line)
        for a, b, n in ranges:
            self.line_ranges.setdefault(n, []).append((a, b))
            for addr in range(max(a, 0), min(b, 0x10000)):
                if addr not in best or b - a < best[addr][0]:
                    best[addr] = (b - a, n)
        self._line = {addr: n for addr, (_, n) in best.items()}

    def __bool__(self) -> bool:
        return bool(self._line)

    def line_at(self, address: int) -> int | None:
        return self._line.get(address)

    def function_at(self, address: int) -> tuple[int, int] | None:
        i = bisect.bisect_right(self._fstarts, address) - 1
        if i >= 0 and self.functions[i][0] <= address < self.functions[i][1]:
            return self.functions[i]
        return None

    def checkpoints(self, mode: str, pc: int) -> list[int]:
        """The temporary breakpoints for letting the program run instead: every line start,
        for ``out`` those outside the current function."""
        if mode == "out":
            here = self.function_at(pc)
            if here is not None:
                return sorted(a for a in self.starts if not here[0] <= a < here[1])
        return sorted(self.starts)


@dataclass(frozen=True)
class Result:
    """``stopped`` at ``pc`` (a line, a breakpoint), or ``running``: the step needs the
    program to run (``steps`` ran out, or a subroutine did not return in time)."""

    kind: str
    pc: int
    steps: int


def step(
    machine: Machine,
    lines: Lines,
    mode: str,
    breakpoints: set[int] | frozenset[int] = frozenset(),
    max_steps: int = MAX_STEPS,
) -> Result:
    if mode not in MODES:
        raise ValueError(f"unknown step: {mode}")
    pc, sp = machine.regs()
    start_pc, s0 = pc, sp
    current = lines.line_at(pc)
    moved = False  # VICE answers the first step from a breakpoint's address in place
    for n in range(1, max_steps + 1):
        over = True
        if mode == "into":
            code = machine.read(pc, 3)
            if len(code) == 3 and code[0] == JSR:
                over = lines.function_at(code[1] | code[2] << 8) is None
        if not machine.advance(over):
            return Result("running", pc, n)
        pc, sp = machine.regs()
        moved = moved or pc != start_pc
        if pc in breakpoints and pc != start_pc:
            return Result("stopped", pc, n)
        line = lines.line_at(pc)
        if mode == "out" or (mode == "over" and sp > s0):
            if sp > s0 and line is not None:
                return Result("stopped", pc, n)
            continue
        if mode == "over" and sp < s0:
            continue  # in an interrupt (or a deeper call): not this function's lines
        if pc in lines.starts and (line != current or (pc == start_pc and moved)):
            return Result("stopped", pc, n)
    return Result("running", pc, max_steps)
