"""The SQL client's backend: run by the editor in the plugin's own environment (psycopg,
PyMySQL, sqlparse), spoken to with JSON-RPC (plugin API 1.2 backends). Every database call
happens here, so a driver that hangs or crashes never touches the editor.

Methods (params → result); errors of our own are ``server.Error`` with the codes below:

* ``plan`` ``{text, mode, caret, sel_start, sel_end, check_risks, count, session?,
  connection?, password?, schema?}`` → ``{statements: [{start, end, sql, risks, count}]}``
  — the statements to run and why each needs a confirmation; ``count`` asks the database
  how many rows a DELETE / UPDATE without WHERE touches (connects when needed).
* ``execute`` ``{session, connection, password, schema, statements, page_size, max_rows}``
  → ``{executed, total, error, cancelled}``; each statement's outcome is streamed as
  progress (``{"kind": "result" | "error", "index", "start", "end", …}``).
* ``fetch`` ``{session, result, offset, count}`` → ``{id, rows, offset, has_more, total}``.
* ``export`` ``{session, result, path, scope, offset, count, delimiter}`` → ``{rows, path}``.
* ``cancel`` ``{session}`` → ``{cancelled}``; ``close`` ``{session}``.
* ``schemas`` ``{session, connection, password, schema}`` → ``{schemas, current}``.
* ``columns`` ``{session, table}`` → a list of ``{name, type, nullable}`` or None.
* ``test`` ``{connection, password}`` → ``{version}``.
"""

from __future__ import annotations

from typing import Any

from . import statements as st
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
            return session.run(
                stmts,
                page_size=_int(params, "page_size", DEFAULT_PAGE, 1, 10_000),
                max_rows=_int(params, "max_rows", DEFAULT_MAX_ROWS, 100, 10_000_000),
                progress=self.server.progress,
                cancelled=self.server.cancelled,
            )
        except SessionError as e:
            raise self._wrap(e) from None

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

    def columns(self, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        session = self.sessions.find(str(params.get("session") or ""))
        if session is None:
            return None
        return session.columns(str(params.get("table") or ""))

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


METHODS = ("plan", "execute", "fetch", "export", "cancel", "close", "schemas", "columns", "test")


def setup(server: Any) -> Handlers:
    handlers = Handlers(server)
    for name in METHODS:
        server.method(name)(getattr(handlers, name))
    server.on_shutdown(handlers.sessions.close_all)
    return handlers
