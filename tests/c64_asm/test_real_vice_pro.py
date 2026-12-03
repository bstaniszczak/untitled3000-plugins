"""The debugger's extras against the real VICE (x64sc) and ACME, when both are installed:
a write watchpoint on $D020, a conditional breakpoint, ignored hits, memory set changing the
border, the screen drawn from memory, VICE's cycle counter. Skipped otherwise (CI has
neither)."""

from __future__ import annotations

import base64
import itertools
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from c64_asm import assemblers as asm
from c64_asm import listing
from c64_asm import watch as wt
from c64_asm.dbg_backend import server, vic

from .test_real_vice import FakeServer, free_port, wait

pytestmark = pytest.mark.skipif(
    not (shutil.which("x64sc") and shutil.which("acme")), reason="VICE and ACME are not installed"
)

HEADER = "*= $0801\n!byte $0c,$08,$0a,$00,$9e,$32,$30,$36,$31,$00,$00,$00\n"
FLASH = HEADER + (
    "start   ldx #0\n"  # $080d
    "loop    inx\n"  # $080f
    "        stx $d020\n"  # $0810
    "        lda $d020\n"  # $0813
    "        jmp loop\n"  # $0816
)
HELLO = HEADER + (
    "start   ldx #0\n"
    "-       lda msg,x\n"
    "        beq done\n"
    "        jsr $ffd2\n"
    "        inx\n"
    "        bne -\n"
    "done    jmp done\n"
    "msg     !byte $93, $48, $45, $4c, $4c, $4f, 0\n"  # clear the screen, HELLO
)


def build(tmp_path: Path, name: str, src: str) -> tuple[asm.Build, listing.SourceMap, Path]:
    path = tmp_path / f"{name}.asm"
    path.write_text(f'!to "{name}.prg", cbm\n' + src)
    b = asm.plan("acme", path, asm.Settings(), {"acme": shutil.which("acme")})
    assert isinstance(b, asm.Build) and b.listing is not None
    b.prg.parent.mkdir(exist_ok=True)
    subprocess.run(b.argv, check=True, capture_output=True, cwd=tmp_path)
    return b, listing.parse_acme_report(b.listing.read_text(), tmp_path), path


@pytest.fixture
def vice() -> Iterator[tuple[FakeServer, int]]:
    port, text_port = free_port(), free_port()
    proc = subprocess.Popen(
        [shutil.which("x64sc") or "x64sc", "-binarymonitor", "-binarymonitoraddress",
         f"ip4://127.0.0.1:{port}", "-remotemonitor", "-remotemonitoraddress",
         f"ip4://127.0.0.1:{text_port}", "+sound", "-warp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    s = FakeServer()
    server.setup(s)
    try:
        s.methods["connect"]({"port": port, "timeout": 20, "text_port": text_port})
        yield s, proc.pid
        s.methods["quit"](None)
        proc.wait(10)
    finally:
        if proc.poll() is None:
            proc.terminate()


def stopped(s: FakeServer, timeout: float = 20.0) -> dict[str, Any]:
    assert wait(lambda: any(e.get("kind") == "stopped" for e in s.events), timeout), s.events
    event = next(e for e in s.events if e.get("kind") == "stopped")
    s.events.clear()
    return event


def start(s: FakeServer, prg: Path) -> None:
    s.methods["autostart"]({"path": str(prg)})
    s.methods["pause"](None)  # its answer comes after the autostart's own stops: not ours
    s.events.clear()
    s.methods["resume"](None)


def test_a_write_watchpoint_on_the_border(tmp_path: Path, vice: Any) -> None:
    s, _ = vice
    b, _, _ = build(tmp_path, "flash", FLASH)
    # the watchpoint waits for the program's start: the KERNAL's reset writes $D020 too
    s.methods["start_at"]({"address": wt.read_sys_address(b.prg)})
    answer = s.methods["watchpoints"](
        {"items": [{"id": "w1", "start": 0xD020, "end": 0xD020, "ops": wt.WRITE}]}
    )
    assert answer == {"numbers": [], "errors": {}}
    start(s, b.prg)
    event = stopped(s)
    assert event["hits"] == ["w1"] and event["pc"] == 0x0813  # after the STX
    st = s.methods["state"]({"zero_page": True})
    regs = st["registers"]
    acc = wt.find_access(bytes.fromhex(st["before"]), regs["PC"], regs,
                         bytes.fromhex(st["zero_page"]), 0xD020, 0xD020, wt.WRITE)  # fmt: skip
    assert acc == wt.Access(0x0810, "STX $d020", 0xD020, "write")
    assert st["hits"] == {"w1": 1}
    # the LDA $D020 after it reads: no stop for a write watchpoint; the next STX stops again
    s.methods["resume"](None)
    assert stopped(s)["pc"] == 0x0813
    assert s.methods["state"]({})["hits"] == {"w1": 2}
    # a read watchpoint
    s.methods["watchpoints"](
        {"items": [{"id": "w2", "start": 0xD020, "end": 0xD020, "ops": wt.READ}]}
    )
    s.methods["resume"](None)
    event = stopped(s)
    assert event["hits"] == ["w2"] and event["pc"] == 0x0816
    st = s.methods["state"]({})
    acc = wt.find_access(bytes.fromhex(st["before"]), 0x0816, st["registers"], b"", 0xD020,
                         0xD020, wt.READ)  # fmt: skip
    assert acc is not None and acc.kind == "read" and acc.text == "LDA $d020"


def test_a_breakpoint_on_the_programs_start(tmp_path: Path, vice: Any) -> None:
    """A breakpoint on the SYS address stops there although the watchpoints wait for it."""
    s, _ = vice
    b, _, _ = build(tmp_path, "flash", FLASH)
    sys_address = wt.read_sys_address(b.prg)
    assert sys_address == 0x080D
    s.methods["start_at"]({"address": sys_address})
    s.methods["breakpoints"]({"items": [{"id": "b", "address": sys_address}]})
    s.methods["watchpoints"](
        {"items": [{"id": "w", "start": 0xD020, "end": 0xD020, "ops": wt.WRITE}]}
    )
    start(s, b.prg)
    assert stopped(s) == {"kind": "stopped", "pc": sys_address, "hits": ["b"]}
    s.methods["resume"](None)  # the watchpoint is set: the STX stops next
    event = stopped(s)
    assert event["hits"] == ["w"] and event["pc"] == 0x0813


def test_a_conditional_breakpoint_and_ignored_hits(tmp_path: Path, vice: Any) -> None:
    s, _ = vice
    b, smap, src = build(tmp_path, "flash", FLASH)
    loop = smap.address[(listing.norm_path(src), 5)]
    assert loop == 0x080F
    answer = s.methods["breakpoints"](
        {"items": [{"id": "b1", "address": loop, "condition": "X == $20"}]}
    )
    assert answer["errors"] == {}
    start(s, b.prg)
    assert stopped(s) == {"kind": "stopped", "pc": loop, "hits": ["b1"]}
    assert s.methods["state"]({})["registers"]["X"] == 0x20
    # what VICE does not take is reported, that breakpoint left out
    answer = s.methods["breakpoints"](
        {"items": [{"id": "b2", "address": loop, "condition": "(X & 1) == 0"}]}
    )
    assert answer["numbers"] == [] and "did not accept" in answer["errors"]["b2"]
    assert (
        "not allowed"
        in s.methods["breakpoints"](
            {"items": [{"id": "b3", "address": loop, "condition": "X == 1; quit"}]}
        )["errors"]["b3"]
    )
    # a breakpoint set while the program runs: it runs on (VICE's stop for the command is
    # not told), then stops there
    s.methods["breakpoints"]({"items": []})
    s.methods["resume"](None)
    time.sleep(0.3)
    s.events.clear()
    s.methods["breakpoints"]({"items": [{"id": "b5", "address": 0x0816}]})
    event = stopped(s)
    assert event == {"kind": "stopped", "pc": 0x0816, "hits": ["b5"]}
    # ignore 3 hits: the 4th stops (X counts the hits on)
    s.methods["breakpoints"]({"items": [{"id": "b4", "address": loop, "ignore": 3}]})
    x0 = s.methods["state"]({})["registers"]["X"]  # at $0816: the JMP; then INX on each hit
    s.methods["resume"](None)
    assert stopped(s)["hits"] == ["b4"]
    st = s.methods["state"]({})
    assert st["registers"]["X"] == (x0 + 3) & 0xFF and st["hits"]["b4"] == 4


def test_memory_set_and_the_screen(tmp_path: Path, vice: Any) -> None:
    s, _ = vice
    b, smap, src = build(tmp_path, "hello", HELLO)
    done = smap.address[(listing.norm_path(src), 10)]
    s.methods["breakpoints"]({"items": [{"id": "b", "address": done}]})
    start(s, b.prg)
    assert stopped(s)["pc"] == done
    st = s.methods["state"]({"memory_start": 0x0400, "memory_length": 5})
    assert st["memory"]["bytes"] == "08050c0c0f"  # HELLO in screen codes
    pic = s.methods["screen"]({})
    assert (pic["width"], pic["height"]) == (vic.WIDTH, vic.HEIGHT)
    pixels = base64.b64decode(pic["pixels"])
    assert len(pixels) == vic.WIDTH * vic.HEIGHT
    info = dict(pic["info"])
    assert info["Mode"] == "standard text" and info["Bank ($DD00)"].startswith("0: $0000")
    assert info["Screen ($D018)"] == "$0400, charset $1000 (character ROM)"
    assert info["Border / background"] == "14 light blue / 6 blue"
    # the H at the top left, light blue on blue, from the character ROM
    glyph = [0x66, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x66, 0x00]
    for r, bits in enumerate(glyph):
        at = (vic.TOP + r) * vic.WIDTH + vic.LEFT
        row = pixels[at : at + 8]
        assert row == bytes(14 if bits & (0x80 >> i) else 6 for i in range(8)), r
    assert pixels[0] == 14  # the border
    # memory set: a red border
    s.methods["poke"]({"address": 0xD020, "bytes": [2]})
    assert int(s.methods["state"]({"memory_start": 0xD020, "memory_length": 1})["memory"]
               ["bytes"], 16) & 15 == 2  # fmt: skip
    pixels = base64.b64decode(s.methods["screen"]({})["pixels"])
    assert pixels[0] == 2


def test_cycles_between_stops(tmp_path: Path, vice: Any) -> None:
    s, _ = vice
    b, smap, src = build(tmp_path, "flash", FLASH)
    loop = smap.address[(listing.norm_path(src), 5)]
    s.methods["breakpoints"]({"items": [{"id": "b", "address": loop}]})
    start(s, b.prg)
    stopped(s)
    clocks = [s.methods["state"]({})["clock"]]
    for _ in range(3):
        s.methods["resume"](None)
        stopped(s)
        clocks.append(s.methods["state"]({})["clock"])
    deltas = [b - a for a, b in itertools.pairwise(clocks)]
    # INX 2 + STX abs 4 + LDA abs 4 + JMP 3; an interrupt may come in between
    assert 13 in deltas and all(d >= 13 for d in deltas), deltas
    # run to an address: a temporary checkpoint; INX + STX = 6 cycles
    s.methods["breakpoints"]({"items": []})
    before = s.methods["state"]({})["clock"]
    s.methods["run_to"]({"address": 0x0813})
    assert stopped(s)["pc"] == 0x0813
    st = s.methods["state"]({})
    assert st["clock"] - before in range(6, 2000)
    time.sleep(0.1)
