"""Database sessions of the backend: one per editor tab (its session id), each with its
own connection, the results of its last run and a lock — the backend runs requests in
worker threads, several at once, but one connection serves one request at a time (a
``cancel`` never waits for the lock: it interrupts the statement that holds it).

Results are read page by page: PostgreSQL queries through a scrollable server-side
cursor (any page, nothing kept here), everything else forward only, the rows read so far
kept up to ``max_rows`` (paging back reads them from there).
"""

from __future__ import annotations

import contextlib
import itertools
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import statements as st
from .dialects import ConnectError, Dialect, dialect
from .export import write_csv
from .values import display_rows, numeric_columns

BATCH = 1000
DEFAULT_PAGE = 500
DEFAULT_MAX_ROWS = 100_000
MAX_LIVE_RESULTS = 20
COUNT_TIMEOUT_S = 2.0
LOCK_WAIT_S = 1.0

_cursor_ids = itertools.count(1)


class SessionError(Exception):
    """A request the session cannot serve; ``code`` names why (see ``server.py``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _declare_prefix(name: str) -> str:
    """What psycopg puts before a query read through a server-side cursor (PostgreSQL's
    error positions count it too)."""
    return f'DECLARE "{name}" SCROLL CURSOR WITH HOLD FOR '


@dataclass
class Column:
    name: str
    type: str
    numeric: bool = False

    def as_json(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type, "numeric": self.numeric}


@dataclass
class ResultSet:
    """The rows of one statement. ``scrollable``: random access through the cursor;
    otherwise ``cache`` holds rows ``0..len-1`` read so far (at most ``max_rows``)."""

    id: int
    sql: str
    columns: list[Column]
    cursor: Any
    scrollable: bool
    query: bool
    max_rows: int = DEFAULT_MAX_ROWS
    cache: list[Sequence[Any]] = field(default_factory=list)
    complete: bool = False
    total: int | None = None
    released: bool = False  # closed before its end was read

    @property
    def live(self) -> bool:
        return self.cursor is not None

    def _fill(self, upto: int) -> None:
        while len(self.cache) < upto and not self.complete and self.cursor is not None:
            want = min(upto - len(self.cache), BATCH)
            batch = self.cursor.fetchmany(want)
            self.cache.extend(batch)
            if len(batch) < want:
                self.complete = True
                self.total = len(self.cache)

    def page(self, offset: int, count: int) -> tuple[list[Sequence[Any]], bool]:
        """Rows ``offset .. offset + count - 1`` and whether more rows follow."""
        offset, count = max(offset, 0), max(count, 1)
        if self.scrollable and self.cursor is not None:
            self.cursor.scroll(offset, mode="absolute")
            rows = list(self.cursor.fetchmany(count + 1))
            more = len(rows) > count
            if not more:
                self.complete = True
                self.total = offset + len(rows)
            return rows[:count], more
        if offset >= self.max_rows:
            raise SessionError(
                "rows_released",
                f"only the first {self.max_rows} rows are kept for the grid "
                "(sql_client.max_rows) — export all rows to CSV",
            )
        if self.released and offset + count > len(self.cache) and not self.complete:
            raise SessionError(
                "rows_released",
                "the rest of this result was released when the next statement ran — "
                "run it again to see more",
            )
        self._fill(min(offset + count + 1, self.max_rows))
        rows = self.cache[offset : offset + count]
        more = len(self.cache) > offset + count or (
            not self.complete and len(self.cache) >= self.max_rows
        )
        return rows, more

    def can_stream_all(self) -> bool:
        return self.scrollable or self.complete or self.cursor is not None

    def iter_all(self) -> Iterator[Sequence[Sequence[Any]]]:
        """Every row, in batches — through the cursor, the rows kept first."""
        if self.scrollable and self.cursor is not None:
            self.cursor.scroll(0, mode="absolute")
            n = 0
            while True:
                batch = self.cursor.fetchmany(BATCH)
                if not batch:
                    break
                n += len(batch)
                yield batch
            self.complete, self.total = True, n
            return
        n = len(self.cache)
        for i in range(0, n, BATCH):
            yield self.cache[i : i + BATCH]
        while not self.complete and self.cursor is not None:
            batch = self.cursor.fetchmany(BATCH)
            if not batch:
                self.complete, self.total = True, n
                break
            n += len(batch)
            room = self.max_rows - len(self.cache)
            if room > 0:  # the grid keeps what fits; the rest only goes to the file
                self.cache.extend(batch[:room])
            yield batch

    def close(self, stop: Callable[[Any], None] | None = None) -> None:
        cur, self.cursor = self.cursor, None
        if cur is None:
            return
        if not self.complete and not self.scrollable:
            self.released = True
            if stop is not None:
                stop(cur)
                return
        with contextlib.suppress(Exception):
            cur.close()

    def summary(self) -> dict[str, Any]:
        return {"id": self.id, "columns": [c.as_json() for c in self.columns]}


def _config_key(cfg: Mapping[str, Any]) -> tuple[Any, ...]:
    keys = ("dialect", "host", "port", "database", "user", "path", "read_only")
    opts = cfg.get("options") or {}
    return (*[cfg.get(k) for k in keys], tuple(sorted((str(k), repr(v)) for k, v in opts.items())))


class Session:
    def __init__(self, sid: str) -> None:
        self.id = sid
        self.lock = threading.RLock()
        self.dialect: Dialect | None = None
        self.cfg: dict[str, Any] = {}
        self.password: str | None = None
        self.conn: Any = None
        self.schema: str | None = None
        self.results: dict[int, ResultSet] = {}
        self.running = False
        self.cancel_event = threading.Event()
        self._result_ids = itertools.count(1)

    # -- connection -----------------------------------------------------------------------------
    def ensure(
        self, cfg: Mapping[str, Any], password: str | None, schema: str | None = None
    ) -> None:
        """Connected with ``cfg`` (reconnects when it changed or the connection died)."""
        with self.lock:
            if self.conn is not None and (
                _config_key(cfg) != _config_key(self.cfg)
                or self.dialect is None
                or not self.dialect.alive(self.conn)
            ):
                self._disconnect()
            if self.conn is None:
                d = dialect(str(cfg.get("dialect", "")))
                self.conn = d.connect(cfg, password)
                self.dialect, self.cfg, self.password = d, dict(cfg), password
                self.schema = None
            if schema and schema != self.schema:
                assert self.dialect is not None
                self.dialect.use_schema(self.conn, schema)
                self.schema = schema

    @property
    def connected(self) -> bool:
        return self.conn is not None

    def _disconnect(self) -> None:
        self._close_results()
        conn, self.conn = self.conn, None
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()

    def close(self) -> None:
        self.cancel()
        with self.lock:
            self._disconnect()

    def _stop(self, cursor: Any) -> None:
        assert self.dialect is not None
        self.dialect.stop_stream(self.conn, cursor, self.cfg, self.password)

    def _close_results(self) -> None:
        for r in self.results.values():
            r.close(self._stop if self.conn is not None else None)
        self.results.clear()

    def _require(self) -> Dialect:
        if self.conn is None or self.dialect is None:
            raise SessionError("not_connected", "not connected")
        return self.dialect

    def _lock_or_busy(self) -> None:
        if not self.lock.acquire(timeout=LOCK_WAIT_S):
            raise SessionError("busy", "a statement is running in this tab")

    # -- running --------------------------------------------------------------------------------
    def cancel(self) -> bool:
        """Interrupt what runs now (without waiting for the lock); False: nothing ran."""
        self.cancel_event.set()
        if not self.running or self.conn is None or self.dialect is None:
            return False
        self.dialect.cancel(self.conn, self.cfg, self.password)
        return True

    def run(
        self,
        statements: Sequence[Mapping[str, Any]],
        *,
        page_size: int = DEFAULT_PAGE,
        max_rows: int = DEFAULT_MAX_ROWS,
        progress: Callable[[dict[str, Any]], None] = lambda _: None,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> dict[str, Any]:
        """Run ``statements`` (``{"sql", "start", "end"}``) one after another; each outcome
        goes to ``progress`` as it is known; the first error stops the run."""
        with self.lock:
            d = self._require()
            self.cancel_event.clear()
            self.running = True
            self._close_results()
            done = 0
            error = False
            try:
                for i, stmt in enumerate(statements):
                    if self.cancel_event.is_set() or cancelled():
                        break
                    if not d.concurrent_results:
                        for r in self.results.values():
                            r.close(self._stop)
                    base = {
                        "kind": "result",
                        "index": i,
                        "start": stmt.get("start"),
                        "end": stmt.get("end"),
                    }
                    t0 = time.perf_counter()
                    try:
                        out = self._execute(d, str(stmt["sql"]), page_size, max_rows)
                    except Exception as e:
                        if not d.is_driver_error(e) and not isinstance(e, SessionError):
                            raise
                        info = getattr(e, "u3k_info", None) or d.error(e).as_json()
                        progress(
                            {
                                **base,
                                "kind": "error",
                                **info,
                                "cancelled": self.cancel_event.is_set(),
                                "duration_ms": _ms(t0),
                            }
                        )
                        if not d.alive(self.conn):
                            self._disconnect()
                        error = True
                        break
                    progress({**base, **out, "duration_ms": _ms(t0)})
                    done += 1
                    if len([r for r in self.results.values() if r.live]) > MAX_LIVE_RESULTS:
                        oldest = min(r.id for r in self.results.values() if r.live)
                        self.results[oldest].close(self._stop)
            finally:
                self.running = False
            return {
                "executed": done,
                "total": len(statements),
                "error": error,
                "cancelled": self.cancel_event.is_set() and not error,
            }

    def _execute(self, d: Dialect, sql: str, page_size: int, max_rows: int) -> dict[str, Any]:
        query = st.is_query(sql)
        if d.server_cursor and query:
            name = f"u3k_{next(_cursor_ids)}"
            cur = self.conn.cursor(name=name, scrollable=True, withhold=True)
            try:
                cur.execute(sql)
            except Exception as e:
                with contextlib.suppress(Exception):
                    cur.close()
                if d.is_driver_error(e):
                    info = d.error(e).as_json()
                    if info.get("position"):
                        pos = int(info["position"]) - len(_declare_prefix(name))
                        info["position"] = pos if pos >= 1 else None
                    e.u3k_info = info  # type: ignore[attr-defined]
                raise
            scrollable = True
        else:
            cur = d.cursor(self.conn)
            try:
                cur.execute(sql)
            except Exception:
                with contextlib.suppress(Exception):
                    cur.close()
                raise
            scrollable = False
        if cur.description is None:
            count = cur.rowcount
            status = d.status(cur)
            with contextlib.suppress(Exception):
                cur.close()
            rows = count if isinstance(count, int) and count >= 0 else None
            return {"result": None, "rowcount": rows, "status": status}
        columns = [Column(str(c[0]), d.column_type(self.conn, c[1])) for c in cur.description]
        rs = ResultSet(next(self._result_ids), sql, columns, cur, scrollable, query, max_rows)
        self.results[rs.id] = rs
        rows, more = rs.page(0, page_size)
        for c, num in zip(columns, numeric_columns(rows, len(columns)), strict=True):
            c.numeric = num
        return {
            "result": {
                **rs.summary(),
                "rows": display_rows(rows),
                "offset": 0,
                "has_more": more,
                "total": rs.total,
            },
            "rowcount": None,
            "status": d.status(cur) if not scrollable else None,
        }

    def fetch(self, result_id: int, offset: int, count: int) -> dict[str, Any]:
        self._lock_or_busy()
        try:
            rs = self._result(result_id)
            rows, more = rs.page(offset, count)
            return {
                "id": rs.id,
                "rows": display_rows(rows),
                "offset": offset,
                "has_more": more,
                "total": rs.total,
            }
        finally:
            self.lock.release()

    def _result(self, result_id: int) -> ResultSet:
        rs = self.results.get(result_id)
        if rs is None:
            raise SessionError("no_result", "this result is gone — run the statement again")
        if not rs.live and not rs.complete and not rs.cache:
            raise SessionError("no_result", "this result is gone — run the statement again")
        return rs

    def export(
        self,
        result_id: int,
        path: str,
        *,
        scope: str = "all",
        offset: int = 0,
        count: int = DEFAULT_PAGE,
        delimiter: str = ",",
        progress: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> dict[str, Any]:
        """Write the result (``scope`` ``"all"``) or one page to a CSV file, streamed."""
        self._lock_or_busy()
        try:
            d = self._require()
            rs = self._result(result_id)
            names = [c.name for c in rs.columns]
            self.cancel_event.clear()

            def stop() -> bool:
                return self.cancel_event.is_set() or cancelled()

            if scope == "page":
                rows, _ = rs.page(offset, count)
                n = write_csv(path, names, [rows], delimiter=delimiter, cancelled=stop)
            elif rs.can_stream_all() and not (rs.released and not rs.complete):
                n = write_csv(
                    path,
                    names,
                    rs.iter_all(),
                    delimiter=delimiter,
                    cancelled=stop,
                    progress=progress,
                )
            elif rs.query:
                n = self._export_again(d, rs.sql, path, names, delimiter, stop, progress)
            else:
                raise SessionError(
                    "rows_released",
                    "the rest of this result was released — run the statement again to export it",
                )
            return {"rows": n, "path": path}
        finally:
            self.lock.release()

    def _export_again(
        self,
        d: Dialect,
        sql: str,
        path: str,
        names: list[str],
        delimiter: str,
        stop: Callable[[], bool],
        progress: Callable[[int], None] | None,
    ) -> int:
        if not d.concurrent_results:
            for r in self.results.values():
                r.close(self._stop)
        if d.server_cursor:
            cur = self.conn.cursor(name=f"u3k_{next(_cursor_ids)}", withhold=True)
        else:
            cur = d.cursor(self.conn)
        self.running = True
        try:
            cur.execute(sql)

            def batches() -> Iterator[Sequence[Sequence[Any]]]:
                while batch := cur.fetchmany(BATCH):
                    yield batch

            return write_csv(
                path, names, batches(), delimiter=delimiter, cancelled=stop, progress=progress
            )
        finally:
            self.running = False
            with contextlib.suppress(Exception):
                cur.close()

    # -- metadata -------------------------------------------------------------------------------
    def count(self, sql: str, timeout: float = COUNT_TIMEOUT_S) -> int | None:
        """``SELECT COUNT(*) …`` with a short timeout; None when it fails, times out or the
        session is busy."""
        if not self.lock.acquire(timeout=0.2):
            return None
        try:
            d = self._require()
            timer = threading.Timer(timeout, lambda: self._cancel_quietly(d))
            self.running = True
            timer.start()
            try:
                cur = d.cursor(self.conn)
                try:
                    cur.execute(sql)
                    row = cur.fetchone()
                    with contextlib.suppress(Exception):
                        while cur.fetchone() is not None:
                            pass
                finally:
                    with contextlib.suppress(Exception):
                        cur.close()
                return int(row[0]) if row else None
            except Exception:
                return None
            finally:
                timer.cancel()
                self.running = False
        finally:
            self.lock.release()

    def _cancel_quietly(self, d: Dialect) -> None:
        with contextlib.suppress(Exception):
            if self.running and self.conn is not None:
                d.cancel(self.conn, self.cfg, self.password)

    def schemas(self) -> tuple[list[str], str | None]:
        self._lock_or_busy()
        try:
            names, current = self._require().schemas(self.conn)
            return names, self.schema or current
        finally:
            self.lock.release()

    def columns(self, table: str) -> list[dict[str, Any]] | None:
        if not self.lock.acquire(timeout=0.2):
            return None
        try:
            if self.conn is None or self.dialect is None:
                return None
            try:
                return self.dialect.columns(self.conn, table)
            except Exception:
                return None
        finally:
            self.lock.release()


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


class Sessions:
    """Every session of the backend, by id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def get(self, sid: str) -> Session:
        with self._lock:
            s = self._sessions.get(sid)
            if s is None:
                s = self._sessions[sid] = Session(sid)
            return s

    def find(self, sid: str) -> Session | None:
        with self._lock:
            return self._sessions.get(sid)

    def close(self, sid: str) -> bool:
        with self._lock:
            s = self._sessions.pop(sid, None)
        if s is None:
            return False
        s.close()
        return True

    def close_all(self) -> None:
        with self._lock:
            all_, self._sessions = list(self._sessions.values()), {}
        for s in all_:
            with contextlib.suppress(Exception):
                s.close()


def test_connection(cfg: Mapping[str, Any], password: str | None) -> str:
    """Connect, ask the server's version, disconnect. Raises :class:`ConnectError`."""
    d = dialect(str(cfg.get("dialect", "")))
    conn = d.connect(cfg, password)
    try:
        return d.version(conn)
    finally:
        with contextlib.suppress(Exception):
            conn.close()


__all__ = [
    "ConnectError",
    "ResultSet",
    "Session",
    "SessionError",
    "Sessions",
    "test_connection",
]
