"""Stepping by C lines on a fake 6502 (JSR / RTS / JMP and plain instructions with a
hardware stack), and the backend's ``c_step`` on a fake VICE connection: quiet while it
steps, one stop at the end, temporary breakpoints when the program has to run."""

from __future__ import annotations

import struct
from typing import Any

import pytest

from c64_asm.dbg_backend import cstep, server
from c64_asm.dbg_backend import vicemon as vm

from .test_real_vice import FakeServer

# f() at $0100: line 0 a plain instruction, line 1 calls the library at $0500, line 2 RTS.
# main() at $0200: line 3 two instructions, line 4 calls f, line 5, line 6 a one-line loop
# (two instructions, the second jumps back), line 7 calls a routine that never returns.
PROGRAM: dict[int, tuple[Any, ...]] = {
    0x100: ("op", 3), 0x103: ("jsr", 0x500), 0x106: ("rts",),
    0x200: ("op", 1), 0x201: ("op", 2), 0x203: ("jsr", 0x100), 0x206: ("op", 3),
    0x209: ("op", 1), 0x20A: ("jmp", 0x209), 0x20D: ("jsr", 0x600),
    0x500: ("op", 2), 0x502: ("op", 2), 0x504: ("rts",),
    0x600: ("jmp", 0x600),
}  # fmt: skip
TABLE = {
    "ranges": [
        [0x100, 0x103, 0], [0x103, 0x106, 1], [0x106, 0x107, 2],
        [0x200, 0x203, 3], [0x203, 0x206, 4], [0x206, 0x209, 5], [0x209, 0x20D, 6],
        [0x20D, 0x210, 7],
    ],
    "starts": [0x100, 0x103, 0x106, 0x200, 0x203, 0x206, 0x209, 0x20D],
    "functions": [[0x100, 0x107], [0x200, 0x210]],
}  # fmt: skip


class Fake:
    """A 6502 with only what stepping looks at. ``hold``: the first step stays in place
    (VICE on a breakpoint's address)."""

    def __init__(self, pc: int, sp: int = 0xF0, *, stack: list[int] | None = None,
                 hold: bool = False, breakpoints: set[int] | None = None) -> None:  # fmt: skip
        self.pc, self.sp = pc, sp
        self.stack = list(stack or [])
        self.hold = hold
        self.breakpoints = breakpoints or set()
        self.advances = 0

    def regs(self) -> tuple[int, int]:
        return self.pc, self.sp

    def read(self, address: int, length: int) -> bytes:
        op = PROGRAM.get(address, ("op", 1))
        if op[0] == "jsr":
            return bytes([0x20, op[1] & 0xFF, op[1] >> 8])[:length]
        return bytes([0xEA] * length)

    def one(self) -> None:
        op = PROGRAM[self.pc]
        if op[0] == "op":
            self.pc += op[1]
        elif op[0] == "jsr":
            self.stack.append(self.pc + 3)
            self.sp -= 2
            self.pc = op[1]
        elif op[0] == "rts":
            self.pc = self.stack.pop()
            self.sp += 2
        else:
            self.pc = op[1]

    def advance(self, over: bool) -> bool:
        self.advances += 1
        if self.hold:
            self.hold = False
            return True
        if over and PROGRAM[self.pc][0] == "jsr":
            depth = len(self.stack)
            self.one()
            for _ in range(1000):  # VICE's "next": until the JSR returns, or a breakpoint
                if len(self.stack) <= depth or self.pc in self.breakpoints:
                    return True
                self.one()
            return False  # still running
        self.one()
        return True


LINES = cstep.Lines(TABLE)


def step(fake: Fake, mode: str, **kw: Any) -> cstep.Result:
    return cstep.step(fake, LINES, mode, **kw)


def test_over_runs_a_call() -> None:
    fake = Fake(0x203)
    assert step(fake, "over") == cstep.Result("stopped", 0x206, 1)
    fake = Fake(0x200)  # a line of two instructions
    assert step(fake, "over") == cstep.Result("stopped", 0x203, 2)


def test_into_follows_a_call_to_c_but_not_the_library() -> None:
    fake = Fake(0x203)
    assert step(fake, "into").pc == 0x100 and fake.sp == 0xEE
    assert step(fake, "into").pc == 0x103
    assert step(fake, "into").pc == 0x106  # the library call ran as one step
    r = step(fake, "into")  # the RTS: back in main, the next line start
    assert r.pc == 0x206 and fake.sp == 0xF0


def test_out_returns_to_the_caller() -> None:
    fake = Fake(0x103, 0xEE, stack=[0x206])
    r = step(fake, "out")
    assert r == cstep.Result("stopped", 0x206, 2) and fake.sp == 0xF0
    fake = Fake(0x106, 0xEE, stack=[0x206])  # over on the last line leaves the function
    assert step(fake, "over").pc == 0x206


def test_a_breakpoint_on_the_way_stops_the_step() -> None:
    fake = Fake(0x203, breakpoints={0x103})
    assert step(fake, "over", breakpoints={0x103}).pc == 0x103


def test_a_one_line_loop_goes_round_once() -> None:
    fake = Fake(0x209)
    assert step(fake, "over") == cstep.Result("stopped", 0x209, 2)


def test_the_first_step_from_a_breakpoint_may_stay_in_place() -> None:
    fake = Fake(0x203, hold=True)
    assert step(fake, "over") == cstep.Result("stopped", 0x206, 2)


def test_a_call_that_does_not_return_means_running() -> None:
    fake = Fake(0x20D)
    assert step(fake, "over").kind == "running"
    fake = Fake(0x200)
    assert step(fake, "over", max_steps=1) == cstep.Result("running", 0x201, 1)


def test_checkpoints_for_running_on() -> None:
    assert LINES.checkpoints("over", 0x203) == sorted(TABLE["starts"])
    assert LINES.checkpoints("out", 0x103) == [a for a in TABLE["starts"] if a >= 0x200]
    assert LINES.function_at(0x105) == (0x100, 0x107) and LINES.function_at(0x400) is None
    assert LINES.line_at(0x20B) == 6 and LINES.line_at(0x300) is None
    with pytest.raises(ValueError, match="unknown step"):
        step(Fake(0x200), "sideways")


# -- the backend ---------------------------------------------------------------------------------
class FakeClient:
    """``vicemon.Client`` over :class:`Fake`: each step sends VICE's resumed / stopped
    events to the backend, as the reader thread would."""

    def __init__(self, fake: Fake, dbg: server.Debugger) -> None:
        self.fake = fake
        self.dbg = dbg
        self.closed = False
        self.calls: list[tuple[str, Any]] = []
        self.next = 100

    def registers(self, names: Any) -> dict[str, int]:
        return {"PC": self.fake.pc, "SP": self.fake.sp}

    def memory(self, start: int, end: int) -> bytes:
        return self.fake.read(start, end - start + 1)

    def event(self, kind: int) -> None:
        self.dbg.on_event(vm.Message(kind, 0, vm.EVENT_ID, struct.pack("<H", self.fake.pc)))

    def step(self, over: bool) -> None:
        self.calls.append(("step", over))
        self.event(vm.RESUMED)
        if self.fake.advance(over):
            self.event(vm.STOPPED)

    def set_checkpoint(self, address: int) -> int:
        self.calls.append(("set", address))
        self.next += 1
        return self.next

    def delete_checkpoint(self, number: int) -> None:
        self.calls.append(("delete", number))

    def resume(self) -> None:
        self.calls.append(("resume", None))

    def call(self, command: int, body: bytes = b"", timeout: float = 5.0) -> None:
        self.calls.append(("call", command))


def backend(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> tuple[FakeServer, FakeClient]:
    monkeypatch.setattr(server, "STEP_WAIT", 0.05)
    s = FakeServer()
    dbg = server.setup(s)
    client = FakeClient(fake, dbg)
    dbg.client = client  # type: ignore[assignment]
    s.methods["lines"](TABLE)
    return s, client


def test_c_step_is_quiet_until_it_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    s, client = backend(Fake(0x200), monkeypatch)
    assert s.methods["c_step"]({"mode": "over"}) == {"kind": "stopped", "pc": 0x203}
    assert [c for c in client.calls if c[0] == "step"] == [("step", True), ("step", True)]
    assert ("call", vm.PING) in client.calls  # the barrier before the stop is told
    assert s.events == [{"kind": "stopped", "pc": 0x203}]  # one stop, no resumes


def test_c_step_holds_the_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """A C step keeps breakpoint / watchpoint changes (holding) out until it is done."""
    s, client = backend(Fake(0x200), monkeypatch)
    real = server.cstep.step
    locked: list[bool] = []

    def step(machine: Any, *args: Any) -> Any:
        locked.append(machine.dbg.exclusive.locked())
        return real(machine, *args)

    monkeypatch.setattr(server.cstep, "step", step)
    s.methods["c_step"]({"mode": "over"})
    assert locked == [True] and not client.dbg.exclusive.locked()


def test_c_step_lets_the_program_run(monkeypatch: pytest.MonkeyPatch) -> None:
    s, client = backend(Fake(0x20D), monkeypatch)
    assert s.methods["c_step"]({"mode": "over"})["kind"] == "running"
    temps = [c[1] for c in client.calls if c[0] == "set"]
    assert temps == sorted(TABLE["starts"]) and client.calls[-1] == ("resume", None)
    assert s.events == []
    client.calls.clear()
    s.methods["state"]({})  # the next stop: the temporary breakpoints go
    assert [c[0] for c in client.calls].count("delete") == len(temps)


def test_c_step_rejects_an_unknown_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    s, _ = backend(Fake(0x200), monkeypatch)
    with pytest.raises(FakeServer.Error):
        s.methods["c_step"]({"mode": "sideways"})


def test_state_reads_the_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    s, _ = backend(Fake(0x200), monkeypatch)
    st = s.methods["state"]({"variables": [[0x100, 2], [0x203, 3], [0x10, 9999]]})
    assert st["variables"][:2] == ["eaea", "200001"]
    assert len(bytes.fromhex(st["variables"][2])) == server.MAX_VARIABLE_BYTES
