"""A client for VICE's binary monitor (``-binarymonitor``, VICE 3.5+; API version 2).

Requests: STX (0x02), API version, body length (u32), request id (u32), command, body.
Responses / events: STX, API version, body length (u32), type, error code, request id (u32;
0xFFFFFFFF for events), body. Little endian throughout. Events seen while the program
runs: 0x62 *stopped* (PC), 0x63 *resumed* (PC), 0x11 a checkpoint was hit, 0x31 the
registers (sent when it stops). Python 3.10+ syntax, standard library only.

Checkpoints (``0x12``): start and end address, stop when hit, enabled, the CPU operations
that trigger it (load 1, store 2, exec 4 — a mask), temporary; VICE stops *after* the
instruction that read or wrote a watched address, *before* an executed one. A condition
(``0x22``) is an expression of VICE's monitor, checked by VICE at each hit: registers ``A X
Y PC SP``, ``RL`` (raster line), ``CY`` (cycle in the line), memory ``@cpu:$d012``, numbers
(``$20``, ``%0010``; a plain number is hexadecimal), ``== != < > <= >=``, ``&&``, ``||`` and
parentheses. Measured on VICE 3.10: ``.A``, ``FL`` and bitwise ``&`` are refused.
"""

from __future__ import annotations

import contextlib
import socket
import struct
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

STX = 0x02
API = 0x02
EVENT_ID = 0xFFFFFFFF
# commands
MEMORY_GET, MEMORY_SET = 0x01, 0x02
CHECKPOINT_SET, CHECKPOINT_DELETE, CHECKPOINT_TOGGLE = 0x12, 0x13, 0x15
CONDITION_SET = 0x22
REGISTERS_GET, REGISTERS_SET = 0x31, 0x32
ADVANCE, EXECUTE_UNTIL_RETURN = 0x71, 0x73
PING, BANKS_AVAILABLE, REGISTERS_AVAILABLE = 0x81, 0x82, 0x83
EXIT, QUIT, RESET, AUTOSTART = 0xAA, 0xBB, 0xCC, 0xDD
# events
CHECKPOINT_INFO, STOPPED, RESUMED, JAM = 0x11, 0x62, 0x63, 0x61
# checkpoint operations (a mask)
LOAD, STORE, EXEC = 0x01, 0x02, 0x04
# a condition: at most this long, of these characters (VICE's grammar; see the docstring)
MAX_CONDITION = 80
CONDITION_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789$%@:()=!<>&| _"
)
MAX_POKE = 256


class MonitorError(Exception):
    pass


@dataclass(frozen=True)
class Message:
    type: int
    error: int
    request: int
    body: bytes


def encode(request_id: int, command: int, body: bytes = b"") -> bytes:
    return struct.pack("<BBIIB", STX, API, len(body), request_id, command) + body


def decode(buffer: bytes) -> tuple[Message | None, bytes]:
    """One message from the front of ``buffer`` and the rest (None: not complete yet)."""
    if len(buffer) < 12:
        return None, buffer
    stx, _api, length, typ, err, req = struct.unpack("<BBIBBI", buffer[:12])
    if stx != STX:
        raise MonitorError(f"bad start byte {stx:#x}")
    if len(buffer) < 12 + length:
        return None, buffer
    return Message(typ, err, req, buffer[12 : 12 + length]), buffer[12 + length :]


def check_condition(text: str) -> str:
    """``text`` stripped, if it may go to VICE as a checkpoint condition; ValueError
    otherwise. Only VICE's grammar characters, at most :data:`MAX_CONDITION` long, balanced
    parentheses, a comparison in it; VICE checks the rest (and refuses what it cannot
    parse)."""
    text = text.strip()
    if not text:
        return ""
    if len(text) > MAX_CONDITION:
        raise ValueError(f"a condition may have at most {MAX_CONDITION} characters")
    bad = sorted({ch for ch in text if ch not in CONDITION_CHARS})
    if bad:
        raise ValueError(f"not allowed in a condition: {' '.join(repr(ch) for ch in bad)}")
    depth = 0
    for ch in text:
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth < 0:
            break
    if depth != 0:
        raise ValueError("unbalanced parentheses")
    if not any(o in text for o in ("==", "!=", "<", ">")):
        raise ValueError("a condition compares: A == $20, X > 5, @io:$d012 == $30 …")
    return text


def encode_checkpoint(
    start: int,
    end: int,
    op: int = EXEC,
    *,
    stop: bool = True,
    enabled: bool = True,
    temporary: bool = False,
) -> bytes:
    """The body of a *checkpoint set*."""
    if not (0 <= start <= end <= 0xFFFF):
        raise ValueError(f"bad checkpoint range {start:#x}-{end:#x}")
    if not 1 <= op <= 7:
        raise ValueError(f"bad checkpoint operation {op}")
    return struct.pack("<HHBBBB", start, end, int(stop), int(enabled), op, int(temporary))


def encode_condition(number: int, text: str) -> bytes:
    raw = check_condition(text).encode("ascii")
    return struct.pack("<IB", number, len(raw)) + raw


def encode_memory_set(start: int, data: bytes, bank: int = 0) -> bytes:
    if not data or len(data) > MAX_POKE or not 0 <= start <= 0xFFFF - len(data) + 1:
        raise ValueError("bad memory write")
    return struct.pack("<BHHBH", 0, start, start + len(data) - 1, 0, bank) + data


@dataclass(frozen=True)
class Checkpoint:
    """A *checkpoint info* (the answer to a set, or the event of a hit: ``hit``)."""

    number: int
    hit: bool
    start: int
    end: int
    stop: bool
    enabled: bool
    op: int
    temporary: bool
    hits: int
    ignore: int
    condition: bool


def parse_checkpoint(body: bytes) -> Checkpoint:
    if len(body) < 22:
        raise MonitorError("short checkpoint info")
    n, hit, start, end, stop, enabled, op, temp, hits, ignore, cond = struct.unpack(
        "<IBHHBBBBIIB", body[:22]
    )
    return Checkpoint(n, bool(hit), start, end, bool(stop), bool(enabled), op, bool(temp),
                      hits, ignore, bool(cond))  # fmt: skip


def _count(body: bytes, what: str) -> int:
    """The item count a list answer starts with; MonitorError when the body is too short."""
    if len(body) < 2:
        raise MonitorError(f"short {what} answer")
    return struct.unpack("<H", body[:2])[0]


def parse_memory(body: bytes) -> bytes:
    """*memory get*: the bytes; MonitorError when the body is shorter than its length."""
    length = _count(body, "memory")
    if len(body) < 2 + length:
        raise MonitorError(f"short memory answer ({len(body) - 2} of {length} bytes)")
    return body[2 : 2 + length]


def parse_banks(body: bytes) -> dict[str, int]:
    """*banks available*: name → bank id (``cpu``, ``ram``, ``rom``, ``io``, ``cart`` …)."""
    count = _count(body, "banks")
    out: dict[str, int] = {}
    i = 2
    for _ in range(count):
        if i + 4 > len(body):
            break
        size = body[i]
        (bank,) = struct.unpack("<H", body[i + 1 : i + 3])
        name_len = body[i + 3]
        if i + 4 + name_len > len(body):
            break
        name = body[i + 4 : i + 4 + name_len].decode("ascii", errors="replace")
        out.setdefault(name, bank)
        i += size + 1
    return out


def parse_registers(body: bytes, names: dict[int, str]) -> dict[str, int]:
    count = _count(body, "registers")
    out: dict[str, int] = {}
    i = 2
    for _ in range(count):
        if i + 4 > len(body):
            raise MonitorError("short registers answer")
        size = body[i]
        reg = body[i + 1]
        (value,) = struct.unpack("<H", body[i + 2 : i + 4])
        out[names.get(reg, str(reg))] = value
        i += size + 1
    return out


def parse_register_names(body: bytes) -> dict[int, str]:
    count = _count(body, "register names")
    out: dict[int, str] = {}
    i = 2
    for _ in range(count):
        if i + 4 > len(body):
            raise MonitorError("short register names answer")
        size = body[i]
        reg, _bits, name_len = body[i + 1], body[i + 2], body[i + 3]
        out[reg] = body[i + 4 : i + 4 + name_len].decode("ascii", errors="replace")
        i += size + 1
    return out


class Client:
    """One connection. :meth:`call` sends a command and waits for its response; events go
    to ``on_event(message)`` from the reader thread."""

    def __init__(self, sock: socket.socket, on_event: Callable[[Message], None]) -> None:
        self.sock = sock
        self.on_event = on_event
        self.lock = threading.Lock()
        self.send_lock = threading.Lock()  # an automatic resume may send from another thread
        self.next_id = 0
        self.waiting: dict[int, tuple[threading.Event, list[Message]]] = {}
        self.closed = False
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    @classmethod
    def connect(cls, host: str, port: int, on_event: Callable[[Message], None],
                timeout: float = 5.0) -> Client:  # fmt: skip
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(None)
        return cls(sock, on_event)

    def _read(self) -> None:
        buf = b""
        try:
            while True:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while True:
                    msg, buf = decode(buf)
                    if msg is None:
                        break
                    self._dispatch(msg)
        except (OSError, MonitorError):
            pass
        self.closed = True
        with self.lock:
            waiting = list(self.waiting.values())
        for event, _ in waiting:
            event.set()
        self.on_event(Message(-1, 0, EVENT_ID, b""))  # the connection is gone

    def _dispatch(self, msg: Message) -> None:
        if msg.request != EVENT_ID:
            with self.lock:
                slot = self.waiting.get(msg.request)
            if slot is not None:
                slot[1].append(msg)
                slot[0].set()
                return
        self.on_event(msg)

    def call(self, command: int, body: bytes = b"", timeout: float = 5.0) -> Message:
        if self.closed:
            raise MonitorError("VICE closed the monitor connection")
        event = threading.Event()
        box: list[Message] = []
        with self.lock:
            self.next_id = (self.next_id + 1) % 0x7FFFFFFF
            rid = self.next_id
            self.waiting[rid] = (event, box)
        try:
            with self.send_lock:
                self.sock.sendall(encode(rid, command, body))
            if not event.wait(timeout) or not box:
                raise MonitorError(f"no answer from VICE to command {command:#04x}")
        finally:
            with self.lock:
                self.waiting.pop(rid, None)
        msg = box[0]
        if msg.error:
            raise MonitorError(f"VICE refused command {command:#04x} (error {msg.error:#04x})")
        return msg

    def close(self) -> None:
        self.closed = True
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()

    # -- commands -----------------------------------------------------------------------------
    def register_names(self) -> dict[int, str]:
        return parse_register_names(self.call(REGISTERS_AVAILABLE, b"\x00").body)

    def registers(self, names: dict[int, str]) -> dict[str, int]:
        return parse_registers(self.call(REGISTERS_GET, b"\x00").body, names)

    def banks(self) -> dict[str, int]:
        return parse_banks(self.call(BANKS_AVAILABLE).body)

    def memory(self, start: int, end: int, bank: int = 0) -> bytes:
        body = self.call(MEMORY_GET, struct.pack("<BHHBH", 0, start, end, 0, bank)).body
        return parse_memory(body)

    def set_memory(self, start: int, data: bytes, bank: int = 0) -> None:
        self.call(MEMORY_SET, encode_memory_set(start, data, bank))

    def set_checkpoint(self, address: int, end: int | None = None, op: int = EXEC) -> int:
        """A checkpoint (never VICE's *temporary* ones: on 3.10 the program ran on after
        such a stop; the debugger deletes its own temporary ones)."""
        body = self.call(
            CHECKPOINT_SET, encode_checkpoint(address, address if end is None else end, op)
        ).body
        return parse_checkpoint(body).number

    def set_condition(self, number: int, text: str) -> None:
        """A condition on a checkpoint, in the monitor's syntax: ``(@cpu:$39 == $0a) &&
        (@cpu:$3a == $00)`` (VICE 3.10 needs the parentheses around each comparison);
        checked by :func:`check_condition` (ValueError)."""
        self.call(CONDITION_SET, encode_condition(number, text))

    def delete_checkpoint(self, number: int) -> None:
        self.call(CHECKPOINT_DELETE, struct.pack("<I", number))

    def autostart(self, path: str, run: bool = True) -> None:
        name = path.encode("utf-8")
        self.call(
            AUTOSTART, struct.pack("<BHB", 1 if run else 0, 0, len(name)) + name, timeout=15.0
        )

    def resume(self) -> None:
        self.call(EXIT)

    def pause(self) -> None:
        self.call(PING)  # any command stops the CPU in the monitor

    def step(self, over: bool = False, count: int = 1) -> None:
        self.call(ADVANCE, struct.pack("<BH", 1 if over else 0, count))

    def step_out(self) -> None:
        self.call(EXECUTE_UNTIL_RETURN)

    def quit(self) -> None:
        with contextlib.suppress(MonitorError):
            self.call(QUIT, timeout=2.0)


def stopped_pc(msg: Message) -> int | None:
    if msg.type in (STOPPED, RESUMED, JAM) and len(msg.body) >= 2:
        (pc,) = struct.unpack("<H", msg.body[:2])
        return pc
    return None


def describe_event(msg: Message, names: dict[int, str]) -> dict[str, Any] | None:
    """An event as JSON data for the editor: ``{kind, pc?, registers?}`` — kind stopped,
    resumed, jam, registers or closed."""
    if msg.type == -1:
        return {"kind": "closed"}
    if msg.type == STOPPED:
        return {"kind": "stopped", "pc": stopped_pc(msg)}
    if msg.type == RESUMED:
        return {"kind": "resumed", "pc": stopped_pc(msg)}
    if msg.type == JAM:
        return {"kind": "jam", "pc": stopped_pc(msg)}
    if msg.type == REGISTERS_GET:
        return {"kind": "registers", "registers": parse_registers(msg.body, names)}
    if msg.type == CHECKPOINT_INFO and len(msg.body) >= 22:
        cp = parse_checkpoint(msg.body)
        return {"kind": "checkpoint", "number": cp.number, "hit": cp.hit}
    return None
