"""The debugger's extras without VICE: checkpoint and condition encoding, the text
monitor's stopwatch, hit counting and ignored hits in the backend, the VIC's decoding and
the screen drawn from synthetic memory, watchpoint expressions, symbols and the access a
watchpoint stopped for."""

from __future__ import annotations

import socket
import struct
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from c64_asm import watch as wt
from c64_asm.dbg_backend import server, textmon, vic
from c64_asm.dbg_backend import vicemon as vm

# -- checkpoints and conditions ---------------------------------------------------------------


def test_checkpoint_encoding() -> None:
    assert vm.encode_checkpoint(0xD020, 0xD020, vm.STORE) == bytes.fromhex("20d020d001010200")
    assert vm.encode_checkpoint(0x0400, 0x07E7, vm.LOAD | vm.STORE) == bytes.fromhex(
        "0004e70701010300"
    )
    assert vm.encode_checkpoint(0x0810, 0x0810, temporary=True)[-2:] == b"\x04\x01"
    for bad in [(0x10, 0x0F, 4), (0, 0x10000, 4), (0, 1, 0), (0, 1, 8)]:
        with pytest.raises(ValueError):
            vm.encode_checkpoint(*bad)


def test_checkpoint_info() -> None:
    # a hit of checkpoint 1 on stores to $D020, as VICE 3.10 sent it
    body = bytes.fromhex("010000000120d020d00101020001000000000000000100")
    cp = vm.parse_checkpoint(body)
    assert (cp.number, cp.hit, cp.start, cp.end, cp.op, cp.hits, cp.condition) == (
        1, True, 0xD020, 0xD020, vm.STORE, 1, True,
    )  # fmt: skip
    msg = vm.Message(vm.CHECKPOINT_INFO, 0, vm.EVENT_ID, body)
    assert vm.describe_event(msg, {}) == {"kind": "checkpoint", "number": 1, "hit": True}
    with pytest.raises(vm.MonitorError):
        vm.parse_checkpoint(body[:10])


def test_banks() -> None:
    body = bytes.fromhex(
        "06000a00000764656661756c74060000036370750601000372616d06020003726f6d05030002696f"
        "0704000463617274"
    )  # VICE 3.10's answer for the C64
    assert vm.parse_banks(body) == {"default": 0, "cpu": 0, "ram": 1, "rom": 2, "io": 3,
                                    "cart": 4}  # fmt: skip
    assert vm.parse_banks(body[:12]) == {}  # cut short: no half names
    assert vm.parse_banks(body[:13]) == {"default": 0}
    for short in (b"", b"\x06"):  # no count: VICE's error, not struct's
        with pytest.raises(vm.MonitorError):
            vm.parse_banks(short)


def test_short_register_answers() -> None:
    names = bytes.fromhex("0100") + bytes([5, 3, 16, 2]) + b"PC"
    assert vm.parse_register_names(names) == {3: "PC"}
    regs = bytes.fromhex("0100") + bytes([3, 3, 0x0D, 0x08])
    assert vm.parse_registers(regs, {3: "PC"}) == {"PC": 0x080D}
    for body in (b"", b"\x01", regs[:4], names[:5]):
        with pytest.raises(vm.MonitorError):
            vm.parse_registers(body, {})
        with pytest.raises(vm.MonitorError):
            vm.parse_register_names(body)


def test_short_memory_answers() -> None:
    body = struct.pack("<H", 3) + b"\xa9\x01\x60"
    assert vm.parse_memory(body) == b"\xa9\x01\x60"
    assert vm.parse_memory(body + b"\x00") == b"\xa9\x01\x60"  # more than said: cut
    for short in (b"", b"\x03", body[:4], body[:-1]):  # no count, or fewer bytes than said
        with pytest.raises(vm.MonitorError):
            vm.parse_memory(short)


@pytest.mark.parametrize(
    "text",
    ["A == $20", "X > 5", "@io:$d012 == $30", "RL == 100", "A == $20 && X == 1",
     "(A == $20) || Y != 0", "PC == $0810", "@cpu:$d020 == 1"],
)  # fmt: skip
def test_good_conditions(text: str) -> None:
    assert vm.check_condition(f"  {text} ") == text
    raw = vm.encode_condition(7, text)
    assert raw[:5] == struct.pack("<IB", 7, len(text)) and raw[5:] == text.encode()


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("A == $20; quit", "not allowed"),
        ('A == "x"', "not allowed"),
        ("A == $20\n", ""),  # stripped: fine
        ("X == ÿ", "not allowed"),
        ("(A == 1", "unbalanced"),
        ("A == 1)", "unbalanced"),
        (")A == 1(", "unbalanced"),
        ("A", "compares"),
        ("A == " + "1" * 80, "at most"),
    ],
)
def test_bad_conditions(text: str, error: str) -> None:
    if not error:
        assert vm.check_condition(text) == text.strip()
        return
    with pytest.raises(ValueError, match=error):
        vm.check_condition(text)


def test_memory_set_encoding() -> None:
    assert vm.encode_memory_set(0xD020, b"\x02") == bytes.fromhex("0020d020d000000002")
    assert vm.encode_memory_set(0xFFFF, b"\x01")[3:5] == b"\xff\xff"
    for start, data in [(0xFFFF, b"\x01\x02"), (0, b""), (0, b"\0" * 257), (-1, b"\0")]:
        with pytest.raises(ValueError):
            vm.encode_memory_set(start, data)


# -- the text monitor -------------------------------------------------------------------------


def test_stopwatch_parsing() -> None:
    assert textmon.parse_stopwatch("Stopwatch:   42830424\n(C:$0810) ") == 42830424
    assert textmon.parse_stopwatch("x\nStopwatch: 1\n(C:$0810) Stopwatch:    7\n") == 7
    assert textmon.parse_stopwatch("Stopwatch: \n") is None
    assert textmon.parse_stopwatch("nothing") is None
    assert textmon.parse_stopwatch("Stopwatch: " + "9" * 100) == int("9" * 20)
    assert textmon.answered(b"Stopwatch: 1\n(C:$0810) ")
    assert not textmon.answered(b"Stopwatch: 1\n")


def test_stopwatch_over_a_socket() -> None:
    ours, vice = socket.socketpair()
    vice.sendall(b"#1 (Stop on exec 0810)\n(C:$0810) ")  # old output: drained first

    def answer() -> None:
        assert vice.recv(100) == b"stopwatch\n"
        vice.sendall(b"Stopwatch:   ")
        time.sleep(0.05)
        vice.sendall(b"1234\n(C:$0810) ")

    t = threading.Thread(target=answer)
    time.sleep(0.05)
    t.start()
    mon = textmon.TextMonitor(ours)
    assert mon.stopwatch() == 1234
    t.join()
    vice.close()
    assert mon.stopwatch() is None  # gone
    mon.close()


# -- the backend: hits, ignored hits, the watchpoints waiting for the program -----------------


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.closed = False
        self.next = 0
        self.refuse_conditions = False

    def set_checkpoint(self, address: int, end: int | None = None, op: int = vm.EXEC) -> int:
        self.next += 1
        self.calls.append(("set", address, end, op))
        return self.next

    def delete_checkpoint(self, number: int) -> None:
        self.calls.append(("delete", number))

    def set_condition(self, number: int, text: str) -> None:
        if self.refuse_conditions:
            raise vm.MonitorError("refused")
        self.calls.append(("condition", number, text))

    def resume(self) -> None:
        self.calls.append(("resume",))

    def call(self, command: int, body: bytes = b"") -> None:
        self.calls.append(("call", command))

    def set_memory(self, start: int, data: bytes, bank: int = 0) -> None:
        self.calls.append(("poke", start, data, bank))


class Notes:
    class Error(Exception):
        def __init__(self, code: int, message: str) -> None:
            super().__init__(message)

    def __init__(self) -> None:
        self.events: list[Any] = []

    def notify(self, method: str, params: Any) -> None:
        self.events.append(params)


def hit(n: int) -> vm.Message:
    body = struct.pack("<IBHHBBBBIIBB", n, 1, 0x810, 0x810, 1, 1, 4, 0, 1, 0, 0, 0)
    return vm.Message(vm.CHECKPOINT_INFO, 0, vm.EVENT_ID, body)


STOP = vm.Message(vm.STOPPED, 0, vm.EVENT_ID, b"\x10\x08")


def backend() -> tuple[server.Debugger, FakeClient, Notes]:
    notes = Notes()
    dbg = server.Debugger(notes)
    client = FakeClient()
    dbg.client = client  # type: ignore[assignment]
    return dbg, client, notes


def test_hits_and_ignored_hits() -> None:
    dbg, client, notes = backend()
    answer = dbg.breakpoints({"items": [
        {"id": "b1", "address": 0x810, "ignore": 2},
        {"id": "b2", "address": 0x820, "condition": "X == $20"},
        {"id": "b3", "address": 0x830},
    ]})  # fmt: skip
    assert answer == {"numbers": [1, 2, 3], "errors": {}}
    assert ("condition", 2, "X == $20") in client.calls
    assert dbg.addresses == {0x830}  # C steps stop only on the plain ones
    for _ in range(2):  # ignored: resumed at once, nothing told
        dbg.on_event(hit(1))
        dbg.on_event(STOP)
        assert notes.events == []
        assert wait_for(lambda: client.calls[-1] == ("resume",))
        client.calls.append(("-",))
    dbg.on_event(hit(1))
    dbg.on_event(STOP)
    assert notes.events == [{"kind": "stopped", "pc": 0x810, "hits": ["b1"]}]
    assert dbg.hits == {"b1": 3}
    # a step's stop: no hits
    dbg.on_event(STOP)
    assert notes.events[-1] == {"kind": "stopped", "pc": 0x810}
    # replaced: the old ones deleted, the hit counts kept by id
    dbg.breakpoints({"items": [{"id": "b1", "address": 0x810, "ignore": 2}]})
    assert ("delete", 1) in client.calls and dbg.points[4].id == "b1"
    dbg.on_event(hit(4))
    dbg.on_event(STOP)
    assert dbg.hits["b1"] == 4 and notes.events[-1]["hits"] == ["b1"]


def wait_for(cond: Any) -> bool:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_conditions_vice_refuses() -> None:
    dbg, client, _ = backend()
    client.refuse_conditions = True
    answer = dbg.breakpoints({"items": [{"id": "b", "address": 1, "condition": "X == 1"}]})
    assert answer["numbers"] == [] and "did not accept" in answer["errors"]["b"]
    assert ("delete", 1) in client.calls
    answer = dbg.breakpoints({"items": [{"id": "b", "address": 1, "condition": "rm -rf /"}]})
    assert "not allowed" in answer["errors"]["b"]


def test_watchpoints_wait_for_the_program() -> None:
    dbg, client, notes = backend()
    dbg.start_at({"address": 0x080D})
    item = {"id": "w1", "start": 0xD020, "end": 0xD020, "ops": vm.STORE}
    bad = {"id": "w2", "start": 1, "end": 1, "ops": vm.LOAD, "condition": "A ="}
    assert dbg.watchpoints({"items": [item, bad]}) == {"numbers": [], "errors": {"w2": (
        "a condition compares: A == $20, X > 5, @io:$d012 == $30 …")}}  # fmt: skip
    assert client.calls == [("set", 0x080D, None, vm.EXEC)]  # nothing on $D020 yet
    dbg.on_event(hit(1))  # the program's start
    dbg.on_event(STOP)
    assert wait_for(lambda: client.calls[-1] == ("resume",))
    assert ("delete", 1) in client.calls and ("set", 0xD020, 0xD020, vm.STORE) in client.calls
    assert notes.events == [{"kind": "errors", "errors": {"w2": notes.events[0]["errors"]["w2"]}}]
    assert dbg.start_cp is None
    # set at once from now on; ranges and operations clamped
    dbg.watchpoints({"items": [{"id": "w", "start": 0x400, "end": 0x10000, "ops": 99}]})
    assert client.calls[-1] == ("set", 0x400, 0xFFFF, 99 & 7)


@pytest.mark.parametrize(("ignore", "stops"), [(0, True), (1, False)])
def test_a_breakpoint_on_the_start_address_stops(ignore: int, stops: bool) -> None:
    """A user breakpoint on the SYS target: the start checkpoint and it hit together; the
    watchpoints are set and the stop is told (not resumed); its ignore count still holds."""
    dbg, client, notes = backend()
    dbg.start_at({"address": 0x080D})
    dbg.breakpoints({"items": [{"id": "b", "address": 0x080D, "ignore": ignore}]})
    dbg.watchpoints({"items": [{"id": "w", "start": 0xD020, "end": 0xD020, "ops": 2}]})
    dbg.on_event(hit(1))  # the program's start
    dbg.on_event(hit(2))  # the user's breakpoint
    dbg.on_event(STOP)
    assert wait_for(lambda: ("set", 0xD020, 0xD020, vm.STORE) in client.calls)
    if stops:
        assert wait_for(lambda: bool(notes.events))
        assert notes.events == [{"kind": "stopped", "pc": 0x810, "hits": ["b"]}]
        time.sleep(0.05)
        assert ("resume",) not in client.calls and dbg.stops == 1
    else:
        assert wait_for(lambda: client.calls[-1] == ("resume",))
        assert notes.events == []
    assert dbg.hits == {"b": 1} and dbg.start_cp is None and ("delete", 1) in client.calls


def test_a_breakpoint_stop_while_holding_is_told() -> None:
    """A breakpoint the program reaches while breakpoints are re-sent to it: told, not
    resumed; a C step's ``quiet`` is put back afterwards."""
    dbg, client, notes = backend()
    dbg.breakpoints({"items": [{"id": "b", "address": 0x810}]})
    dbg.on_event(vm.Message(vm.RESUMED, 0, vm.EVENT_ID, b"\x10\x08"))
    notes.events.clear()
    client.calls.clear()
    real = client.delete_checkpoint

    def delete_after_a_hit(n: int) -> None:
        dbg.on_event(hit(1))  # the program hit "b" just as the command came
        dbg.on_event(STOP)
        real(n)

    client.delete_checkpoint = delete_after_a_hit  # type: ignore[method-assign]
    dbg.breakpoints({"items": [{"id": "b", "address": 0x810}, {"id": "c", "address": 0x900}]})
    assert notes.events == [{"kind": "stopped", "pc": 0x810, "hits": ["b"]}]
    assert ("resume",) not in client.calls and not dbg.quiet and dbg.held is None
    # an ignored hit while holding: resumed as before
    client.delete_checkpoint = real  # type: ignore[method-assign]
    dbg.breakpoints({"items": [{"id": "b", "address": 0x810, "ignore": 5}]})
    dbg.on_event(vm.Message(vm.RESUMED, 0, vm.EVENT_ID, b"\x10\x08"))
    notes.events.clear()
    number = next(iter(dbg.points))
    client.delete_checkpoint = lambda n: (dbg.on_event(hit(number)), dbg.on_event(STOP), real(n))  # type: ignore[method-assign]
    dbg.breakpoints({"items": [{"id": "b", "address": 0x810, "ignore": 5}]})
    assert notes.events == [] and client.calls[-1] == ("resume",)
    # quiet as it was: a C step's stays on
    client.delete_checkpoint = real  # type: ignore[method-assign]
    dbg.on_event(vm.Message(vm.RESUMED, 0, vm.EVENT_ID, b"\x10\x08"))
    dbg.quiet = True
    dbg.breakpoints({"items": []})
    assert dbg.quiet


def test_breakpoints_wait_for_a_c_step() -> None:
    """Breakpoints sent while a C step runs (request handlers run in a thread pool) wait for
    it: holding's commands would stop and resume the CPU in the middle of the step."""
    dbg, client, _ = backend()
    dbg.on_event(vm.Message(vm.RESUMED, 0, vm.EVENT_ID, b"\x10\x08"))
    done = threading.Event()

    def send() -> None:
        dbg.breakpoints({"items": [{"id": "b", "address": 0x900}]})
        done.set()

    with dbg.exclusive:  # what a C step holds
        threading.Thread(target=send, daemon=True).start()
        assert not done.wait(0.2)
        assert client.calls == []
    assert done.wait(2) and ("set", 0x900, 0x900, vm.EXEC) in client.calls


def test_changes_while_the_program_runs() -> None:
    """VICE stops the program for a command: that stop is not told, the program goes on."""
    dbg, client, notes = backend()
    dbg.on_event(vm.Message(vm.RESUMED, 0, vm.EVENT_ID, b"\x10\x08"))
    assert dbg.running and notes.events == [{"kind": "resumed", "pc": 0x810}]
    real = client.set_checkpoint

    def set_and_stop(*a: Any) -> int:
        dbg.on_event(STOP)  # what VICE sends when the command arrives
        return real(*a)

    client.set_checkpoint = set_and_stop  # type: ignore[method-assign]
    dbg.breakpoints({"items": [{"id": "b", "address": 0x900}]})
    assert notes.events == [{"kind": "resumed", "pc": 0x810}]  # no stop told
    assert client.calls[-2:] == [("call", vm.PING), ("resume",)] and not dbg.quiet
    # stopped: nothing to hold
    client.calls.clear()
    dbg.watchpoints({"items": [{"id": "w", "start": 1, "end": 1, "ops": 2}]})
    assert ("resume",) not in client.calls


def test_basic_line_breakpoints_count_hits() -> None:
    """BASIC line checkpoints are points too: hit counts by id, ignored hits resumed at
    once; a user's condition is refused (reported) and that point left out, so it never
    stops unconditionally; the error checkpoint is not a point."""
    dbg, client, notes = backend()
    answer = dbg.basic_breakpoints({"items": [
        {"line": 40, "id": "b40", "ignore": 1},
        {"line": 20, "id": "b20", "condition": "A == 1"},
        {"line": 40, "id": "dup"},
    ], "errors": True})  # fmt: skip
    assert answer["numbers"] == [1, 2]
    assert set(answer["errors"]) == {"b20"} and "no condition" in answer["errors"]["b20"]
    assert not any("$14" in str(c) for c in client.calls)  # no checkpoint for line 20
    assert ("condition", 1, "(@cpu:$39 == $28) && (@cpu:$3a == $00)") in client.calls
    assert ("condition", 2, "@cpu:$3a != $ff") in client.calls
    assert dbg.points[1] == server.Point("b40", 1) and 2 not in dbg.points
    dbg.on_event(hit(1))
    dbg.on_event(STOP)  # ignored
    assert notes.events == [] and wait_for(lambda: client.calls[-1] == ("resume",))
    dbg.on_event(hit(1))
    dbg.on_event(STOP)
    assert notes.events == [{"kind": "stopped", "pc": 0x810, "hits": ["b40"]}]
    assert dbg.hits["b40"] == 2
    dbg.on_event(hit(2))  # a BASIC error: told, no point
    dbg.on_event(STOP)
    assert notes.events[-1] == {"kind": "stopped", "pc": 0x810}
    # replaced: every old one deleted; the old form (lines) still works
    client.calls.clear()
    assert dbg.basic_breakpoints({"lines": [10]})["numbers"] == [3]
    assert {("delete", 1), ("delete", 2)} <= set(client.calls)
    assert dbg.points[3].id == "basic:10" and dbg.basic_error is None


def test_no_basic_memory_read_while_the_program_runs() -> None:
    """A memory read would stop a running program: ``basic_memory`` reads nothing then."""
    dbg, client, notes = backend()
    dbg.on_event(vm.Message(vm.RESUMED, 0, vm.EVENT_ID, b"\x10\x08"))
    assert dbg.basic_memory() == {"running": True}
    assert client.calls == [] and notes.events == [{"kind": "resumed", "pc": 0x810}]


def test_a_new_connection_forgets_the_old_vices_checkpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dbg, client, _ = backend()
    dbg.basic_breakpoints({"lines": [10], "errors": True})
    dbg.temporary = [7]
    old = client

    class NewClient(FakeClient):
        def register_names(self) -> dict[int, str]:
            return {}

        def banks(self) -> dict[str, int]:
            return {}

    new = NewClient()
    closed: list[Any] = []
    old.close = lambda: closed.append(old)  # type: ignore[attr-defined]
    monkeypatch.setattr(vm.Client, "connect", lambda *a, **kw: new)
    dbg.server.cancelled = lambda: False  # type: ignore[attr-defined]
    dbg.connect({"port": 6502})
    assert closed == [old] and dbg.client is new
    assert dbg.basic == [] and dbg.basic_error is None and dbg.temporary == []
    dbg.basic_breakpoints({"lines": [20]})
    assert not any(c[0] == "delete" for c in new.calls)  # nothing of the old VICE's


def test_an_old_connections_closed_event_does_not_end_the_new_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``connect`` closes the earlier connection; its reader then reports ``closed``, which
    must not reach the editor as the end of the new session."""
    dbg, _, notes = backend()
    dbg.client = None
    readers: list[Any] = []

    class NewClient(FakeClient):
        def register_names(self) -> dict[int, str]:
            return {}

        def banks(self) -> dict[str, int]:
            return {}

        def close(self) -> None:
            self.closed = True

    def connect(host: str, port: int, on_event: Any, **kw: Any) -> NewClient:
        readers.append(on_event)
        return NewClient()

    monkeypatch.setattr(vm.Client, "connect", connect)
    dbg.server.cancelled = lambda: False  # type: ignore[attr-defined]
    closed = vm.Message(-1, 0, vm.EVENT_ID, b"")
    dbg.connect({"port": 6502})
    dbg.connect({"port": 6503})
    readers[0](closed)  # the first connection's reader, after close()
    readers[0](STOP)
    assert notes.events == []
    readers[1](closed)
    assert notes.events == [{"kind": "closed"}]


def test_poke_checks() -> None:
    dbg, client, _ = backend()
    dbg.banks = {"cpu": 0}
    dbg.poke({"address": 0xD020, "bytes": [2]})
    assert client.calls[-1] == ("poke", 0xD020, b"\x02", 0)
    for bad in [{"address": 0xD020, "bytes": [256]}, {"address": 0xFFFF, "bytes": [1, 2]},
                {"address": 0, "bytes": []}, {"address": 0, "bytes": "02"},
                {"address": -1, "bytes": [0]}, {"address": 0, "bytes": [0] * 257}]:  # fmt: skip
        with pytest.raises(Notes.Error):
            dbg.poke(bad)


def test_run_to_sets_its_own_temporary_checkpoint() -> None:
    dbg, client, _ = backend()
    dbg.run_to({"address": 0x10813})
    assert client.calls == [("set", 0x0813, None, vm.EXEC), ("resume",)]
    assert dbg.temporary == [1]
    dbg.clear_temporary()
    assert client.calls[-1] == ("delete", 1)


# -- the VIC ----------------------------------------------------------------------------------


class Memory:
    """64 K of RAM, the I/O registers and a character ROM, for :func:`vic.snapshot`."""

    def __init__(self) -> None:
        self.ram = bytearray(0x10000)
        self.io = bytearray(0x10000)
        self.rom = bytearray(0x10000)
        self.reads: list[tuple[str, int, int]] = []
        self.io[0xD011], self.io[0xD016], self.io[0xD018] = 0x1B, 0xC8, 0x15
        self.io[0xD020], self.io[0xD021] = 14, 6
        self.io[0xDD00] = 0x97  # bank 0

    def read(self, bank: str, address: int, length: int) -> bytes:
        self.reads.append((bank, address, length))
        mem = {"ram": self.ram, "io": self.io, "rom": self.rom}[bank]
        return bytes(mem[address : address + length])


H = [0x66, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x66, 0x00]


def cell(pic: bytes | bytearray, col: int, row: int) -> list[bytes]:
    out = []
    for r in range(8):
        at = (vic.TOP + row * 8 + r) * vic.WIDTH + vic.LEFT + col * 8
        out.append(bytes(pic[at : at + 8]))
    return out


def hires(rows: list[int], fg: int, bg: int) -> list[bytes]:
    return [bytes(fg if b & (0x80 >> i) else bg for i in range(8)) for b in rows]


def test_text_from_the_character_rom() -> None:
    m = Memory()
    m.rom[0xD000 + 8 * 8 : 0xD000 + 9 * 8] = bytes(H)  # H in the ROM
    m.ram[0x0400] = 8
    m.io[0xD800] = 1
    snap = vic.snapshot(m.read)
    assert snap.rom_charset() and ("rom", 0xD000, 0x800) in m.reads
    pic, _ = vic.render(snap)
    assert len(pic) == vic.WIDTH * vic.HEIGHT and pic[0] == 14
    assert cell(pic, 0, 0) == hires(H, 1, 6)
    assert cell(pic, 1, 0) == hires([0] * 8, 1, 6)
    info = dict(vic.describe(snap, {"LIN": 42, "CYC": 7}))
    assert info["Mode"] == "standard text"
    assert info["Screen ($D018)"] == "$0400, charset $1000 (character ROM)"
    assert info["$D011"].startswith("$1B: Y scroll 3, 25 rows, display on, bitmap off")
    assert info["$D016"] == "$C8: X scroll 0, 40 columns, multicolour off"
    assert info["Raster"] == "line 42, cycle 7"
    assert info["Border / background"] == "14 light blue / 6 blue"


def test_a_charset_in_ram_of_another_bank() -> None:
    m = Memory()
    m.io[0xDD00] = 0x96  # bank 1: $4000
    m.io[0xD018] = 0x1C  # screen +$0400, charset +$3000
    m.ram[0x7000 + 3 * 8 : 0x7000 + 4 * 8] = bytes(H)
    m.ram[0x4400 + 41] = 3  # row 1, column 1
    m.io[0xD800 + 41] = 2
    snap = vic.snapshot(m.read)
    assert snap.bank == 1 and not snap.rom_charset()
    assert ("ram", 0x7000, 0x800) in m.reads and ("ram", 0x4400, 0x400) in m.reads
    assert cell(vic.render(snap)[0], 1, 1) == hires(H, 2, 6)
    assert dict(vic.describe(snap))["Screen ($D018)"] == "$4400, charset $7000 (RAM)"


def test_the_character_rom_inside_a_read() -> None:
    """A bitmap at $0000 of bank 0 has the character ROM where the VIC reads $1000-$1FFF."""
    m = Memory()
    reads = vic.vic_read(m.read, 0, 0x0F00, 0x1200)
    assert len(reads) == 0x1200
    assert m.reads == [("ram", 0x0F00, 0x100), ("rom", 0xD000, 0x1000), ("ram", 0x2000, 0x100)]
    m.reads.clear()
    vic.vic_read(m.read, 3, 0x3FF0, 0x20)  # wraps inside the bank
    assert m.reads == [("ram", 0xFFF0, 0x10), ("ram", 0xC000, 0x10)]


def test_multicolour_and_extended_colour_text() -> None:
    m = Memory()
    m.io[0xD016] = 0xD8  # multicolour
    m.io[0xD022], m.io[0xD023] = 2, 5
    m.rom[0xD000 + 8 : 0xD000 + 16] = bytes([0b00011011] * 8)  # pairs 00 01 10 11
    m.ram[0x400], m.ram[0x401] = 1, 1
    m.io[0xD800], m.io[0xD801] = 8 + 7, 7  # multicolour cell (yellow), hires cell
    pic, fg = vic.render(vic.snapshot(m.read))
    assert cell(pic, 0, 0)[0] == bytes([6, 6, 2, 2, 5, 5, 7, 7])
    assert cell(pic, 1, 0)[0] == bytes([6, 6, 6, 7, 7, 6, 7, 7])
    assert fg[:8] == bytes([0, 0, 0, 0, 1, 1, 1, 1])  # 10 and 11 are foreground
    m = Memory()
    m.io[0xD011] = 0x5B  # ECM
    m.io[0xD024] = 9
    m.ram[0x400] = 0xC0 | 1  # character 1 on background 3
    m.io[0xD800] = 1
    pic, _ = vic.render(vic.snapshot(m.read))
    assert cell(pic, 0, 0)[0] == bytes([9] * 8)
    m.io[0xD016] = 0xD8  # ECM + multicolour: invalid, black
    snap = vic.snapshot(m.read)
    assert snap.mode == "invalid (black)" and cell(vic.render(snap)[0], 0, 0)[0] == bytes(8)


def test_bitmaps() -> None:
    m = Memory()
    m.io[0xD011], m.io[0xD018] = 0x3B, 0x18  # bitmap at $2000, screen at $0400
    m.ram[0x2000] = 0xF0
    m.ram[0x0400] = 0x21  # 1 = white, 0 = red
    snap = vic.snapshot(m.read)
    assert snap.mode == "hires bitmap" and ("ram", 0x2000, 0x1000) in m.reads
    assert cell(vic.render(snap)[0], 0, 0)[0] == bytes([2] * 4 + [1] * 4)
    m.io[0xD016] = 0xD8
    m.ram[0x2000] = 0b00011011
    m.io[0xD800] = 5
    snap = vic.snapshot(m.read)
    assert snap.mode == "multicolour bitmap"
    assert cell(vic.render(snap)[0], 0, 0)[0] == bytes([6, 6, 2, 2, 1, 1, 5, 5])
    assert dict(vic.describe(snap))["Screen ($D018)"] == "$0400, bitmap $2000"


def test_border_scroll_and_display_off() -> None:
    m = Memory()
    m.rom[0xD000 + 8 : 0xD000 + 16] = bytes([0xFF] * 8)
    m.ram[0x400] = 1
    m.io[0xD800] = 1
    m.io[0xD011], m.io[0xD016] = 0x13, 0xC2  # 24 rows, Y scroll 3; 38 columns, X scroll 2
    pic, _ = vic.render(vic.snapshot(m.read))
    top = vic.TOP * vic.WIDTH + vic.LEFT
    assert pic[top + 10] == 14  # the 24-row border covers the first 4 lines
    row4 = (vic.TOP + 4) * vic.WIDTH + vic.LEFT
    assert pic[row4 : row4 + 12] == bytes([14] * 7 + [1, 1, 1, 6, 6])  # 38 columns, X scroll
    m.io[0xD011] = 0x0B  # display off
    pic, _ = vic.render(vic.snapshot(m.read))
    assert set(pic) == {14}


def test_sprites() -> None:
    m = Memory()
    m.io[0xD015] = 0b11
    m.io[0xD000], m.io[0xD001] = 24, 50  # sprite 0 at the display's top left
    m.io[0xD002], m.io[0xD003], m.io[0xD010] = 0, 60, 0b10  # sprite 1 at x 256
    m.io[0xD027], m.io[0xD028] = 7, 3
    m.io[0xD01D] = 0b1  # sprite 0 twice as wide
    m.ram[0x07F8], m.ram[0x07F9] = 0x80, 0x81  # data at $2000, $2040
    m.ram[0x2000] = 0x80  # one pixel at the top left
    m.ram[0x2040 : 0x2040 + 63] = b"\xff" * 63
    snap = vic.snapshot(m.read)
    assert set(snap.sprites) == {0, 1}
    pic, _ = vic.render(snap)
    at = vic.TOP * vic.WIDTH + vic.LEFT
    assert pic[at : at + 3] == bytes([7, 7, 6])
    info = vic.sprite_info(snap)
    assert info[1] | {} == {"n": 1, "enabled": True, "x": 256, "y": 60, "color": 3,
                            "multicolor": False, "expand_x": False, "expand_y": False,
                            "behind": False, "pointer": 0x81, "address": 0x2040}  # fmt: skip
    x1 = vic.LEFT + 256 - 24
    assert pic[(vic.TOP + 10) * vic.WIDTH + x1] == 3
    # behind the foreground: the character's set pixels win
    m.rom[0xD000:0xD008] = b"\xff" * 8
    m.io[0xD800] = 1
    m.io[0xD01B] = 0b1
    pic, _ = vic.render(vic.snapshot(m.read))
    assert pic[at] == 1
    assert len(vic.sprite_info(vic.snapshot(m.read))) == 8


def test_render_is_quick() -> None:
    m = Memory()
    for i in range(1000):
        m.ram[0x400 + i] = i & 0xFF
    m.io[0xD015] = 0xFF
    t = time.perf_counter()
    vic.render(vic.snapshot(m.read))
    assert time.perf_counter() - t < 1.0


# -- watchpoints: expressions, symbols, the access ---------------------------------------------


SYMS = wt.parse_labels(
    "al C:d020 .border\nal C:080d .start\nal 000900 .counter\nnonsense\nal C:zzzz .bad\n"
)


def test_labels() -> None:
    assert SYMS.addresses == {".border": 0xD020, ".start": 0x080D, ".counter": 0x0900}
    SYMS.sizes[".counter"] = 2
    assert SYMS.find("border") == (0xD020, 1) and SYMS.find("BORDER") == (0xD020, 1)
    assert SYMS.find(".start") == (0x080D, 1) and SYMS.find("nope") is None


class CountedNames(wt.Names):
    """Counts the scans of every name (iterations)."""

    scans = 0

    def __iter__(self) -> Iterator[str]:
        self.scans += 1
        return super().__iter__()


def test_loose_lookups_use_an_index() -> None:
    """Case and ``.`` / ``_`` are folded through an index built once (not a scan of every
    label per lookup); the first name in the file wins; names added later are found."""
    names = CountedNames({f".l{i}": i & 0xFFFF for i in range(1000)})
    syms = wt.Symbols(names)
    assert syms.addresses is names
    syms.addresses["_Counter"] = 0x0900
    syms.addresses[".counter"] = 0x0A00  # the same folded name: the first one wins
    syms.sizes["_Counter"] = 2
    assert syms.find("L999") == (999, 1)
    index = syms.folded()
    for _ in range(1000):
        assert syms.find("COUNTER") == (0x0900, 2)
    assert names.scans == 1  # the index, built once
    assert syms.folded() is index  # not rebuilt
    syms.addresses["late"] = 0x1234
    assert syms.find("LATE") == (0x1234, 1) and syms.find("nope") is None
    assert names.scans == 2


def test_a_replaced_name_is_found() -> None:
    """The index follows every change of the names, not only their number."""
    syms = wt.Symbols({".border": 0xD020, ".other": 0x1000})
    assert syms.find("BORDER") == (0xD020, 1) and syms.find("BACKGROUND") is None
    del syms.addresses[".border"]
    syms.addresses[".Background"] = 0xD021  # as many names as before
    assert syms.find("BACKGROUND") == (0xD021, 1) and syms.find("BORDER") is None
    syms.addresses.pop(".Background")
    syms.addresses.update({"_Background": 0xD021})
    assert syms.find("background") == (0xD021, 1)
    syms.addresses = {"_frame": 0x0800}  # a plain dict assigned later
    assert syms.find("FRAME") == (0x0800, 1) and syms.find("background") is None
    # a labels file parsed into existing symbols
    wt.parse_labels("al C:0900 .fresh\n", syms)
    assert syms.find("FRESH") == (0x0900, 1)


@pytest.mark.parametrize(
    ("text", "want"),
    [("$D020", (0xD020, 0xD020)), ("53280", (0xD020, 0xD020)), ("0xd020", (0xD020, 0xD020)),
     ("$0400-$07E7", (0x400, 0x7E7)), ("$0400..$07e7", (0x400, 0x7E7)),
     ("border", (0xD020, 0xD020)), ("border+1", (0xD021, 0xD021)),
     ("counter", (0x900, 0x901)), ("start-$0810", (0x80D, 0x810)), ("%1010", (10, 10))],
)  # fmt: skip
def test_expressions(text: str, want: tuple[int, int]) -> None:
    assert wt.parse_expr(text, SYMS) == want


@pytest.mark.parametrize(
    ("text", "error"),
    [("", ValueError), ("$10000", ValueError), ("$0500-$0400", ValueError),
     ("x" * 65, ValueError), ("lda #1", ValueError), ("border+q", ValueError),
     ("missing", LookupError), ("$zz", ValueError), ("-" * 40, ValueError)],
)  # fmt: skip
def test_bad_expressions(text: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        wt.parse_expr(text, SYMS)


def test_ops() -> None:
    assert wt.ops_from_text("w") == wt.WRITE and wt.ops_from_text("rw") == 3
    assert wt.ops_from_text("x") == wt.EXEC and wt.ops_text(7) == "RWX"
    for bad in ["", "q", "rwxr", "W"]:
        with pytest.raises(ValueError):
            wt.ops_from_text(bad)


def test_sys_address() -> None:
    prg = bytes.fromhex("01080c080a009e32303631000000a200")
    assert wt.sys_address(prg) == 2061
    assert wt.sys_address(bytes.fromhex("01080c080a009e20283439313532290000")) == 49152
    assert wt.sys_address(b"\x00\xc0\xa9\x00") is None  # no BASIC line
    assert wt.sys_address(bytes.fromhex("01080c080a00992231220000")) is None  # PRINT
    assert wt.sys_address(bytes.fromhex("01080c080a009e39393939390000")) is None


def test_the_access_a_watchpoint_stopped_for() -> None:
    regs = {"X": 0x10, "Y": 0x02}
    zp = bytearray(256)
    zp[0xFB], zp[0xFC] = 0x00, 0x04
    # STX $D020 ends at the PC
    assert wt.find_access(bytes.fromhex("8e20d0"), 0x0813, regs, b"", 0xD020, 0xD020, 2) == (
        wt.Access(0x0810, "STX $d020", 0xD020, "write")
    )
    # LDA ($FB),Y: through the zero page pointer
    acc = wt.find_access(bytes.fromhex("eab1fb"), 0x0900, regs, bytes(zp), 0x400, 0x7E7, 1)
    assert acc == wt.Access(0x08FE, "LDA ($fb),Y", 0x0402, "read")
    # INC $D020,X: read and write, indexed
    acc = wt.find_access(bytes.fromhex("fe10d0"), 0x0900, regs, b"", 0xD020, 0xD020, 3)
    assert acc is not None and acc.kind == "read+write" and acc.address == 0xD020
    # an execute watchpoint stops at the instruction
    assert wt.find_access(b"", 0x0810, regs, b"", 0x0810, 0x0812, 4) == wt.Access(
        0x0810, "", 0x0810, "execute"
    )
    # nothing before PC that touches the range (a JSR's stack write, an interrupt)
    assert wt.find_access(bytes.fromhex("201000"), 0x0900, regs, b"", 0xD020, 0xD020, 2) is None
    assert wt.find_access(b"", 0x0900, regs, b"", 0xD020, 0xD020, 2) is None
    # (zp,X) without the zero page: unknown
    assert wt.find_access(bytes.fromhex("eaa1fb"), 0x900, regs, b"", 0, 0xFFFF, 1) is None
