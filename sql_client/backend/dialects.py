"""The databases: how to connect (read-only at the session level), cancel a running
statement, read errors, list schemas and columns. The drivers are imported when first
needed, so a missing one only affects its own dialect.

* PostgreSQL — psycopg 3: autocommit, ``SET default_transaction_read_only = on`` for a
  read-only connection, ``cancel_safe()``; queries are read through a scrollable
  server-side cursor ``WITH HOLD``. A password from the editor's secrets, else libpq's own
  ``PGPASSWORD`` / ``~/.pgpass``.
* MySQL / MariaDB — PyMySQL: autocommit, ``SET SESSION TRANSACTION READ ONLY``,
  ``KILL QUERY`` from a second connection; rows are streamed (``SSCursor``). Without a
  password: ``MYSQL_PWD``, then the ``[client]`` section of ``~/.my.cnf``.
* SQLite — the standard library: ``mode=ro`` (read-only) or ``mode=rw`` URIs (``rwc``
  with the option ``"create": true``), ``interrupt()``.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DIALECTS = ("postgresql", "mysql", "sqlite")
CONNECT_TIMEOUT_S = 10
APP_NAME = "Untitled 3000"


class ConnectError(Exception):
    """Connecting failed. ``auth``: the server wants a (different) password."""

    def __init__(self, message: str, *, auth: bool = False) -> None:
        super().__init__(message)
        self.auth = auth


@dataclass(frozen=True, slots=True)
class ErrorInfo:
    """A database error: ``position`` = 1-based character in the statement (PostgreSQL),
    ``line`` = 1-based line in the statement (MySQL's "at line N")."""

    message: str
    position: int | None = None
    line: int | None = None
    sqlstate: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "position": self.position,
            "line": self.line,
            "sqlstate": self.sqlstate,
        }


def _clean(params: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in params.items() if v is not None and v != ""}


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else text


class Dialect:
    name = ""
    concurrent_results = False
    """Several results of one connection can be read at the same time."""
    server_cursor = False
    """Queries are read through a scrollable server-side cursor (random page access)."""

    def connect(self, cfg: Mapping[str, Any], password: str | None) -> Any:
        raise NotImplementedError

    def cancel(self, conn: Any, cfg: Mapping[str, Any], password: str | None) -> None:
        raise NotImplementedError

    def error(self, exc: BaseException) -> ErrorInfo:
        return ErrorInfo(_first_line(str(exc)) or type(exc).__name__)

    def is_driver_error(self, exc: BaseException) -> bool:
        raise NotImplementedError

    def alive(self, conn: Any) -> bool:
        return True

    def version(self, conn: Any) -> str:
        raise NotImplementedError

    def schemas(self, conn: Any) -> tuple[list[str], str | None]:
        raise NotImplementedError

    def use_schema(self, conn: Any, schema: str) -> None:
        raise NotImplementedError

    def columns(self, conn: Any, table: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def cursor(self, conn: Any) -> Any:
        return conn.cursor()

    def column_type(self, conn: Any, type_code: Any) -> str:
        return "" if type_code is None else str(type_code)

    def status(self, cursor: Any) -> str | None:
        """The server's status text of the last statement (``UPDATE 3``), if it has one."""
        return None

    def stop_stream(self, conn: Any, cursor: Any, cfg: Mapping[str, Any], pw: str | None) -> None:
        """Close a result that was not read to its end."""
        with contextlib.suppress(Exception):
            cursor.close()


def _split_name(table: str) -> tuple[str | None, str]:
    parts = [p.strip().strip('"`[]') for p in table.split(".")]
    if len(parts) >= 2:
        return parts[-2], parts[-1]
    return None, parts[0]


# -- PostgreSQL ------------------------------------------------------------------------------
class Postgres(Dialect):
    name = "postgresql"
    concurrent_results = True
    server_cursor = True

    def connect(self, cfg: Mapping[str, Any], password: str | None) -> Any:
        import psycopg

        params = _clean(
            {
                "host": cfg.get("host"),
                "port": cfg.get("port"),
                "dbname": cfg.get("database"),
                "user": cfg.get("user"),
                "password": password,
                "connect_timeout": CONNECT_TIMEOUT_S,
                "application_name": APP_NAME,
                **dict(cfg.get("options") or {}),
            }
        )
        try:
            conn = psycopg.connect(autocommit=True, **params)
        except psycopg.OperationalError as e:
            text = str(e)
            auth = any(
                s in text
                for s in (
                    "password authentication failed",
                    "no password supplied",
                    "password is required",
                    "authentication failed",
                )
            )
            raise ConnectError(_first_line(text), auth=auth) from None
        if cfg.get("read_only"):
            conn.execute("SET default_transaction_read_only = on")
        return conn

    def cancel(self, conn: Any, cfg: Mapping[str, Any], password: str | None) -> None:
        cancel = getattr(conn, "cancel_safe", None)
        if cancel is not None:
            cancel(timeout=5.0)
        else:
            conn.cancel()

    def is_driver_error(self, exc: BaseException) -> bool:
        import psycopg

        return isinstance(exc, psycopg.Error)

    def error(self, exc: BaseException) -> ErrorInfo:
        diag = getattr(exc, "diag", None)
        message = _first_line(str(exc)) or type(exc).__name__
        position = None
        sqlstate = getattr(exc, "sqlstate", None)
        if diag is not None:
            primary = getattr(diag, "message_primary", None)
            if primary:
                message = primary
            raw = getattr(diag, "statement_position", None)
            if raw:
                with contextlib.suppress(ValueError):
                    position = int(raw)
        return ErrorInfo(message, position=position, sqlstate=sqlstate)

    def alive(self, conn: Any) -> bool:
        return not (conn.closed or conn.broken)

    def version(self, conn: Any) -> str:
        row = conn.execute("SELECT version()").fetchone()
        return str(row[0]) if row else "PostgreSQL"

    def schemas(self, conn: Any) -> tuple[list[str], str | None]:
        rows = conn.execute(
            "SELECT nspname FROM pg_catalog.pg_namespace"
            " WHERE nspname NOT LIKE 'pg\\_%' AND nspname <> 'information_schema'"
            " ORDER BY nspname"
        ).fetchall()
        cur = conn.execute("SELECT current_schema()").fetchone()
        return [r[0] for r in rows], (cur[0] if cur else None)

    def use_schema(self, conn: Any, schema: str) -> None:
        from psycopg import sql

        if schema == "public":
            conn.execute("SET search_path TO public")
        else:
            conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))

    def columns(self, conn: Any, table: str) -> list[dict[str, Any]]:
        schema, name = _split_name(table)
        rows = conn.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
            " WHERE table_schema = coalesce(%s, current_schema()) AND table_name = %s"
            " ORDER BY ordinal_position",
            (schema, name),
        ).fetchall()
        return [{"name": r[0], "type": r[1], "nullable": r[2] == "YES"} for r in rows]

    def column_type(self, conn: Any, type_code: Any) -> str:
        info = conn.adapters.types.get(type_code) if type_code is not None else None
        return info.name if info is not None else ""

    def status(self, cursor: Any) -> str | None:
        return cursor.statusmessage


# -- MySQL / MariaDB ---------------------------------------------------------------------------
_MYSQL_LINE = re.compile(r"at line (\d+)\s*$")
MYSQL_ACCESS_DENIED = 1045


class MySQL(Dialect):
    name = "mysql"

    def _params(self, cfg: Mapping[str, Any], password: str | None) -> dict[str, Any]:
        params: dict[str, Any] = {
            "host": cfg.get("host") or "localhost",
            "port": int(cfg.get("port") or 3306),
            "user": cfg.get("user") or None,
            "database": cfg.get("database") or None,
            "connect_timeout": CONNECT_TIMEOUT_S,
            "autocommit": True,
            "charset": "utf8mb4",
            "program_name": APP_NAME,
        }
        if password is None:
            password = os.environ.get("MYSQL_PWD")
        params["password"] = password or ""
        options = dict(cfg.get("options") or {})
        if "read_default_file" not in options and not password:
            mycnf = Path.home() / ".my.cnf"
            if mycnf.is_file():
                options["read_default_file"] = str(mycnf)
        params.update(options)
        return params

    def connect(self, cfg: Mapping[str, Any], password: str | None) -> Any:
        import pymysql

        try:
            conn = pymysql.connect(**self._params(cfg, password))
        except pymysql.err.OperationalError as e:
            code = e.args[0] if e.args else None
            msg = e.args[1] if len(e.args) > 1 else str(e)
            raise ConnectError(str(msg), auth=code == MYSQL_ACCESS_DENIED) from None
        except (pymysql.err.MySQLError, OSError) as e:
            raise ConnectError(str(e)) from None
        if cfg.get("read_only"):
            with conn.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
        return conn

    def cancel(self, conn: Any, cfg: Mapping[str, Any], password: str | None) -> None:
        import pymysql

        thread_id = conn.thread_id()
        other = pymysql.connect(**{**self._params(cfg, password), "database": None})
        try:
            with other.cursor() as cur:
                cur.execute(f"KILL QUERY {int(thread_id)}")
        finally:
            other.close()

    def stop_stream(self, conn: Any, cursor: Any, cfg: Mapping[str, Any], pw: str | None) -> None:
        # reading the rest of a big result would take long: stop it on the server first
        with contextlib.suppress(Exception):
            self.cancel(conn, cfg, pw)
        with contextlib.suppress(Exception):
            cursor.close()

    def cursor(self, conn: Any) -> Any:
        import pymysql.cursors

        return conn.cursor(pymysql.cursors.SSCursor)

    def is_driver_error(self, exc: BaseException) -> bool:
        import pymysql

        return isinstance(exc, pymysql.err.MySQLError)

    def error(self, exc: BaseException) -> ErrorInfo:
        args = getattr(exc, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        message = str(args[1]) if len(args) > 1 else (str(exc) or type(exc).__name__)
        m = _MYSQL_LINE.search(message)
        text = f"({code}) {message}" if code is not None else message
        return ErrorInfo(text, line=int(m.group(1)) if m else None)

    def alive(self, conn: Any) -> bool:
        return bool(conn.open)

    def version(self, conn: Any) -> str:
        return f"MySQL {conn.get_server_info()}"

    def schemas(self, conn: Any) -> tuple[list[str], str | None]:
        with conn.cursor() as cur:
            cur.execute("SHOW DATABASES")
            names = [r[0] for r in cur.fetchall()]
            cur.execute("SELECT DATABASE()")
            row = cur.fetchone()
        return names, (row[0] if row else None)

    def use_schema(self, conn: Any, schema: str) -> None:
        with conn.cursor() as cur:
            cur.execute("USE `" + schema.replace("`", "``") + "`")

    def columns(self, conn: Any, table: str) -> list[dict[str, Any]]:
        schema, name = _split_name(table)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT column_name, column_type, is_nullable FROM information_schema.columns"
                " WHERE table_schema = coalesce(%s, DATABASE()) AND table_name = %s"
                " ORDER BY ordinal_position",
                (schema, name),
            )
            rows = cur.fetchall()
        return [{"name": r[0], "type": r[1], "nullable": r[2] == "YES"} for r in rows]

    def column_type(self, conn: Any, type_code: Any) -> str:
        from pymysql.constants import FIELD_TYPE

        names = {v: k for k, v in vars(FIELD_TYPE).items() if isinstance(v, int)}
        return names.get(type_code, "").lower()


# -- SQLite ----------------------------------------------------------------------------------
def sqlite_uri(path: str, *, read_only: bool, create: bool) -> str:
    """The ``file:`` URI of a database file: ``mode=ro`` read-only, else ``rw`` (``rwc``
    creates a missing file). ``:memory:`` stays an in-memory database."""
    if path == ":memory:":
        return "file::memory:"
    mode = "ro" if read_only else ("rwc" if create else "rw")
    return Path(path).expanduser().resolve().as_uri() + f"?mode={mode}"


class SQLite(Dialect):
    name = "sqlite"

    def connect(self, cfg: Mapping[str, Any], password: str | None) -> Any:
        path = str(cfg.get("path") or "")
        if not path:
            raise ConnectError('no SQLite database file ("path") is set')
        options = dict(cfg.get("options") or {})
        uri = sqlite_uri(
            path, read_only=bool(cfg.get("read_only")), create=bool(options.get("create"))
        )
        try:
            conn = sqlite3.connect(
                uri,
                uri=True,
                timeout=float(options.get("timeout", 5.0)),
                check_same_thread=False,
                isolation_level=None,  # autocommit: BEGIN / COMMIT are the user's
            )
        except sqlite3.Error as e:
            raise ConnectError(f"{e}: {path}") from None
        return conn

    def cancel(self, conn: Any, cfg: Mapping[str, Any], password: str | None) -> None:
        conn.interrupt()

    def is_driver_error(self, exc: BaseException) -> bool:
        return isinstance(exc, sqlite3.Error)

    def version(self, conn: Any) -> str:
        return f"SQLite {sqlite3.sqlite_version}"

    def schemas(self, conn: Any) -> tuple[list[str], str | None]:
        rows = conn.execute("PRAGMA database_list").fetchall()
        return [r[1] for r in rows], "main"

    def use_schema(self, conn: Any, schema: str) -> None:
        """SQLite has no default schema to switch: names without one search them all."""

    def columns(self, conn: Any, table: str) -> list[dict[str, Any]]:
        schema, name = _split_name(table)
        quoted = '"' + name.replace('"', '""') + '"'
        prefix = '"' + schema.replace('"', '""') + '".' if schema else ""
        rows = conn.execute(f"PRAGMA {prefix}table_info({quoted})").fetchall()
        return [{"name": r[1], "type": r[2] or "", "nullable": not r[3]} for r in rows]


def dialect(name: str) -> Dialect:
    if name == "postgresql":
        return Postgres()
    if name == "mysql":
        return MySQL()
    if name == "sqlite":
        return SQLite()
    raise ValueError(f"unknown dialect {name!r} (one of {', '.join(DIALECTS)})")
