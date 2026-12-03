"""VICE's text monitor (``-remotemonitor``), for one thing the binary monitor lacks: the
CPU's cycle counter (``stopwatch``: ``Stopwatch:   42830424``). Only used while the binary
monitor holds the CPU (VICE answers both there; measured on VICE 3.10). Every answer is
read until the monitor's prompt ``(C:$0810)``, at most :data:`MAX_ANSWER` bytes and
:data:`TIMEOUT` seconds. Python 3.10+, standard library only.
"""

from __future__ import annotations

import contextlib
import socket
import time

MAX_ANSWER = 64 * 1024
TIMEOUT = 2.0


def parse_stopwatch(text: str) -> int | None:
    """The cycle count of a ``stopwatch`` answer (the last one in ``text``), or None."""
    at = text.rfind("Stopwatch:")
    if at < 0:
        return None
    digits = text[at + len("Stopwatch:") :].lstrip(" \t")
    end = 0
    while end < len(digits) and end < 20 and digits[end].isdigit():
        end += 1
    return int(digits[:end]) if end else None


def answered(buf: bytes) -> bool:
    """Whether ``buf`` ends with the monitor's prompt, ``(C:$xxxx) ``."""
    tail = buf.rstrip()[-10:]
    return tail.endswith(b")") and b"(C:$" in tail


class TextMonitor:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock

    @classmethod
    def connect(cls, host: str, port: int, timeout: float = TIMEOUT) -> TextMonitor:
        return cls(socket.create_connection((host, port), timeout=timeout))

    def _drain(self) -> None:
        """Whatever VICE wrote since the last command (checkpoint messages, prompts)."""
        self.sock.setblocking(False)
        try:
            for _ in range(64):
                if not self.sock.recv(65536):
                    break
        except (BlockingIOError, InterruptedError):
            pass
        finally:
            self.sock.setblocking(True)

    def command(self, text: str) -> str:
        """Send one command (a fixed one of the plugin's: no user text goes here) and read
        its answer."""
        self._drain()
        self.sock.sendall(text.encode("ascii") + b"\n")
        buf = b""
        deadline = time.monotonic() + TIMEOUT
        while len(buf) < MAX_ANSWER:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            self.sock.settimeout(left)
            try:
                chunk = self.sock.recv(4096)
            except TimeoutError:
                break
            if not chunk:
                break
            buf += chunk
            if answered(buf):
                break
        return buf.decode("ascii", errors="replace")

    def stopwatch(self) -> int | None:
        """The CPU's cycles since VICE started (or the last ``stopwatch reset``)."""
        try:
            return parse_stopwatch(self.command("stopwatch"))
        except OSError:
            return None

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()
