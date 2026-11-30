"""The backend under the editor's own runner (``untitled3000/api/backend_runtime``), as the
editor starts it: a separate process importing ``backend.server`` from the plugin folder,
JSON-RPC with Content-Length framing on stdin / stdout."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from queue import Empty, Queue
from typing import Any

import pytest
import untitled3000.api

PLUGIN = Path(__file__).resolve().parents[2] / "sql_client"
RUNNER = Path(untitled3000.api.__file__).parent / "backend_runtime"
TIMEOUT = 30


class Rpc:
    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self.proc = proc
        self.messages: Queue[Any] = Queue()
        self.next_id = 1
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        out = self.proc.stdout
        assert out is not None
        while True:
            header = b""
            while not header.endswith(b"\r\n\r\n"):
                ch = out.read(1)
                if not ch:
                    return
                header += ch
            length = int(header.split(b":")[1].strip().split(b"\r\n")[0])
            self.messages.put(json.loads(out.read(length)))

    def send(self, msg: dict[str, Any]) -> None:
        body = json.dumps(msg).encode("utf-8")
        assert self.proc.stdin is not None
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
        self.proc.stdin.flush()

    def wait(self, pred: Any) -> Any:
        while True:
            try:
                msg = self.messages.get(timeout=TIMEOUT)
            except Empty:
                raise AssertionError("no answer from the backend") from None
            if pred(msg):
                return msg

    def request(self, method: str, params: Any) -> tuple[Any, list[Any]]:
        rid = self.next_id
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        progress: list[Any] = []
        while True:
            msg = self.wait(lambda m: True)
            if msg.get("method") == "$/progress" and msg["params"]["id"] == rid:
                progress.append(msg["params"]["value"])
            elif msg.get("id") == rid:
                return msg, progress


@pytest.fixture
def rpc() -> Iterator[Rpc]:
    proc = subprocess.Popen(
        [
            sys.executable,
            str(RUNNER),
            "--plugin-dir",
            str(PLUGIN),
            "--module",
            "backend.server",
            "--name",
            "main",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    r = Rpc(proc)
    try:
        yield r
    finally:
        try:
            r.send({"jsonrpc": "2.0", "method": "$/shutdown"})
            proc.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait(10)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def test_the_backend_runs_under_the_editors_runner(rpc: Rpc, tmp_path: Path) -> None:
    ready = rpc.wait(lambda m: m.get("method") == "$/ready")
    assert {"plan", "execute", "fetch", "cancel", "test"} <= set(ready["params"]["methods"])
    db = tmp_path / "x.db"
    c = sqlite3.connect(db)
    c.execute("create table t (a int)")
    c.executemany("insert into t values (?)", [(i,) for i in range(10)])
    c.commit()
    c.close()
    conn = {"name": "x", "dialect": "sqlite", "path": str(db)}
    answer, _ = rpc.request(
        "plan", {"text": "select sum(a) from t; delete from t", "mode": "file", "check_risks": True}
    )
    stmts = answer["result"]["statements"]
    assert [s["risks"] != [] for s in stmts] == [False, True]
    answer, progress = rpc.request(
        "execute", {"session": "1", "connection": conn, "statements": stmts[:1], "page_size": 5}
    )
    assert answer["result"]["executed"] == 1
    assert progress[0]["result"]["rows"] == [["45"]]
    answer, _ = rpc.request("test", {"connection": {**conn, "path": str(tmp_path / "missing.db")}})
    assert answer["error"]["code"] == 1002  # CONNECT_FAILED: a server.Error of our own
