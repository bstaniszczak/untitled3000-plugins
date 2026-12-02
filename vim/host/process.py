"""Running ``:make`` / ``:grep`` and choosing the programs they run — no editor API here.

``'makeprg'``, ``'grepprg'`` and the vimrc (which can ``:set`` them) decide what runs in a
shell, so they are read from the defaults and the user settings file only: a project's
``.untitled/project.json`` comes with a cloned repository and must not choose a command.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Any, Protocol

MAX_OUTPUT = 8 * 1024 * 1024  # bytes of a :make / :grep output read; the rest is dropped
CHUNK = 64 * 1024


class Layers(Protocol):
    """What :meth:`untitled3000.api.Settings.inspect` returns (``SettingLayers``)."""

    @property
    def default(self) -> Any: ...
    @property
    def user(self) -> Any: ...
    @property
    def project(self) -> Any: ...
    @property
    def has_default(self) -> bool: ...
    @property
    def has_user(self) -> bool: ...
    @property
    def has_project(self) -> bool: ...


def user_value(layers: Layers, fallback: Any = None) -> tuple[Any, bool]:
    """A setting from the user settings file, else its default (``fallback`` without one),
    never from the project; and whether the project sets a different value (ignored)."""
    if layers.has_user and layers.user is not None:
        value = layers.user
    elif layers.has_default and layers.default is not None:
        value = layers.default
    else:
        value = fallback
    ignored = layers.has_project and layers.project != value
    return value, ignored


def quote_program(path: str, *, windows: bool | None = None) -> str:
    """An absolute program path as the first word of a ``shell=True`` command: in double
    quotes for ``cmd.exe`` (a Windows path cannot hold ``"``), ``shlex.quote`` elsewhere."""
    if windows is None:
        windows = sys.platform == "win32"
    if windows:
        return f'"{path}"'
    return shlex.quote(path)


def find_program(name: str, path: str | None = None, *, windows: bool | None = None) -> str | None:
    """The absolute path of the program ``name`` in the folders of ``path`` (default: the
    ``PATH`` environment variable), with ``PATHEXT``'s extensions on Windows; None when it
    is not there. Only absolute folders are searched, never the current one:
    ``shutil.which`` on Windows looks in the current folder first, like ``cmd.exe``, and
    ``PATH`` may hold ``.`` or an empty entry."""
    if windows is None:
        windows = sys.platform == "win32"
    if path is None:
        path = os.environ.get("PATH", os.defpath)
    exts = [""]
    if windows:
        pathext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").lower().split(";")
        pathext = [e for e in pathext if e.startswith(".")]
        if not any(name.lower().endswith(e) for e in pathext):
            exts = pathext
    for folder in path.split(os.pathsep):
        folder = folder.strip().strip('"') if windows else folder
        if not folder or not os.path.isabs(folder):
            continue
        for ext in exts:
            candidate = os.path.join(folder, name + ext)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def program(name: str) -> str | None:
    """``name`` found on PATH, quoted for the shell (None when it is not installed). An
    absolute path: ``cmd.exe`` runs a bare ``rg`` from the current folder (the project's)
    before PATH."""
    found = find_program(name)
    return quote_program(found) if found else None


def kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Stop the shell and what it started (they hold the output pipe open)."""
    try:
        if sys.platform == "win32":
            root = os.environ.get("SYSTEMROOT", r"C:\Windows")
            subprocess.run(
                [os.path.join(root, "System32", "taskkill.exe"), "/F", "/T", "/PID",
                 str(proc.pid)],
                capture_output=True, check=False,
            )  # fmt: skip
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    proc.kill()


@dataclass(frozen=True)
class Result:
    status: int
    output: str
    truncated: bool = False  # more than ``limit`` bytes: the rest was not kept
    timed_out: bool = False


def run_capped(command: str, cwd: str | None, timeout: float, limit: int = MAX_OUTPUT) -> Result:
    """Run ``command`` in a shell, stdout and stderr together (compilers write errors to
    stderr), keeping at most ``limit`` bytes of output; later output is read and dropped so
    the command does not block. Stopped after ``timeout`` seconds."""
    windows = sys.platform == "win32"
    proc = subprocess.Popen(
        command, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, start_new_session=not windows,
    )  # fmt: skip
    stopped = threading.Event()

    def stop() -> None:
        stopped.set()
        kill_tree(proc)

    timer = threading.Timer(timeout, stop)
    timer.daemon = True
    timer.start()
    chunks: list[bytes] = []
    size = 0
    truncated = False
    try:
        assert proc.stdout is not None
        while chunk := proc.stdout.read(CHUNK):
            if size < limit:
                keep = chunk[: limit - size]
                chunks.append(keep)
                size += len(keep)
                truncated = truncated or len(keep) < len(chunk)
            else:
                truncated = True
        status = proc.wait()
    finally:
        timer.cancel()
        if proc.stdout is not None:
            proc.stdout.close()
    output = b"".join(chunks).decode("utf-8", errors="replace")
    if stopped.is_set():
        return Result(124, output, truncated, timed_out=True)
    return Result(status, output, truncated)
