"""Fixtures of the SQL client tests: the backend's handlers with a stand-in for the editor's
backend runner, and the databases — SQLite always, PostgreSQL, MySQL and MariaDB when
``U3K_TEST_POSTGRES`` / ``U3K_TEST_MYSQL`` / ``U3K_TEST_MARIADB`` name a server
(``postgresql://user:password@host:port/database``, ``mysql://…``; the CI's service
containers; MariaDB runs as dialect ``mysql``). Each test gets its own tables and drops
them afterwards."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest

from sql_client.backend.server import Handlers, setup


class RpcError(Exception):
    """What ``server.Error`` raises in the backend (``BackendError`` in the editor)."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class FakeServer:
    """The parts of the backend runner's ``Server`` the handlers use. ``progress`` goes to
    the request being handled (one at a time here)."""

    Error = RpcError

    def __init__(self) -> None:
        self.methods: dict[str, Callable[..., Any]] = {}
        self.shutdown: list[Callable[[], Any]] = []
        self.progressed: list[Any] = []
        self.on_progress: Callable[[Any], None] | None = None
        self.cancel_flag = threading.Event()

    def method(self, name: str | None = None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.methods[name or fn.__name__] = fn
            return fn

        return deco

    def on_shutdown(self, fn: Callable[[], Any]) -> None:
        self.shutdown.append(fn)

    def progress(self, value: Any) -> None:
        self.progressed.append(value)
        if self.on_progress is not None:
            self.on_progress(value)

    def cancelled(self) -> bool:
        return self.cancel_flag.is_set()

    def call(self, method: str, params: Any) -> Any:
        return self.methods[method](params)


@dataclass
class Db:
    dialect: str
    cfg: dict[str, Any]
    password: str | None
    names: list[str] = field(default_factory=list)

    def connection(self, **extra: Any) -> dict[str, Any]:
        return {"name": "test", "dialect": self.dialect, **self.cfg, **extra}

    def table(self) -> str:
        name = f"u3k_{uuid.uuid4().hex[:10]}"
        self.names.append(name)
        return name

    # dialect differences used by the tests
    @property
    def blob(self) -> str:
        return {"postgresql": "bytea", "mysql": "blob", "sqlite": "blob"}[self.dialect]

    def sleep(self, seconds: int) -> str:
        if self.dialect == "postgresql":
            return f"select pg_sleep({seconds})"
        if self.dialect == "mysql":
            return f"select sleep({seconds})"
        return (
            "with recursive c(x) as (select 1 union all select x + 1 from c where x < 5000000000)"
            " select count(*) from c"
        )

    def hex_literal(self, data: bytes) -> str:
        if self.dialect == "postgresql":
            return f"'\\x{data.hex()}'::bytea"
        return f"X'{data.hex()}'"

    def raw(self) -> Any:
        """A plain driver connection (autocommit) for setting up and cleaning up."""
        if self.dialect == "sqlite":
            return sqlite3.connect(self.cfg["path"], isolation_level=None)
        if self.dialect == "postgresql":
            import psycopg

            return psycopg.connect(
                host=self.cfg["host"],
                port=self.cfg["port"],
                user=self.cfg["user"],
                dbname=self.cfg["database"],
                password=self.password,
                autocommit=True,
            )
        import pymysql

        return pymysql.connect(
            host=self.cfg["host"],
            port=int(self.cfg["port"]),
            user=self.cfg["user"],
            database=self.cfg["database"],
            password=self.password or "",
            autocommit=True,
        )

    def exec(self, *sql: str) -> None:
        conn = self.raw()
        try:
            cur = conn.cursor()
            for s in sql:
                cur.execute(s)
            cur.close()
        finally:
            conn.close()

    def insert_rows(self, table: str, n: int) -> None:
        conn = self.raw()
        try:
            cur = conn.cursor()
            mark = "?" if self.dialect == "sqlite" else "%s"
            cur.executemany(
                f"insert into {table} (id, name, price) values ({mark}, {mark}, {mark})",
                [(i, f"n{i}", i * 1.5) for i in range(1, n + 1)],
            )
            cur.close()
        finally:
            conn.close()

    def drop_all(self) -> None:
        if not self.names:
            return
        conn = self.raw()
        try:
            cur = conn.cursor()
            for name in self.names:
                with contextlib.suppress(Exception):
                    cur.execute(f"drop table if exists {name}")
            cur.close()
        finally:
            conn.close()


def _from_url(dialect: str, url: str) -> tuple[dict[str, Any], str | None]:
    u = urlparse(url)
    cfg = {
        "host": u.hostname or "localhost",
        "port": u.port or (5432 if dialect == "postgresql" else 3306),
        "user": unquote(u.username or ""),
        "database": u.path.lstrip("/"),
    }
    return cfg, (unquote(u.password) if u.password else None)


SERVERS = {
    "postgresql": "U3K_TEST_POSTGRES",
    "mysql": "U3K_TEST_MYSQL",
    "mariadb": "U3K_TEST_MARIADB",
}


def make_db(server: str, tmp_path: Path) -> Db:
    if server == "sqlite":
        path = tmp_path / "test.db"
        sqlite3.connect(path).close()
        return Db("sqlite", {"path": str(path)}, None)
    url = os.environ.get(SERVERS[server])
    if not url:
        pytest.skip(f"{SERVERS[server]} is not set (a {server} server for the tests)")
    dialect = "mysql" if server == "mariadb" else server
    cfg, password = _from_url(dialect, url)
    return Db(dialect, cfg, password)


@pytest.fixture(params=["sqlite", "postgresql", "mysql", "mariadb"])
def db(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Db]:
    d = make_db(request.param, tmp_path)
    yield d
    d.drop_all()


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def handlers(server: FakeServer) -> Iterator[Handlers]:
    h = setup(server)
    yield h
    for fn in server.shutdown:
        fn()
