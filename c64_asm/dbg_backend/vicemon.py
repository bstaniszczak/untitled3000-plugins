"""A client for VICE's binary monitor (``-binarymonitor``, VICE 3.5+; API version 2).

Requests: STX (0x02), API version, body length (u32), request id (u32), command, body.
Responses / events: STX, API version, body length (u32), type, error code, request id (u32;
0xFFFFFFFF for events), body. Little endian throughout. Events seen while the program
runs: 0x62 *stopped* (PC), 0x63 *resumed* (PC), 0x11 a checkpoint was hit, 0x31 the
registers (sent when it stops). Python 3.10+ syntax, standard library only.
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
CHECKPOINT_SET, CHECKPOINT_DELETE = 0x12, 0x13
CONDITION_SET = 0x22
REGISTERS_GET, REGISTERS_SET = 0x31, 0x32
ADVANCE, EXECUTE_UNTIL_RETURN = 0x71, 0x73
PING, REGISTERS_AVAILABLE = 0x81, 0x83
EXIT, QUIT, RESET, AUTOSTART = 0xAA, 0xBB, 0xCC, 0xDD
# events
CHECKPOINT_INFO, STOPPED, RESUMED, JAM = 0x11, 0x62, 0x63, 0x61
EXEC = 0x04  # checkpoint operation: execution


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


def parse_registers(body: bytes, names: dict[int, str]) -> dict[str, int]:
    (count,) = struct.unpack("<H", body[:2])
    out: dict[str, int] = {}
    i = 2
    for _ in range(count):
        size = body[i]
        reg = body[i + 1]
        (value,) = struct.unpack("<H", body[i + 2 : i + 4])
        out[names.get(reg, str(reg))] = value
        i += size + 1
    return out


def parse_register_names(body: bytes) -> dict[int, str]:
    (count,) = struct.unpack("<H", body[:2])
    out: dict[int, str] = {}
    i = 2
    for _ in range(count):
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

    def memory(self, start: int, end: int) -> bytes:
        body = self.call(MEMORY_GET, struct.pack("<BHHBH", 0, start, end, 0, 0)).body
        (length,) = struct.unpack("<H", body[:2])
        return body[2 : 2 + length]

    def set_checkpoint(self, address: int) -> int:
        body = self.call(
            CHECKPOINT_SET, struct.pack("<HHBBBB", address, address, 1, 1, EXEC, 0)
        ).body
        (number,) = struct.unpack("<I", body[:4])
        return number

    def set_condition(self, number: int, condition: str) -> None:
        """A condition on a checkpoint, in the monitor's syntax: ``(@cpu:$39 == $0a) &&
        (@cpu:$3a == $00)`` (VICE 3.10 needs the parentheses around each comparison)."""
        text = condition.encode("ascii")[:255]
        self.call(CONDITION_SET, struct.pack("<IB", number, len(text)) + text)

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
    return None
