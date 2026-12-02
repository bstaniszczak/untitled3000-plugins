"""The debugger backend: one VICE binary monitor connection at a time.

Methods (params → result):

* ``connect`` ``{host, port, timeout}`` → ``{registers: [names]}`` — retries until VICE
  listens (it starts a moment after its window).
* ``autostart`` ``{path}``; ``breakpoints`` ``{addresses}`` → ``{numbers}`` (replaces the
  earlier ones); ``resume``; ``pause``; ``step`` ``{over}``; ``step_out``.
* ``state`` ``{memory_start, memory_length, disasm_length, variables?}`` → ``{registers,
  memory, code, variables}`` — the registers, a memory window, the bytes from PC (for the
  disassembly) and the bytes of each ``[address, size]`` of ``variables`` (hex).
* ``lines`` ``{ranges, starts, functions}`` — a C program's line table (``cstep``);
  ``c_step`` ``{mode: over|into|out}`` → ``{kind: stopped|running, pc}`` — a step by C
  lines: no events while it runs, then one ``stopped`` (or ``resumed`` when it had to let
  the program run with temporary breakpoints on the line starts; they go at the next
  ``state`` / ``c_step`` / ``breakpoints`` / ``resume``).
* BASIC programs: ``basic_breakpoints`` ``{lines, errors}`` — checkpoints in the BASIC
  interpreter where it starts a line ($A7D8, after it stored the line number in CURLIN
  $39/$3A), one per line number with a condition on CURLIN, and with ``errors`` one in its
  error routine ($A437, X = the error) while a program runs; ``basic_step`` — runs to the
  start of the next BASIC line (a temporary checkpoint, gone at the next ``state`` /
  ``resume``); ``basic_memory`` → ``{zp, start, bytes}`` — the zero page pointers
  $2B-$3A and the memory from TXTTAB to MEMSIZ (the program, its variables and strings).
* ``quit`` — closes VICE.

Notifications to the editor: ``event`` ``{kind: stopped|resumed|jam|closed, pc?}``.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from . import cstep
from . import vicemon as vm

# how long a single step may take before the CPU counts as running (a JSR stepped over that
# does not return: waiting for a key, an endless loop)
STEP_WAIT = 2.0
MAX_VARIABLES = 64
MAX_VARIABLE_BYTES = 256
# BASIC V2 in the C64's ROM: where NEWSTT starts a line (CURLIN set), the error routine
BASIC_LINE = 0xA7D8
BASIC_ERROR = 0xA437
MAX_BASIC_BREAKPOINTS = 256
BASIC_END = 0xA000  # BASIC's RAM ends below the ROM

NOT_CONNECTED = 1001
FAILED = 1002


class Debugger:
    def __init__(self, server: Any) -> None:
        self.server = server
        self.client: vm.Client | None = None
        self.names: dict[int, str] = {}
        self.checkpoints: list[int] = []
        self.addresses: set[int] = set()  # the user's breakpoints
        self.temporary: list[int] = []  # a C step's checkpoints on the line starts
        self.basic: list[int] = []  # the BASIC line checkpoints
        self.lines = cstep.Lines({})
        self.quiet = False  # a C step runs: its stops are not the editor's business
        self.stops = 0
        self.cond = threading.Condition()

    def need(self) -> vm.Client:
        if self.client is None or self.client.closed:
            raise self.server.Error(NOT_CONNECTED, "not connected to VICE")
        return self.client

    def on_event(self, msg: vm.Message) -> None:
        info = vm.describe_event(msg, self.names)
        if info is None:
            return
        if info["kind"] in ("stopped", "jam", "closed"):
            with self.cond:
                self.stops += 1
                self.cond.notify_all()
        if info["kind"] == "registers" or (self.quiet and info["kind"] != "closed"):
            return
        self.server.notify("event", info)

    def connect(self, params: dict[str, Any]) -> dict[str, Any]:
        host = str(params.get("host") or "127.0.0.1")
        port = int(params.get("port") or 6502)
        deadline = time.monotonic() + float(params.get("timeout") or 15.0)
        last: Exception | None = None
        while time.monotonic() < deadline:
            if self.server.cancelled():
                break
            try:
                self.client = vm.Client.connect(host, port, self.on_event, timeout=2.0)
                break
            except OSError as e:
                last = e
                time.sleep(0.2)
        if self.client is None:
            raise self.server.Error(
                FAILED, f"VICE's monitor did not answer on {host}:{port}: {last}"
            )
        self.names = self.client.register_names()
        self.checkpoints = []
        return {"registers": sorted(self.names.values())}

    def run(self, fn: Any, *args: Any) -> Any:
        try:
            return fn(*args)
        except vm.MonitorError as e:
            raise self.server.Error(FAILED, str(e)) from None

    def breakpoints(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        for n in self.checkpoints:
            self.run(c.delete_checkpoint, n)
        addresses = [int(a) & 0xFFFF for a in params.get("addresses", [])]
        self.checkpoints = [self.run(c.set_checkpoint, a) for a in addresses]
        self.addresses = set(addresses)
        return {"numbers": self.checkpoints}

    def clear_temporary(self) -> None:
        if self.temporary and self.client is not None and not self.client.closed:
            for n in self.temporary:
                self.run(self.client.delete_checkpoint, n)
        self.temporary = []

    def resume(self) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        self.run(c.resume)
        return {}

    def state(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        regs = self.run(c.registers, self.names)
        start = int(params.get("memory_start", 0)) & 0xFFFF
        length = max(1, min(int(params.get("memory_length", 256)), 1024))
        end = min(start + length - 1, 0xFFFF)
        mem = self.run(c.memory, start, end)
        pc = regs.get("PC", 0)
        code = self.run(c.memory, pc, min(pc + int(params.get("disasm_length", 48)), 0xFFFF))
        variables = []
        for item in list(params.get("variables") or [])[:MAX_VARIABLES]:
            addr = int(item[0]) & 0xFFFF
            size = max(1, min(int(item[1]), MAX_VARIABLE_BYTES))
            variables.append(self.run(c.memory, addr, min(addr + size - 1, 0xFFFF)).hex())
        return {"registers": regs, "memory": {"start": start, "bytes": mem.hex()},
                "code": {"start": pc, "bytes": code.hex()}, "variables": variables}  # fmt: skip

    def set_lines(self, params: dict[str, Any]) -> dict[str, Any]:
        self.lines = cstep.Lines(params)
        return {}

    def c_step(self, params: dict[str, Any]) -> dict[str, Any]:
        mode = str(params.get("mode", "over"))
        if mode not in cstep.MODES:
            raise self.server.Error(FAILED, f"unknown step: {mode}")
        c = self.need()
        self.clear_temporary()
        machine = Machine(self, c)
        self.quiet = True
        try:
            result = cstep.step(machine, self.lines, mode, frozenset(self.addresses))
            if result.kind == "running":
                # any monitor command stops the CPU: set the line starts' checkpoints, run on
                pc, _ = machine.regs()
                self.temporary = [
                    self.run(c.set_checkpoint, a) for a in self.lines.checkpoints(mode, pc)
                ]
            c.call(vm.PING)  # the answer comes after every event of the steps above
        finally:
            self.quiet = False
        if result.kind == "running":
            self.run(c.resume)
            return {"kind": "running", "pc": result.pc}
        pc, _ = machine.regs()
        self.server.notify("event", {"kind": "stopped", "pc": pc})
        return {"kind": "stopped", "pc": pc}

    def basic_breakpoints(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()
        for n in self.basic:
            self.run(c.delete_checkpoint, n)
        self.basic = []
        lines = sorted({int(x) & 0xFFFF for x in params.get("lines", [])})[:MAX_BASIC_BREAKPOINTS]
        for line in lines:
            n = self.run(c.set_checkpoint, BASIC_LINE)
            self.basic.append(n)
            lo, hi = line & 0xFF, line >> 8
            self.run(c.set_condition, n, f"(@cpu:$39 == ${lo:02x}) && (@cpu:$3a == ${hi:02x})")
        if params.get("errors"):
            n = self.run(c.set_checkpoint, BASIC_ERROR)
            self.basic.append(n)
            self.run(c.set_condition, n, "@cpu:$3a != $ff")  # not in direct mode
        return {"numbers": self.basic}

    def basic_step(self) -> dict[str, Any]:
        c = self.need()
        self.clear_temporary()
        self.temporary = [self.run(c.set_checkpoint, BASIC_LINE)]
        self.run(c.resume)
        return {}

    def basic_memory(self) -> dict[str, Any]:
        c = self.need()
        zp = self.run(c.memory, 0x2B, 0x3A)
        start = zp[0] | zp[1] << 8
        top = min(zp[0x37 - 0x2B] | zp[0x38 - 0x2B] << 8, BASIC_END)
        data = b""
        if 0x0200 <= start < top:
            data = self.run(c.memory, start, top - 1)
        return {"zp": zp.hex(), "start": start, "bytes": data.hex()}

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None


class Machine:
    """:class:`cstep.Machine` on a VICE connection: a step waits for VICE's stop event."""

    def __init__(self, dbg: Debugger, client: vm.Client) -> None:
        self.dbg = dbg
        self.client = client

    def regs(self) -> tuple[int, int]:
        regs = self.dbg.run(self.client.registers, self.dbg.names)
        return int(regs.get("PC", 0)), int(regs.get("SP", 0))

    def read(self, address: int, length: int) -> bytes:
        address &= 0xFFFF
        return self.dbg.run(self.client.memory, address, min(address + length - 1, 0xFFFF))

    def advance(self, over: bool) -> bool:
        cond = self.dbg.cond
        with cond:
            before = self.dbg.stops
        self.dbg.run(self.client.step, over)
        with cond:
            return cond.wait_for(lambda: self.dbg.stops > before or self.client.closed,
                                 timeout=STEP_WAIT) and not self.client.closed  # fmt: skip


def setup(server: Any) -> Debugger:
    dbg = Debugger(server)

    def method(name: str, fn: Any) -> None:
        server.method(name)(fn)

    method("connect", lambda p: dbg.connect(p or {}))
    method("autostart", lambda p: dbg.run(dbg.need().autostart, str((p or {}).get("path"))) or {})
    method("breakpoints", lambda p: dbg.breakpoints(p or {}))
    method("resume", lambda p: dbg.resume())
    method("pause", lambda p: dbg.run(dbg.need().pause) or {})
    method("step", lambda p: dbg.run(dbg.need().step, bool((p or {}).get("over"))) or {})
    method("step_out", lambda p: dbg.run(dbg.need().step_out) or {})
    method("state", lambda p: dbg.state(p or {}))
    method("lines", lambda p: dbg.set_lines(p or {}))
    method("c_step", lambda p: dbg.c_step(p or {}))
    method("basic_breakpoints", lambda p: dbg.basic_breakpoints(p or {}))
    method("basic_step", lambda p: dbg.basic_step())
    method("basic_memory", lambda p: dbg.basic_memory())

    def quit_vice(params: Any) -> dict[str, Any]:
        if dbg.client is not None:
            dbg.client.quit()
        dbg.close()
        return {}

    method("quit", quit_vice)
    server.on_shutdown(dbg.close)
    return dbg
