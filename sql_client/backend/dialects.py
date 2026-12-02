"""The databases: how to connect (read-only at the session level), cancel a running
statement, read errors, list schemas. The drivers are imported when first
needed, so a missing one only affects its own dialect.

* PostgreSQL — psycopg 3: autocommit, ``SET default_transaction_read_only = on`` for a
  read-only connection, ``cancel_safe()``; queries are read through a scrollable
  server-side cursor ``WITH HOLD``. A password from the editor's secrets, else libpq's own
  ``PGPASSWORD`` / ``~/.pgpass``.
* MySQL / MariaDB — PyMySQL: autocommit, ``SET SESSION TRANSACTION READ ONLY``,
  ``KILL QUERY`` from a second connection; rows are streamed (``SSCursor``). Without a
  password: ``MYSQL_PWD``, then the ``[client]`` section of ``~/.my.cnf``. Never
  ``LOAD DATA LOCAL`` (``local_infile`` is off whatever the options say).
* SQLite — the standard library: ``mode=ro`` (read-only) or ``mode=rw`` URIs (``rwc``
  with the option ``"create": true``), ``interrupt()``.

A **project connection** (``cfg["layer"] == "project"``, ``cfg["root"]`` its folder) gets the
rules of :mod:`policy` once more here — only its harmless options, files inside the project
(links followed one by one, before anything opens them) — and **none of this machine's
credentials**: no ``MYSQL_PWD`` or ``~/.my.cnf``; for libpq an explicit empty password (not
``PGPASSWORD``), a password file that does not exist (not ``~/.pgpass``), no service (a
``PGSERVICE`` in the environment refuses the connection), no client certificate
(``sslcertmode=disable``), no GSSAPI encryption (``gssencmode=disable``: a Kerberos
handshake with the ticket cache) and no Windows / Kerberos single sign-on
(``require_auth=!gss,!sspi``: libpq would answer a server's SSPI request with the Windows
login's NTLM handshake). Its password is the one the editor sends, or none.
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

from . import policy

DIALECTS = ("postgresql", "mysql", "sqlite")
CONNECT_TIMEOUT_S = 10
CATALOG_READ_TIMEOUT_S = 30
"""PyMySQL's read / write timeout of a schema cache connection (its catalog queries)."""
APP_NAME = "Untitled 3000"
NO_PASSFILE = str(Path(__file__).with_name("no-such.pgpass"))
"""The libpq password file of a project connection: one that does not exist."""
PROJECT_REQUIRE_AUTH = "!gss,!sspi"
LIBPQ_REQUIRE_AUTH = 160000
"""The first libpq with ``require_auth`` and ``sslcertmode`` (16)."""
_CLIENT_LOCAL_FILES = 1 << 7  # PyMySQL's CLIENT.LOCAL_FILES capability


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


def is_project(cfg: Mapping[str, Any]) -> bool:
    """A connection from a project's ``.untitled/project.json``."""
    return cfg.get("layer") == policy.PROJECT


def _root(cfg: Mapping[str, Any]) -> str | None:
    return str(cfg.get("root") or "") or None


def driver_options(dialect_name: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
    """``cfg["options"]`` as the driver may get them (:func:`policy.check_options` by the
    connection's layer); a project's files followed link by link — a link out of the project
    raises :class:`ConnectError` before anything opens it."""
    project = is_project(cfg)
    root = _root(cfg)
    options = policy.check_options(
        dialect_name,
        cfg.get("options") or {},
        layer=policy.PROJECT if project else policy.USER,
        root=root,
    )[0]
    if project:
        for key in sorted(policy.PATH_OPTIONS & options.keys()):
            if key == "sslrootcert" and options[key] == "system":
                continue
            why = policy.escapes_root(str(options[key]), root or "")
            if why is not None:
                raise ConnectError(f'the option "{key}": {why}')
    return options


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


# -- PostgreSQL ------------------------------------------------------------------------------
class Postgres(Dialect):
    name = "postgresql"
    concurrent_results = True
    server_cursor = True

    def params(self, cfg: Mapping[str, Any], password: str | None) -> dict[str, Any]:
        """The keyword arguments of ``psycopg.connect`` (without ``autocommit``)."""
        params = _clean(
            {
                "host": cfg.get("host"),
                "port": cfg.get("port"),
                "dbname": cfg.get("database"),
                "user": cfg.get("user"),
                "password": password,
                "connect_timeout": CONNECT_TIMEOUT_S,
                "application_name": APP_NAME,
                **driver_options(self.name, cfg),
            }
        )
        if is_project(cfg):
            # none of this machine's credentials for a server a project file names
            if os.environ.get("PGSERVICE"):
                raise ConnectError(
                    "PGSERVICE is set in the environment: a project connection does not use "
                    "libpq services (they can hold passwords) — put the connection in your "
                    "user settings"
                )
            params["password"] = password if password is not None else ""  # not PGPASSWORD
            params["passfile"] = NO_PASSFILE  # not ~/.pgpass, not PGPASSFILE
            params["require_auth"] = PROJECT_REQUIRE_AUTH  # no SSPI / Kerberos sign-on
            params["sslcertmode"] = "disable"  # no client certificate of this machine
            # no GSSAPI encryption either: it would start a Kerberos handshake (this
            # machine's ticket cache, PGGSSENCMODE) with the project's host before any
            # authentication request
            params["gssencmode"] = "disable"
        return params

    def connect(self, cfg: Mapping[str, Any], password: str | None) -> Any:
        import psycopg

        params = self.params(cfg, password)
        if is_project(cfg) and psycopg.pq.version() < LIBPQ_REQUIRE_AUTH:
            raise ConnectError(
                f"project connections need libpq 16 or newer (this is {psycopg.pq.version()}):"
                " older ones cannot refuse single sign-on and client certificates"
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
        except (psycopg.Error, TypeError, ValueError) as e:  # a bad option
            raise ConnectError(_first_line(str(e)) or type(e).__name__) from None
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
        try:
            port = int(cfg.get("port") or 3306)
        except (TypeError, ValueError):
            raise ConnectError(f"bad port {cfg.get('port')!r}") from None
        params: dict[str, Any] = {
            "host": cfg.get("host") or "localhost",
            "port": port,
            "user": cfg.get("user") or None,
            "database": cfg.get("database") or None,
            "connect_timeout": CONNECT_TIMEOUT_S,
            "autocommit": True,
            "charset": "utf8mb4",
            "program_name": APP_NAME,
        }
        project = is_project(cfg)
        if password is None and not project:  # a project connection: never MYSQL_PWD
            password = os.environ.get("MYSQL_PWD")
        params["password"] = password or ""
        options = driver_options(self.name, cfg)
        if not project and "read_default_file" not in options and not password:
            mycnf = Path.home() / ".my.cnf"  # a project connection: never ~/.my.cnf
            if mycnf.is_file():
                options["read_default_file"] = str(mycnf)
        params.update(options)
        params["local_infile"] = False  # LOAD DATA LOCAL: a server could read any file
        if "client_flag" in params:
            try:
                params["client_flag"] = int(params["client_flag"]) & ~_CLIENT_LOCAL_FILES
            except (TypeError, ValueError):
                raise ConnectError(f"bad client_flag {params['client_flag']!r}") from None
        if cfg.get("catalog"):  # the schema cache: its catalog queries never hang for ever
            params["read_timeout"] = params["write_timeout"] = CATALOG_READ_TIMEOUT_S
        return params

    def connect(self, cfg: Mapping[str, Any], password: str | None) -> Any:
        import pymysql

        params = self._params(cfg, password)
        try:
            conn = pymysql.connect(**params)
        except pymysql.err.OperationalError as e:
            code = e.args[0] if e.args else None
            msg = e.args[1] if len(e.args) > 1 else str(e)
            raise ConnectError(str(msg), auth=code == MYSQL_ACCESS_DENIED) from None
        except (pymysql.err.MySQLError, OSError, TypeError, ValueError, LookupError) as e:
            raise ConnectError(str(e) or type(e).__name__) from None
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
        options = driver_options(self.name, cfg)
        if is_project(cfg) and path != ":memory:":
            # the text first (no network path, nothing outside the project), then link by
            # link — all before resolve() and sqlite3 open anything
            root = _root(cfg) or ""
            full, why = policy.project_path(path, root or None)
            if full is None:
                raise ConnectError(f"{path}: {why}")
            why = policy.escapes_root(full, root)
            if why is not None:
                raise ConnectError(why)
            path = full
        try:
            timeout = float(options.get("timeout", 5.0))
        except (TypeError, ValueError):
            raise ConnectError(f"bad timeout {options.get('timeout')!r}") from None
        uri = sqlite_uri(
            path, read_only=bool(cfg.get("read_only")), create=bool(options.get("create"))
        )
        try:
            conn = sqlite3.connect(
                uri,
                uri=True,
                timeout=timeout,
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


def dialect(name: str) -> Dialect:
    if name == "postgresql":
        return Postgres()
    if name == "mysql":
        return MySQL()
    if name == "sqlite":
        return SQLite()
    raise ValueError(f"unknown dialect {name!r} (one of {', '.join(DIALECTS)})")
