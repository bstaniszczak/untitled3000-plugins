"""The debugger's parts without VICE: the listings, the disassembler, the binary monitor
protocol (against a stand-in monitor on a local socket), sprites and disk images."""

from __future__ import annotations

import socket
import struct
import threading
from pathlib import Path

import pytest

from c64_asm import disasm, listing, sprite
from c64_asm.dbg_backend import vicemon as vm

ACME_REPORT = """
; ******** Source: multi.asm
     1                          !to "multi.prg", cbm
     2                          *= $0801
     3  0801 0c080a009e323036...!byte $0c,$08,$0a,$00,$9e,$32,$30,$36,$31,$00,$00,$00
     4  080d 201608             start   jsr sub
     5  0810 ee20d0             loop    inc $d020
     6  0813 4c1008                     jmp loop

; ******** Source: inc/lib.asm
     1  0816 a901               sub     lda #1
     2  0818 60                         rts

; ******** Source: multi.asm
"""

TASS_LISTING = """
; 64tass Turbo Assembler Macro V1.60.3243 listing file
;Line\t;Offset\t;Hex\t\t;Monitor\t;Source

:1\t;******  Processing input file: tass.asm

2\t>0801\t0b 08 d5 07\t\t\t        .word (+), 2005
5\t.080d\tee 20 d0\tinc $d020\tstart   inc $d020
6\t.0810\t4c 0d 08\tjmp $080d\t        jmp start
"""


def test_acme_report(tmp_path: Path) -> None:
    m = listing.parse_acme_report(ACME_REPORT, tmp_path)
    main, lib = (
        listing.norm_path(tmp_path / "multi.asm"),
        listing.norm_path(tmp_path / "inc/lib.asm"),
    )
    assert m.address[(main, 4)] == 0x080D and m.address[(lib, 1)] == 0x0816
    assert (main, 3) not in m.address  # data, not code
    assert m.line_of[0x0818] == (lib, 2)
    assert m.nearest_line(0x0811) == (main, 5)  # inside the INC
    assert m.nearest_line(0x0700) is None


def test_tass_listing(tmp_path: Path) -> None:
    m = listing.parse_tass_listing(TASS_LISTING, tmp_path)
    path = listing.norm_path(tmp_path / "tass.asm")
    assert m.line_of == {0x080D: (path, 5), 0x0810: (path, 6)}  # ">" data lines are left out


def test_disassembler() -> None:
    code = bytes.fromhex("201608ee20d04c1008a90160d0feb1fb9d0004ff")
    got = [(d.address, d.text) for d in disasm.disassemble(code, 0x080D, 20)]
    assert got == [
        (0x080D, "JSR $0816"), (0x0810, "INC $d020"), (0x0813, "JMP $0810"),
        (0x0816, "LDA #$01"), (0x0818, "RTS"), (0x0819, "BNE $0819"),
        (0x081B, "LDA ($fb),Y"), (0x081D, "STA $0400,X"), (0x0820, ".byte $ff"),
    ]  # fmt: skip
    assert disasm.decode(b"\x4c\x00", 0x1000).text == ".byte $4c"  # cut short


def test_protocol_encoding() -> None:
    raw = vm.encode(7, vm.PING)
    assert raw == bytes([2, 2, 0, 0, 0, 0, 7, 0, 0, 0, 0x81])
    reply = struct.pack("<BBIBBI", 2, 2, 2, vm.STOPPED, 0, vm.EVENT_ID) + b"\x0d\x08"
    msg, rest = vm.decode(reply + b"\x02")
    assert msg is not None and rest == b"\x02" and vm.stopped_pc(msg) == 0x080D
    assert vm.decode(reply[:10]) == (None, reply[:10])
    regs = bytes.fromhex("030003030d08030005000304f600")
    assert vm.parse_registers(regs, {3: "PC", 0: "A", 4: "SP"}) == {
        "PC": 0x080D,
        "A": 5,
        "SP": 0xF6,
    }
    names = struct.pack("<H", 1) + bytes([4, 3, 16, 2]) + b"PC"
    assert vm.parse_register_names(names) == {3: "PC"}


def fake_monitor(answers: dict[int, bytes]) -> tuple[socket.socket, list[int]]:
    """A stand-in for VICE: answers each command from ``answers`` (empty body otherwise),
    and sends a *stopped* event after EXIT."""
    ours, theirs = socket.socketpair()
    seen: list[int] = []

    def serve() -> None:
        with theirs:
            loop()

    def loop() -> None:
        buf = b""
        while True:
            try:
                chunk = theirs.recv(4096)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while len(buf) >= 11:
                (length,) = struct.unpack("<I", buf[2:6])
                if len(buf) < 11 + length:
                    break
                (rid,) = struct.unpack("<I", buf[6:10])
                cmd = buf[10]
                buf = buf[11 + length :]
                seen.append(cmd)
                body = answers.get(cmd, b"")
                theirs.sendall(struct.pack("<BBIBBI", 2, 2, len(body), cmd, 0, rid) + body)
                if cmd == vm.EXIT:
                    ev = b"\x16\x08"
                    theirs.sendall(struct.pack("<BBIBBI", 2, 2, 2, vm.STOPPED, 0, vm.EVENT_ID) + ev)

    threading.Thread(target=serve, daemon=True).start()
    return ours, seen


def test_client_against_a_stand_in_monitor() -> None:
    events: list[vm.Message] = []
    got_stop = threading.Event()

    def on_event(msg: vm.Message) -> None:
        events.append(msg)
        if msg.type == vm.STOPPED:
            got_stop.set()

    answers = {
        vm.REGISTERS_AVAILABLE: struct.pack("<H", 1) + bytes([4, 3, 16, 2]) + b"PC",
        vm.REGISTERS_GET: bytes.fromhex("010003031608"),
        vm.MEMORY_GET: struct.pack("<H", 3) + b"\xa9\x01\x60",
        vm.CHECKPOINT_SET: struct.pack("<I", 5) + b"\x00" * 19,
    }
    sock, seen = fake_monitor(answers)
    c = vm.Client(sock, on_event)
    names = c.register_names()
    assert names == {3: "PC"} and c.registers(names) == {"PC": 0x0816}
    assert c.memory(0x0816, 0x0818) == b"\xa9\x01\x60"
    assert c.set_checkpoint(0x0816) == 5
    c.resume()
    assert got_stop.wait(2) and vm.stopped_pc(events[-1]) == 0x0816
    c.step(over=True)
    c.close()
    assert seen == [vm.REGISTERS_AVAILABLE, vm.REGISTERS_GET, vm.MEMORY_GET, vm.CHECKPOINT_SET,
                    vm.EXIT, vm.ADVANCE]  # fmt: skip
    with pytest.raises(vm.MonitorError):
        c.call(vm.PING)


SPRITE_LINES = "\n".join(f"        !byte %11110000,${i:02x},{i}  ; row {i}" for i in range(21))


def test_sprite_bytes_and_format() -> None:
    data = sprite.sprite_from("label:\n" + SPRITE_LINES + "\n  lda #1\n")
    assert data is not None and len(data) == 63 and data[:3] == [0xF0, 0, 0] and data[-1] == 20
    assert sprite.sprite_from("!byte 1,2,3\n") is None
    text = sprite.format_sprite(data, ".byte", indent="")
    assert text.splitlines()[0] == ".byte %11110000,%00000000,%00000000"
    assert sprite.sprite_from(text.replace(".byte", "!byte")) == data
    with pytest.raises(ValueError):
        sprite.format_sprite([1, 2, 3])
    assert sprite.directive_for("64tass") == ".byte" and sprite.directive_for("acme") == "!byte"


def test_disk_image_command(tmp_path: Path) -> None:
    assert sprite.disk_name(Path("/x/My Game!.asm")) == "my game"
    argv = sprite.c1541_argv("/bin/c1541", tmp_path / "g.prg", tmp_path / "g.d64", "game")
    d64, prg = str(tmp_path / "g.d64"), str(tmp_path / "g.prg")
    assert argv == [
        "/bin/c1541",
        "-format",
        "game,01",
        "d64",
        d64,
        "-attach",
        d64,
        "-write",
        prg,
        "game",
    ]
