"""The debugger backend against the real VICE (x64sc) and ACME, when both are installed:
build with a listing, stop on a breakpoint from a source line, read registers and memory,
step into / out, pause, quit. Skipped otherwise (CI has neither)."""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from c64_asm import assemblers as asm
from c64_asm import disasm, listing
from c64_asm.dbg_backend import server

pytestmark = pytest.mark.skipif(
    not (shutil.which("x64sc") and shutil.which("acme")), reason="VICE and ACME are not installed"
)

SRC = (
    '!to "multi.prg", cbm\n*= $0801\n'
    "!byte $0c,$08,$0a,$00,$9e,$32,$30,$36,$31,$00,$00,$00\n"
    "start   jsr sub\nloop    inc $d020\n        jmp loop\n"
    "sub     lda #1\n        rts\n"
)


class FakeServer:
    class Error(Exception):
        def __init__(self, code: int, message: str) -> None:
            super().__init__(message)

    def __init__(self) -> None:
        self.methods: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []

    def method(self, name: str) -> Any:
        def register(fn: Any) -> Any:
            self.methods[name] = fn
            return fn

        return register

    def notify(self, method: str, params: Any) -> None:
        self.events.append(params)

    def cancelled(self) -> bool:
        return False

    def on_shutdown(self, fn: Any) -> None: ...


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stopped_at(event: dict[str, Any], pc: int) -> bool:
    """A stop event at ``pc`` (with the ids of the checkpoints hit, if any)."""
    return event.get("kind") == "stopped" and event.get("pc") == pc


def wait(cond: Any, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_breakpoint_step_and_memory(tmp_path: Path) -> None:
    src = tmp_path / "multi.asm"
    src.write_text(SRC)
    b = asm.plan("acme", src, asm.Settings(), {"acme": shutil.which("acme")})
    assert isinstance(b, asm.Build) and b.listing is not None
    b.prg.parent.mkdir()
    subprocess.run(b.argv, check=True, capture_output=True, cwd=tmp_path)
    smap = listing.parse_acme_report(b.listing.read_text(), tmp_path)
    sub = smap.address[(listing.norm_path(src), 7)]
    assert sub == 0x0816

    port = free_port()
    vice = subprocess.Popen(
        [shutil.which("x64sc") or "x64sc", "-binarymonitor", "-binarymonitoraddress",
         f"ip4://127.0.0.1:{port}", "+sound", "-warp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    s = FakeServer()
    server.setup(s)
    try:
        assert "PC" in s.methods["connect"]({"port": port, "timeout": 20})["registers"]
        s.methods["breakpoints"]({"addresses": [sub]})
        s.methods["autostart"]({"path": str(b.prg)})
        s.methods["resume"](None)
        assert wait(lambda: any(stopped_at(e, sub) for e in s.events))
        st = s.methods["state"]({"memory_start": 0xD020, "memory_length": 2})
        assert st["registers"]["PC"] == sub
        code = disasm.disassemble(bytes.fromhex(st["code"]["bytes"]), st["code"]["start"], 2)
        assert [d.text for d in code] == ["LDA #$01", "RTS"]
        assert smap.nearest_line(st["registers"]["PC"]) == (listing.norm_path(src), 7)
        s.methods["step"]({"over": False})
        assert wait(lambda: s.methods["state"]({})["registers"]["PC"] == 0x0818)
        s.methods["step_out"](None)
        assert wait(lambda: s.methods["state"]({})["registers"]["PC"] == 0x0810)
        s.methods["breakpoints"]({"addresses": []})
        s.methods["resume"](None)
        time.sleep(0.3)
        s.methods["pause"](None)
        assert s.methods["state"]({})["registers"]["PC"] in (0x0810, 0x0813)
        s.methods["quit"](None)
        assert vice.wait(10) is not None
    finally:
        if vice.poll() is None:
            vice.terminate()
