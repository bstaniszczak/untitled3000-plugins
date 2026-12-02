"""Running a :class:`~asm_view.toolchains.Plan` (in a worker thread): the compiler on the
buffer's text, the assembly read back and turned into rows."""

from __future__ import annotations

import contextlib
import logging
import ntpath
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import limits
from . import toolchains as tc

TIMEOUT = 60.0  # seconds
MAX_OUTPUT = 8 * 1024 * 1024  # bytes kept of each of the compiler's outputs
_CHUNK = 64 * 1024
_cap_warned = False


@dataclass
class Result:
    rows: list[tc.Row] = field(default_factory=list)
    messages: list[tc.Message] = field(default_factory=list)
    error: str | None = None  # the compile failed: its first lines
    seconds: float = 0.0
    truncated: bool = False  # the assembly was longer than MAX_OUTPUT: its start is shown
    cancelled: bool = False  # stopped by :meth:`Job.cancel`


class Job:
    """One compile, which another thread (the GUI thread, when a newer compile of the same
    tab starts) can stop with :meth:`cancel`: its processes are killed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: list[subprocess.Popen[bytes]] = []
        self.cancelled = False

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            procs = list(self._procs)
        for proc in procs:
            _kill(proc)

    def _start(
        self,
        argv: list[str],
        *,
        stdin: int,
        cwd: str | None,
        env: dict[str, str] | None,
        memory: int | None = None,
    ) -> subprocess.Popen[bytes] | None:
        with self._lock:  # a cancel either comes first (nothing starts) or sees the process
            if self.cancelled:
                return None
            if sys.platform == "win32":
                proc = subprocess.Popen(
                    argv, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                    env=env,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
                )  # fmt: skip
            else:  # its own process group: a kill reaches what it starts (go build, gcc's cc1)
                proc = subprocess.Popen(
                    argv, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                    env=env, start_new_session=True,
                )  # fmt: skip
            if memory and not limits.limit_memory(proc, memory):  # best effort
                global _cap_warned
                if not _cap_warned:
                    _cap_warned = True
                    logging.getLogger("asm_view").warning(
                        "could not apply the compiler's memory cap on this platform"
                    )
            self._procs.append(proc)
            return proc


def taskkill(environ: Mapping[str, str] | None = None) -> str:
    """The full path of Windows' ``taskkill.exe``: a bare name would be looked up in the
    current folder first. ``%SYSTEMROOT%`` (an absolute one), else ``C:\\Windows``."""
    env = os.environ if environ is None else environ
    root = env.get("SYSTEMROOT") or env.get("SystemRoot") or ""
    if not ntpath.isabs(root):
        root = "C:\\Windows"
    return ntpath.join(root, "System32", "taskkill.exe")


def _kill(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        # taskkill /T takes the children too (before the parent goes: it finds them through
        # it); in a thread, as the GUI thread may call this
        def tree() -> None:
            flags = subprocess.CREATE_NO_WINDOW
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run([taskkill(), "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, timeout=10, creationflags=flags)  # fmt: skip
            with contextlib.suppress(OSError):
                proc.kill()

        threading.Thread(target=tree, daemon=True).start()
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        with contextlib.suppress(OSError):
            proc.kill()


@dataclass
class _Run:
    returncode: int | None = None
    stdout: bytes = b""
    stderr: bytes = b""
    over: bool = False  # an output passed ``cap``: the process was killed
    timed_out: bool = False
    cancelled: bool = False


def _run(
    job: Job, argv: list[str], data: bytes | None, *, cwd: str | None = None,
    env: dict[str, str] | None = None, timeout: float | None = None, cap: int | None = None,
    memory: int | None = None,
) -> _Run:  # fmt: skip
    """Run ``argv`` with ``data`` on stdin, keeping at most ``cap`` bytes of stdout and of
    stderr: a process that writes more is killed (what it wrote first is kept)."""
    timeout = TIMEOUT if timeout is None else timeout
    cap = MAX_OUTPUT if cap is None else cap
    stdin = subprocess.PIPE if data is not None else subprocess.DEVNULL
    proc = job._start(argv, stdin=stdin, cwd=cwd, env=env, memory=memory)
    if proc is None:
        return _Run(cancelled=True)
    run = _Run()
    kept: dict[str, bytes] = {}

    def read(stream: Any, key: str) -> None:
        chunks: list[bytes] = []
        size = 0
        while True:
            try:
                b = stream.read1(_CHUNK)
            except (OSError, ValueError):
                break
            if not b:
                break
            take = b[: max(cap - size, 0)]
            if take:
                chunks.append(take)
                size += len(take)
            if len(take) < len(b) and not run.over:  # more than ``cap``: stop the compiler
                run.over = True
                _kill(proc)
        kept[key] = b"".join(chunks)

    def write() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(data or b"")
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                proc.stdin.close()

    threads = [threading.Thread(target=read, args=(proc.stdout, "out"), daemon=True),
               threading.Thread(target=read, args=(proc.stderr, "err"), daemon=True)]  # fmt: skip
    if data is not None:
        threads.append(threading.Thread(target=write, daemon=True))
    for t in threads:
        t.start()
    try:
        run.returncode = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        run.timed_out = True
        _kill(proc)
        run.returncode = proc.wait()
    for t in threads:
        t.join(timeout=10)
    run.stdout, run.stderr = kept.get("out", b""), kept.get("err", b"")
    run.cancelled = job.cancelled
    return run


def _text(b: bytes) -> str:
    return b.decode("utf-8", errors="replace")


def main_names(plan: tc.Plan) -> set[str]:
    return {plan.copy_as} if plan.copy_as else set(tc.STDIN_NAMES)


def compile_text(
    plan: tc.Plan, text: str, *, demangle: str | None = None, job: Job | None = None
) -> Result:
    started = time.monotonic()
    job = job or Job()
    # ignore_cleanup_errors: on Windows a killed compiler's child may still hold a file for a
    # moment; a leftover folder in the temp dir is better than a failed compile
    with tempfile.TemporaryDirectory(prefix="asm_view_", ignore_cleanup_errors=True) as tmp:
        argv = [a.replace("{tmp}", tmp) for a in plan.argv]
        if not argv or not os.path.isabs(argv[0]):  # a bare name: Windows looks in cwd first
            program = argv[0] if argv else ""
            return Result(error=f"{program}: not a full path", seconds=time.monotonic() - started)
        cwd = plan.cwd.replace("{tmp}", tmp) if plan.cwd else None
        if cwd and not os.path.isdir(cwd):
            cwd = tmp
        if plan.copy_as:
            Path(tmp, plan.copy_as).write_text(text, encoding="utf-8")
        env = dict(os.environ)
        if sys.platform == "win32":  # CreateProcess / SearchPath: not the current folder first
            env["NoDefaultCurrentDirectoryInExePath"] = "1"
        if plan.lang == "go":
            env.setdefault("GOFLAGS", "")
            env["GO111MODULE"] = env.get("GO111MODULE", "auto")
            env["CGO_ENABLED"] = "0"  # cgo would run a C compiler on the buffer's import "C"
            env["GOWORK"] = "off"  # a go.work above the temporary folder is not the file's
        try:
            memory = (
                limits.MEMORY_LIMIT if plan.lang in ("c", "cpp") else None
            )  # Go / rustc reserve more
            run = _run(
                job, argv, text.encode("utf-8") if plan.stdin else None, cwd=cwd, env=env,
                memory=memory,
            )  # fmt: skip
        except FileNotFoundError:
            return Result(error=f"{argv[0]}: not found", seconds=time.monotonic() - started)
        except OSError as e:
            return Result(error=f"{argv[0]}: {e.strerror or e}", seconds=time.monotonic() - started)
        if run.cancelled:
            return Result(error="cancelled", cancelled=True)
        if run.timed_out:
            return Result(error=f"the compiler ran longer than {TIMEOUT:.0f} s", seconds=TIMEOUT)
        stderr = _text(run.stderr)
        names = main_names(plan)
        messages = tc.parse_errors(plan.lang, stderr, names)
        over = run.over
        if plan.output_on_stderr:  # Go: the listing and the messages share stderr
            listing = stderr
        elif plan.asm_file:
            asm_path = Path(tmp, plan.asm_file)
            listing = ""
            if asm_path.exists():
                with asm_path.open("rb") as f:
                    raw = f.read(MAX_OUTPUT + 1)
                over = over or len(raw) > MAX_OUTPUT
                listing = _text(raw[:MAX_OUTPUT])
        else:
            listing = _text(run.stdout)
        if plan.copy_as:  # the copy's temporary folder means nothing to the user
            for folder in {tmp, os.path.realpath(tmp)}:
                stderr = stderr.replace(folder + os.sep, "")
        if run.returncode != 0 and not (over and listing):
            head = "\n".join(stderr.strip().splitlines()[:30]) or f"exit code {run.returncode}"
            if plan.hint:
                head += "\n\n" + plan.hint
            return Result(messages=messages, error=head, seconds=time.monotonic() - started)
        if demangle and plan.lang in ("cpp", "rust"):
            listing = _demangle(demangle, listing, job)
        if plan.lang == "go":
            rows = tc.parse_go(listing, plan.copy_as or "main.go")
        else:
            rows = tc.parse_gas(listing, names)
        return Result(rows, messages, None, time.monotonic() - started, truncated=over)


def _demangle(tool: str, text: str, job: Job) -> str:
    if not os.path.isabs(tool):
        return text
    try:
        run = _run(job, [tool], text.encode("utf-8"), timeout=20, cap=2 * MAX_OUTPUT)
    except OSError:
        return text
    out = _text(run.stdout)
    ok = run.returncode == 0 and not run.over and not run.timed_out and not run.cancelled
    return out if ok and out else text
