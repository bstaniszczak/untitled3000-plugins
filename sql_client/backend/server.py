"""The SQL client's backend: run by the editor in the plugin's own environment (psycopg,
PyMySQL, sqlparse), spoken to with JSON-RPC (plugin API 1.2 backends). Every database call
happens here, so a driver that hangs or crashes never touches the editor.

Methods (params → result); errors of our own are ``server.Error`` with the codes below:

* ``plan`` ``{text, mode, caret, sel_start, sel_end, check_risks, count, session?,
  connection?, password?, schema?}`` → ``{statements: [{start, end, sql, risks, count}]}``
  — the statements to run and why each needs a confirmation; ``count`` asks the database
  how many rows a DELETE / UPDATE without WHERE touches (connects when needed).
* ``execute`` ``{session, connection, password, schema, statements, page_size, max_rows}``
  → ``{executed, total, error, cancelled, schema_changed}``; each statement's outcome is
  streamed as progress (``{"kind": "result" | "error", "index", "start", "end", …}``).
  ``schema_changed``: a statement that ran created / dropped / altered something (the
  connection's schema cache is dropped then).
* ``fetch`` ``{session, result, offset, count}`` → ``{id, rows, offset, has_more, total}``.
* ``export`` ``{session, result, path, scope, offset, count, delimiter}`` → ``{rows, path}``.
* ``cancel`` ``{session}`` → ``{cancelled}``; ``close`` ``{session}``.
* ``schemas`` ``{session, connection, password, schema}`` → ``{schemas, current}``.
* ``test`` ``{connection, password}`` → ``{version}``.

The schema cache (``catalog.py``: one per connection, with its own read-only connection; a
password not given is taken from a tab's session of the same connection):

* ``catalog_schemas`` ``{connection, password}`` → ``{schemas, current, search}``.
* ``catalog_objects`` ``{connection, password, schema}`` → ``{tables, views, matviews,
  functions, sequences}`` (lists of ``{name, comment}`` / ``{name, args, kind, result}``).
* ``catalog_table`` ``{connection, password, schema, table}`` → ``{columns, indexes,
  foreign_keys}`` or None.
* ``catalog_ddl`` ``{connection, password, schema, name, kind, args?}`` → ``{ddl}``.
* ``catalog_refresh`` ``{connection}`` → ``{refreshed}`` — forget what was read.
* ``complete`` ``{connection, text, caret, schema}`` → ``{items}`` — never asks for a
  password and waits for the cache only briefly (what is not known is left out).
* ``columns`` ``{connection, schema, table}`` → the columns of a table (the hover; the same
  rules as ``complete``) or None.
* ``clipboard`` ``{text}`` → ``{copied}`` — the system clipboard (the editor's plugin API
  has none).
"""

from __future__ import annotations

from typing import Any

from . import complete as cp
from . import statements as st
from .catalog import (
    LOCK_WAIT_S,
    Catalog,
    CatalogBusy,
    CatalogError,
    Catalogs,
    config_key,
    split_name,
)
from .clipboard import ClipboardError, copy_text
from .dialects import ConnectError
from .export import ExportCancelled
from .sessions import DEFAULT_MAX_ROWS, DEFAULT_PAGE, SessionError, Sessions, test_connection

# error codes of our own (BackendError.code in the editor)
AUTH_FAILED = 1001
CONNECT_FAILED = 1002
NOT_CONNECTED = 1003
BUSY = 1004
NO_RESULT = 1005
ROWS_RELEASED = 1006
CANCELLED = 1007
BAD_REQUEST = 1008
CATALOG_FAILED = 1009
CATALOG_BUSY = 1010

COMPLETE_WAIT_S = 0.5
"""How long completion and hover wait for the schema cache (another request reads it)."""

_SESSION_CODES = {
    "not_connected": NOT_CONNECTED,
    "busy": BUSY,
    "no_result": NO_RESULT,
    "rows_released": ROWS_RELEASED,
}


def _int(params: dict[str, Any], key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(params.get(key, default))
    except (TypeError, ValueError):
        v = default
    return min(max(v, lo), hi)


class Handlers:
    """The request handlers, apart from the runner (tests call them directly)."""

    def __init__(self, server: Any) -> None:
        self.server = server
        self.sessions = Sessions()
        self.catalogs = Catalogs()

    def _error(self, code: int, message: str) -> Exception:
        return self.server.Error(code, message)

    def _connected(self, params: dict[str, Any]) -> Any:
        sid = str(params.get("session") or "")
        cfg = params.get("connection")
        if not sid or not isinstance(cfg, dict):
            raise self._error(BAD_REQUEST, "session and connection are required")
        session = self.sessions.get(sid)
        try:
            session.ensure(cfg, params.get("password"), params.get("schema") or None)
        except ConnectError as e:
            raise self._error(AUTH_FAILED if e.auth else CONNECT_FAILED, str(e)) from None
        except ValueError as e:
            raise self._error(BAD_REQUEST, str(e)) from None
        return session

    def _session(self, params: dict[str, Any]) -> Any:
        session = self.sessions.find(str(params.get("session") or ""))
        if session is None or not session.connected:
            raise self._error(NOT_CONNECTED, "not connected")
        return session

    def _wrap(self, e: SessionError) -> Exception:
        return self._error(_SESSION_CODES.get(e.code, BAD_REQUEST), str(e))

    # -- methods --------------------------------------------------------------------------------
    def plan(self, params: dict[str, Any]) -> dict[str, Any]:
        text = str(params.get("text", ""))
        mode = str(params.get("mode", "caret"))
        if mode not in ("caret", "selection", "file"):
            raise self._error(BAD_REQUEST, f"unknown mode {mode!r}")
        stmts = st.select(
            text,
            mode,
            caret=int(params.get("caret", 0)),
            sel_start=int(params.get("sel_start", 0)),
            sel_end=int(params.get("sel_end", 0)),
        )
        out: list[dict[str, Any]] = []
        session = None
        for s in stmts:
            risks = st.analyze(s.sql) if params.get("check_risks") else []
            count = None
            todo = [r for r in risks if r.count_sql]
            if todo and params.get("count"):
                if session is None:
                    session = self._connected(params)
                count = session.count(str(todo[0].count_sql))
            out.append({**s.as_json(), "risks": [r.as_json() for r in risks], "count": count})
        return {"statements": out}

    def execute(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._connected(params)
        stmts = params.get("statements")
        if not isinstance(stmts, list):
            raise self._error(BAD_REQUEST, "statements must be a list")
        try:
            out = session.run(
                stmts,
                page_size=_int(params, "page_size", DEFAULT_PAGE, 1, 10_000),
                max_rows=_int(params, "max_rows", DEFAULT_MAX_ROWS, 100, 10_000_000),
                progress=self.server.progress,
                cancelled=self.server.cancelled,
            )
        except SessionError as e:
            raise self._wrap(e) from None
        # the statements that ran (the failed one too: part of a script may have run)
        ran = stmts[: int(out.get("executed", 0)) + (1 if out.get("error") else 0)]
        changed = any(st.changes_schema(str(s.get("sql", ""))) for s in ran)
        if changed:
            catalog = self.catalogs.find(params["connection"])
            if catalog is not None:
                with catalog.lock:
                    catalog.invalidate()
        return {**out, "schema_changed": changed}

    def fetch(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._session(params)
        try:
            return session.fetch(
                int(params.get("result", 0)),
                _int(params, "offset", 0, 0, 1 << 62),
                _int(params, "count", DEFAULT_PAGE, 1, 10_000),
            )
        except SessionError as e:
            raise self._wrap(e) from None

    def export(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._session(params)
        path = str(params.get("path") or "")
        if not path:
            raise self._error(BAD_REQUEST, "no file")
        try:
            return session.export(
                int(params.get("result", 0)),
                path,
                scope="page" if params.get("scope") == "page" else "all",
                offset=_int(params, "offset", 0, 0, 1 << 62),
                count=_int(params, "count", DEFAULT_PAGE, 1, 10_000),
                delimiter=str(params.get("delimiter") or ","),
                progress=lambda n: self.server.progress({"rows": n}),
                cancelled=self.server.cancelled,
            )
        except SessionError as e:
            raise self._wrap(e) from None
        except ExportCancelled:
            raise self._error(CANCELLED, "export cancelled") from None
        except OSError as e:
            raise self._error(BAD_REQUEST, f"cannot write {path}: {e.strerror or e}") from None

    def cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self.sessions.find(str(params.get("session") or ""))
        return {"cancelled": bool(session and session.cancel())}

    def close(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"closed": self.sessions.close(str(params.get("session") or ""))}

    def schemas(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._connected(params)
        try:
            names, current = session.schemas()
        except SessionError as e:
            raise self._wrap(e) from None
        return {"schemas": names, "current": current}

    def test(self, params: dict[str, Any]) -> dict[str, Any]:
        cfg = params.get("connection")
        if not isinstance(cfg, dict):
            raise self._error(BAD_REQUEST, "connection is required")
        try:
            return {"version": test_connection(cfg, params.get("password"))}
        except ConnectError as e:
            raise self._error(AUTH_FAILED if e.auth else CONNECT_FAILED, str(e)) from None
        except ValueError as e:
            raise self._error(BAD_REQUEST, str(e)) from None

    # -- the schema cache -------------------------------------------------------------------------
    def _known_password(self, cfg: dict[str, Any]) -> str | None:
        """The password a tab's session of the same connection connected with."""
        key = config_key(cfg)
        for s in self.sessions.all():
            if s.connected and s.password is not None and config_key(s.cfg) == key:
                return s.password
        return None

    def _could_connect(self, cfg: dict[str, Any]) -> bool:
        """Completion and hover connect the catalog only when no password needs to be
        asked for: a SQLite file, or a tab of the same connection is connected."""
        if cfg.get("dialect") == "sqlite":
            return True
        key = config_key(cfg)
        return any(s.connected and config_key(s.cfg) == key for s in self.sessions.all())

    def _catalog(self, params: dict[str, Any], wait: float) -> Catalog:
        """The connection's catalog, connected, with its lock held (release it)."""
        cfg = params.get("connection")
        if not isinstance(cfg, dict):
            raise self._error(BAD_REQUEST, "connection is required")
        catalog = self.catalogs.get(cfg)
        try:
            catalog.acquire(wait)
        except CatalogBusy as e:
            raise self._error(CATALOG_BUSY, str(e)) from None
        try:
            password = params.get("password")
            if password is None:
                password = self._known_password(cfg) or catalog.password
            catalog.ensure(cfg, password)
        except ConnectError as e:
            catalog.lock.release()
            raise self._error(AUTH_FAILED if e.auth else CONNECT_FAILED, str(e)) from None
        except ValueError as e:
            catalog.lock.release()
            raise self._error(BAD_REQUEST, str(e)) from None
        except BaseException:
            catalog.lock.release()
            raise
        return catalog

    def _read(self, params: dict[str, Any], fn: Any) -> Any:
        catalog = self._catalog(params, LOCK_WAIT_S)
        try:
            return fn(catalog)
        except CatalogError as e:
            raise self._error(CATALOG_FAILED, str(e)) from None
        finally:
            catalog.lock.release()

    def catalog_schemas(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._read(params, lambda c: c.get_schemas())

    def catalog_objects(self, params: dict[str, Any]) -> dict[str, Any]:
        schema = str(params.get("schema") or "")
        return self._read(params, lambda c: c.get_objects(schema))

    def catalog_table(self, params: dict[str, Any]) -> dict[str, Any] | None:
        schema, table = str(params.get("schema") or ""), str(params.get("table") or "")
        return self._read(params, lambda c: c.get_table(schema, table))

    def catalog_ddl(self, params: dict[str, Any]) -> dict[str, Any]:
        schema, name = str(params.get("schema") or ""), str(params.get("name") or "")
        kind, args = str(params.get("kind") or ""), params.get("args")
        return self._read(
            params, lambda c: {"ddl": c.ddl(schema, name, kind, str(args) if args else None)}
        )

    def catalog_refresh(self, params: dict[str, Any]) -> dict[str, Any]:
        cfg = params.get("connection")
        catalog = self.catalogs.find(cfg) if isinstance(cfg, dict) else None
        if catalog is None:
            return {"refreshed": False}
        with catalog.lock:
            catalog.invalidate()
        return {"refreshed": True}

    def _quick(self, params: dict[str, Any]) -> Catalog | None:
        """The catalog for completion / hover with its lock held, or None (it could not
        connect without a password prompt, it is busy, connecting failed)."""
        cfg = params.get("connection")
        if not isinstance(cfg, dict):
            return None
        found = self.catalogs.find(cfg)
        if (found is None or not found.connected) and not self._could_connect(cfg):
            return None
        try:
            return self._catalog({"connection": cfg}, COMPLETE_WAIT_S)
        except Exception:
            return None

    def complete(self, params: dict[str, Any]) -> dict[str, Any]:
        text = str(params.get("text", ""))
        caret = _int(params, "caret", len(text), 0, len(text))
        sql, offset = cp.statement_around(text, caret, st.split)
        ctx = cp.context(sql, offset)
        cfg = params.get("connection")
        dialect = str(cfg.get("dialect", "")) if isinstance(cfg, dict) else ""
        if ctx.kind in ("none", "keyword", "after"):
            return {"items": cp.candidates(ctx, NO_CATALOG, dialect)}
        catalog = self._quick(params)
        if catalog is None:
            return {"items": cp.candidates(ctx, NO_CATALOG, dialect)}
        try:
            look = CatalogLookup(catalog, params.get("schema") or None)
            return {"items": cp.candidates(ctx, look, dialect)}
        except CatalogError:
            return {"items": cp.candidates(ctx, NO_CATALOG, dialect)}
        finally:
            catalog.lock.release()

    def columns(self, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        """The columns of a table for the hover (``schema.table`` or a plain name)."""
        parts = split_name(str(params.get("table") or ""))
        if not parts:
            return None
        catalog = self._quick(params)
        if catalog is None:
            return None
        try:
            look = CatalogLookup(catalog, params.get("schema") or None)
            found = look.find_table(parts[-1], parts[-2] if len(parts) >= 2 else None)
            return look.columns(*found) if found is not None else None
        except CatalogError:
            return None
        finally:
            catalog.lock.release()

    def clipboard(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            copy_text(str(params.get("text") or ""))
        except ClipboardError as e:
            raise self._error(BAD_REQUEST, str(e)) from None
        return {"copied": True}


class _NoCatalog:
    """Nothing known about the database: keywords and built-in functions only."""

    def schemas(self) -> list[str]:
        return []

    def search(self) -> list[str]:
        return []

    def objects(self, schema: str) -> dict[str, list[dict[str, Any]]]:
        return {}

    def find_table(self, name: str, schema: str | None) -> tuple[str, str] | None:
        return None

    def columns(self, schema: str, table: str) -> list[dict[str, Any]]:
        return []


NO_CATALOG = _NoCatalog()


class CatalogLookup:
    """:class:`complete.Lookup` on a catalog (its lock held)."""

    def __init__(self, catalog: Catalog, schema: str | None) -> None:
        self.catalog = catalog
        self._search = catalog.search(schema)

    def schemas(self) -> list[str]:
        return list(self.catalog.get_schemas().get("schemas", []))

    def search(self) -> list[str]:
        return self._search

    def objects(self, schema: str) -> dict[str, list[dict[str, Any]]]:
        return self.catalog.get_objects(schema)

    def find_table(self, name: str, schema: str | None) -> tuple[str, str] | None:
        return self.catalog.find_table(name, schema, self._search)

    def columns(self, schema: str, table: str) -> list[dict[str, Any]]:
        return list((self.catalog.get_table(schema, table) or {}).get("columns", []))


METHODS = (
    "plan",
    "execute",
    "fetch",
    "export",
    "cancel",
    "close",
    "schemas",
    "columns",
    "test",
    "catalog_schemas",
    "catalog_objects",
    "catalog_table",
    "catalog_ddl",
    "catalog_refresh",
    "complete",
    "clipboard",
)


def setup(server: Any) -> Handlers:
    handlers = Handlers(server)
    for name in METHODS:
        server.method(name)(getattr(handlers, name))
    server.on_shutdown(handlers.sessions.close_all)
    server.on_shutdown(handlers.catalogs.close_all)
    return handlers
