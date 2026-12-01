"""Running a :class:`~asm_view.toolchains.Plan` (in a worker thread): the compiler on the
buffer's text, the assembly read back and turned into rows."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import toolchains as tc

TIMEOUT = 60.0  # seconds
MAX_OUTPUT = 8 * 1024 * 1024  # characters of assembly read


@dataclass
class Result:
    rows: list[tc.Row] = field(default_factory=list)
    messages: list[tc.Message] = field(default_factory=list)
    error: str | None = None  # the compile failed: its first lines
    seconds: float = 0.0


def main_names(plan: tc.Plan) -> set[str]:
    return {plan.copy_as} if plan.copy_as else set(tc.STDIN_NAMES)


def compile_text(plan: tc.Plan, text: str, *, demangle: str | None = None) -> Result:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="asm_view_") as tmp:
        argv = [a.replace("{tmp}", tmp) for a in plan.argv]
        cwd = plan.cwd.replace("{tmp}", tmp) if plan.cwd else None
        if cwd and not os.path.isdir(cwd):
            cwd = tmp
        if plan.copy_as:
            Path(tmp, plan.copy_as).write_text(text, encoding="utf-8")
        env = dict(os.environ)
        if plan.lang == "go":
            env.setdefault("GOFLAGS", "")
            env["GO111MODULE"] = env.get("GO111MODULE", "auto")
        try:
            proc = subprocess.run(
                argv, input=text if plan.stdin else None, capture_output=True, text=True,
                encoding="utf-8", errors="replace", cwd=cwd, timeout=TIMEOUT, env=env,
            )  # fmt: skip
        except FileNotFoundError:
            return Result(error=f"{argv[0]}: not found", seconds=time.monotonic() - started)
        except subprocess.TimeoutExpired:
            return Result(error=f"the compiler ran longer than {TIMEOUT:.0f} s")
        names = main_names(plan)
        messages = tc.parse_errors(plan.lang, proc.stderr, names)
        if plan.output_on_stderr:  # Go: the listing and the messages share stderr
            listing = proc.stderr
        elif plan.asm_file:
            asm_path = Path(tmp, plan.asm_file)
            listing = (
                asm_path.read_text(encoding="utf-8", errors="replace") if asm_path.exists() else ""
            )
        else:
            listing = proc.stdout
        if plan.copy_as:  # the copy's temporary folder means nothing to the user
            for folder in {tmp, os.path.realpath(tmp)}:
                proc.stderr = proc.stderr.replace(folder + os.sep, "")
        if proc.returncode != 0:
            head = (
                "\n".join(proc.stderr.strip().splitlines()[:30]) or f"exit code {proc.returncode}"
            )
            return Result(messages=messages, error=head, seconds=time.monotonic() - started)
        listing = listing[:MAX_OUTPUT]
        if demangle and plan.lang in ("cpp", "rust"):
            listing = _demangle(demangle, listing)
        if plan.lang == "go":
            rows = tc.parse_go(listing, plan.copy_as or "main.go")
        else:
            rows = tc.parse_gas(listing, names)
        return Result(rows, messages, None, time.monotonic() - started)


def _demangle(tool: str, text: str) -> str:
    try:
        proc = subprocess.run([tool], input=text, capture_output=True, text=True, timeout=20,
                              encoding="utf-8", errors="replace")  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return text
    return proc.stdout if proc.returncode == 0 and proc.stdout else text
