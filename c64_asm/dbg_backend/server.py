"""The debugger backend: one VICE binary monitor connection at a time.

Methods (params → result):

* ``connect`` ``{host, port, timeout}`` → ``{registers: [names]}`` — retries until VICE
  listens (it starts a moment after its window).
* ``autostart`` ``{path}``; ``breakpoints`` ``{addresses}`` → ``{numbers}`` (replaces the
  earlier ones); ``resume``; ``pause``; ``step`` ``{over}``; ``step_out``.
* ``state`` ``{memory_start, memory_length, disasm_length}`` → ``{registers, memory,
  code}`` — the registers, a memory window and the bytes from PC (for the disassembly).
* ``quit`` — closes VICE.

Notifications to the editor: ``event`` ``{kind: stopped|resumed|jam|closed, pc?}``.
"""

from __future__ import annotations

import time
from typing import Any

from . import vicemon as vm

NOT_CONNECTED = 1001
FAILED = 1002


class Debugger:
    def __init__(self, server: Any) -> None:
        self.server = server
        self.client: vm.Client | None = None
        self.names: dict[int, str] = {}
        self.checkpoints: list[int] = []

    def need(self) -> vm.Client:
        if self.client is None or self.client.closed:
            raise self.server.Error(NOT_CONNECTED, "not connected to VICE")
        return self.client

    def on_event(self, msg: vm.Message) -> None:
        info = vm.describe_event(msg, self.names)
        if info is not None and info["kind"] != "registers":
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
        for n in self.checkpoints:
            self.run(c.delete_checkpoint, n)
        self.checkpoints = [
            self.run(c.set_checkpoint, int(a) & 0xFFFF) for a in params.get("addresses", [])
        ]
        return {"numbers": self.checkpoints}

    def state(self, params: dict[str, Any]) -> dict[str, Any]:
        c = self.need()
        regs = self.run(c.registers, self.names)
        start = int(params.get("memory_start", 0)) & 0xFFFF
        length = max(1, min(int(params.get("memory_length", 256)), 1024))
        end = min(start + length - 1, 0xFFFF)
        mem = self.run(c.memory, start, end)
        pc = regs.get("PC", 0)
        code = self.run(c.memory, pc, min(pc + int(params.get("disasm_length", 48)), 0xFFFF))
        return {"registers": regs, "memory": {"start": start, "bytes": mem.hex()},
                "code": {"start": pc, "bytes": code.hex()}}  # fmt: skip

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None


def setup(server: Any) -> Debugger:
    dbg = Debugger(server)

    def method(name: str, fn: Any) -> None:
        server.method(name)(fn)

    method("connect", lambda p: dbg.connect(p or {}))
    method("autostart", lambda p: dbg.run(dbg.need().autostart, str((p or {}).get("path"))) or {})
    method("breakpoints", lambda p: dbg.breakpoints(p or {}))
    method("resume", lambda p: dbg.run(dbg.need().resume) or {})
    method("pause", lambda p: dbg.run(dbg.need().pause) or {})
    method("step", lambda p: dbg.run(dbg.need().step, bool((p or {}).get("over"))) or {})
    method("step_out", lambda p: dbg.run(dbg.need().step_out) or {})
    method("state", lambda p: dbg.state(p or {}))

    def quit_vice(params: Any) -> dict[str, Any]:
        if dbg.client is not None:
            dbg.client.quit()
        dbg.close()
        return {}

    method("quit", quit_vice)
    server.on_shutdown(dbg.close)
    return dbg
