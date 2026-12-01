"""The editor's own backend runner (``untitled3000/api/backend_runtime``, from the editor dev
dependency) started as a real process, spoken to with JSON-RPC over stdin / stdout — the
way the editor runs a plugin backend. ``U3K_TEST_DJANGO_PYTHON`` names the Python to run it
with (a project's interpreter with Django; CI: Python 3.12 + Django 6.1.3), else this
environment's Python (Django is a dev dependency)."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import untitled3000.api

PLUGIN = Path(__file__).resolve().parents[2] / "django_map"
RUNNER = Path(untitled3000.api.__file__).resolve().parent / "backend_runtime"
FIXTURE = Path(__file__).resolve().parent / "fixture_project"


def django_python() -> str:
    return os.environ.get("U3K_TEST_DJANGO_PYTHON") or sys.executable


class RunnerError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class Runner:
    """One backend process: ``request(method, params)`` → the result or :class:`RunnerError`."""

    def __init__(
        self,
        module: str,
        cwd: Path,
        *,
        python: str | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        argv = [
            python or django_python(),
            str(RUNNER),
            "--plugin-dir",
            str(PLUGIN),
            "--module",
            module,
            "--name",
            "test",
        ]
        full_env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
        full_env["PYTHONDONTWRITEBYTECODE"] = "1"
        full_env.update(env or {})
        self.proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=full_env,
        )
        self.messages: queue.Queue[Any] = queue.Queue()
        self.stderr: list[str] = []
        self.ready: dict[str, Any] | None = None
        self._id = 0
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        msg = self.messages.get(timeout=60)
        if msg is None or msg.get("method") != "$/ready":
            raise RuntimeError(f"no $/ready: {msg!r}\n" + "".join(self.stderr))
        self.ready = msg["params"]

    def _read(self) -> None:
        out = self.proc.stdout
        assert out is not None
        while True:
            headers: dict[str, str] = {}
            while True:
                line = out.readline()
                if not line:
                    self.messages.put(None)
                    return
                line = line.strip()
                if not line:
                    break
                k, _, v = line.decode("ascii").partition(":")
                headers[k.strip().lower()] = v.strip()
            body = out.read(int(headers["content-length"]))
            self.messages.put(json.loads(body))

    def _read_err(self) -> None:
        err = self.proc.stderr
        assert err is not None
        for line in iter(err.readline, b""):
            self.stderr.append(line.decode("utf-8", "replace"))

    def request(self, method: str, params: Any = None, timeout: float = 60) -> Any:
        self._id += 1
        rid = self._id
        body = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        data = body.encode("utf-8")
        stdin = self.proc.stdin
        assert stdin is not None
        stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode("ascii") + data)
        stdin.flush()
        while True:
            msg = self.messages.get(timeout=timeout)
            if msg is None:
                raise RuntimeError("the backend exited:\n" + "".join(self.stderr))
            if msg.get("id") != rid:
                continue  # notifications, progress
            if "error" in msg:
                e = msg["error"]
                raise RunnerError(e["code"], e["message"], e.get("data"))
            return msg["result"]

    def close(self) -> None:
        if self.proc.poll() is None:
            stdin = self.proc.stdin
            assert stdin is not None
            body = json.dumps({"jsonrpc": "2.0", "method": "$/shutdown"}).encode()
            try:
                stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
                stdin.flush()
                self.proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait(timeout=10)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream is not None:
                stream.close()
