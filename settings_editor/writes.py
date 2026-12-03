"""Writes go one at a time per setting: the next edit of a key starts when the previous one
is done, so it is computed from the file as the previous one left it."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Any

Start = Callable[[], Any]  # starts the write, returns a Pending (or None: nothing to do)
Done = Callable[[str | None], None]  # None: written; else the message to show


def message_of(error: BaseException) -> str:
    return str(error) or type(error).__name__


class WriteQueue:
    def __init__(self) -> None:
        self._queues: dict[str, deque[tuple[Start, Done]]] = {}
        self._busy: set[str] = set()

    def busy(self, key: str) -> bool:
        return key in self._busy

    def waiting(self, key: str) -> int:
        return len(self._queues.get(key, ()))

    def submit(self, key: str, start: Start, done: Done) -> None:
        self._queues.setdefault(key, deque()).append((start, done))
        if key not in self._busy:
            self._next(key)

    def _next(self, key: str) -> None:
        queue = self._queues.get(key)
        if not queue:
            self._queues.pop(key, None)
            return
        start, done = queue.popleft()
        self._busy.add(key)
        finished = False

        def finish(error: str | None) -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            self._busy.discard(key)
            try:
                done(error)
            finally:
                self._next(key)

        try:
            pending = start()
        except Exception as e:
            finish(message_of(e))
            return
        if pending is None:
            finish(None)
            return
        try:
            pending.then(lambda _result: finish(None), lambda e: finish(message_of(e)))
        except Exception as e:
            finish(message_of(e))
