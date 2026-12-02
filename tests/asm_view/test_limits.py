"""The compiler's memory cap (a small child process that tries to allocate more than the cap)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from asm_view import limits

CHILD = "import sys\ntry:\n    bytearray(400 * 1024 * 1024)\nexcept MemoryError:\n    sys.exit(7)\n"


@pytest.mark.skipif(
    not (sys.platform == "win32" or sys.platform.startswith("linux")), reason="no cap here"
)
def test_memory_cap_stops_a_big_allocation() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; time.sleep(0.5)\n" + CHILD],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # 250 MB: room for the interpreter, not for the 400 MB the child asks for afterwards
        assert limits.limit_memory(proc, 250 * 1024 * 1024)
        assert proc.wait(timeout=30) != 0
    finally:
        if proc.poll() is None:
            proc.kill()


def test_unsupported_platform_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert limits.limit_memory(None, 1) is False  # type: ignore[arg-type]
