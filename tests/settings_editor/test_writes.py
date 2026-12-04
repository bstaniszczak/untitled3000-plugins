"""The per-setting write queue: one write at a time, in order, failures reported."""

from __future__ import annotations

from collections.abc import Callable

from settings_editor.writes import WriteQueue
from tests.fakes import FakePending


def test_writes_of_a_key_run_one_after_another() -> None:
    q = WriteQueue()
    started: list[str] = []
    results: list[str | None] = []
    p1: FakePending[None] = FakePending()
    p2: FakePending[None] = FakePending()

    def start(name: str, p: FakePending[None]) -> Callable[[], FakePending[None]]:
        def go() -> FakePending[None]:
            started.append(name)
            return p

        return go

    q.submit("k", start("one", p1), results.append)
    q.submit("k", start("two", p2), results.append)
    assert started == ["one"] and q.busy("k") and q.waiting("k") == 1
    p1.resolve()
    assert started == ["one", "two"] and results == [None]
    p2.fail(ValueError("nope"))
    assert results == [None, "nope"] and not q.busy("k")


def test_other_keys_do_not_wait() -> None:
    q = WriteQueue()
    p: FakePending[None] = FakePending()
    started: list[str] = []
    q.submit("a", lambda: p, lambda e: None)
    q.submit("b", lambda: started.append("b"), lambda e: None)  # returns None: nothing to do
    assert started == ["b"] and q.busy("a") and not q.busy("b")


def test_a_start_that_raises_is_reported_and_the_queue_goes_on() -> None:
    q = WriteQueue()
    out: list[str | None] = []

    def bad() -> None:
        raise ValueError("bad value")

    q.submit("k", bad, out.append)
    q.submit("k", lambda: None, out.append)
    assert out == ["bad value", None] and not q.busy("k")


def test_an_error_without_text_names_its_type() -> None:
    q = WriteQueue()
    out: list[str | None] = []
    p: FakePending[None] = FakePending()
    q.submit("k", lambda: p, out.append)
    p.fail(PermissionError())
    assert out == ["PermissionError"]
