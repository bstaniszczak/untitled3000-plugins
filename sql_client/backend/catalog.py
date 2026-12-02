"""The schema cache: one per connection (by its settings), with a connection of its own —
always read-only, never a tab's — so browsing the schema or completing a name never waits
for a statement that runs in a tab. It feeds the editor's *Databases* tree, the completion
and the hover. Filled lazily (a schema's objects when first asked for, a table's columns
when first asked for), dropped by :meth:`Catalog.invalidate` (the tree's refresh, a DDL
statement that ran in a tab).
"""

from __future__ import annotations

import contextlib
import re
import threading
from collections.abc import Mapping
from typing import Any

from .dialects import ConnectError, Dialect, dialect
from .meta import empty_objects, meta_for

_PART = re.compile(r'"(?:[^"]|"")+"|`(?:[^`]|``)+`|[\w$]+')

LOCK_WAIT_S = 15.0
"""How long a tree request waits for another request of the same catalog."""


class CatalogBusy(Exception):
    """The catalog is busy with another request (completion does not wait)."""


class CatalogError(Exception):
    """Reading the catalog failed (the database's message)."""


def unquote(part: str) -> str:
    """A quoted name without its quotes (``"a""b"`` → ``a"b``; MySQL's backticks too); a
    plain name as it is."""
    if len(part) >= 2 and part[0] == part[-1] and part[0] in '"`':
        q = part[0]
        return part[1:-1].replace(q + q, q)
    return part


def split_name(name: str) -> list[str]:
    """``public."My Table"`` → ``["public", "My Table"]``."""
    return [unquote(p) for p in _PART.findall(name)]


def config_key(cfg: Mapping[str, Any]) -> tuple[Any, ...]:
    keys = ("dialect", "host", "port", "database", "user", "path", "layer", "root")
    opts = cfg.get("options") or {}
    return (*[cfg.get(k) for k in keys], tuple(sorted((str(k), repr(v)) for k, v in opts.items())))


class Catalog:
    def __init__(self, key: tuple[Any, ...]) -> None:
        self.key = key
        self.lock = threading.RLock()
        self.dialect: Dialect | None = None
        self.cfg: dict[str, Any] = {}
        self.password: str | None = None
        self.conn: Any = None
        self.schema_info: dict[str, Any] | None = None
        self.objects: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.tables: dict[tuple[str, str], dict[str, Any] | None] = {}

    # -- connection -----------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self.conn is not None

    def acquire(self, wait: float) -> None:
        if not self.lock.acquire(timeout=wait):
            raise CatalogBusy("the schema is being read")

    def ensure(self, cfg: Mapping[str, Any], password: str | None) -> None:
        """Connected (read-only); call with the lock held. Raises :class:`ConnectError`."""
        if self.conn is not None and self.dialect is not None and self.dialect.alive(self.conn):
            return
        self._disconnect()
        d = dialect(str(cfg.get("dialect", "")))
        settings = {**cfg, "read_only": True, "catalog": True}
        if d.name == "sqlite":
            options = dict(settings.get("options") or {})
            options.pop("create", None)  # never create a missing file just to read it
            options["timeout"] = min(float(options.get("timeout", 1.0)), 1.0)
            settings["options"] = options
        self.conn = d.connect(settings, password)
        self.dialect, self.cfg, self.password = d, dict(cfg), password

    def _disconnect(self) -> None:
        conn, self.conn = self.conn, None
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()

    def close(self) -> None:
        with self.lock:
            self._disconnect()
            self.invalidate()

    def invalidate(self) -> None:
        self.schema_info = None
        self.objects.clear()
        self.tables.clear()

    def _read(self, fn: Any, *args: Any) -> Any:
        d = self.dialect
        assert d is not None and self.conn is not None
        try:
            return fn(self.conn, *args)
        except Exception as e:
            if not d.is_driver_error(e):
                raise
            if not d.alive(self.conn):
                self._disconnect()
            raise CatalogError(d.error(e).message) from None

    # -- reading (lock held) --------------------------------------------------------------------
    @property
    def meta(self) -> Any:
        assert self.dialect is not None
        return meta_for(self.dialect.name)

    def get_schemas(self) -> dict[str, Any]:
        info = self.schema_info
        if info is None:
            info = self.schema_info = self._read(self.meta.schemas)
        return info

    def get_objects(self, schema: str) -> dict[str, list[dict[str, Any]]]:
        if schema not in self.objects:
            self.objects[schema] = self._read(self.meta.objects, schema)
        return self.objects[schema]

    def cached_objects(self, schema: str) -> dict[str, list[dict[str, Any]]]:
        return self.objects.get(schema) or empty_objects()

    def get_table(self, schema: str, table: str) -> dict[str, Any] | None:
        key = (schema, table)
        if key not in self.tables:
            self.tables[key] = self._read(self.meta.table, schema, table)
        return self.tables[key]

    def ddl(self, schema: str, name: str, kind: str, args: str | None) -> str | None:
        return self._read(self.meta.ddl, schema, name, kind, args)

    def search(self, schema: str | None) -> list[str]:
        """Where a name without a schema is looked for: the tab's schema (PostgreSQL: then
        ``public``), else the connection's own search path."""
        info = self.get_schemas()
        d = self.dialect.name if self.dialect is not None else ""
        if schema:
            return [schema, "public"] if d == "postgresql" and schema != "public" else [schema]
        out = [str(s) for s in info.get("search") or []]
        if not out and info.get("current"):
            out = [str(info["current"])]
        return out

    def find_table(
        self, name: str, schema: str | None, search: list[str]
    ) -> tuple[str, str] | None:
        """The schema and exact name of a table / view called ``name`` (case-insensitive
        unless spelled exactly)."""
        schemas = [schema] if schema else search
        known = {s.lower(): s for s in self.get_schemas().get("schemas", [])}
        for s in schemas:
            s = known.get(s.lower(), s)
            objs = self.get_objects(s)
            names = [o["name"] for k in ("tables", "views", "matviews") for o in objs[k]]
            if name in names:
                return s, name
            lower = [n for n in names if n.lower() == name.lower()]
            if lower:
                return s, lower[0]
        return None


class Catalogs:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._all: dict[tuple[Any, ...], Catalog] = {}

    def get(self, cfg: Mapping[str, Any]) -> Catalog:
        key = config_key(cfg)
        with self._lock:
            c = self._all.get(key)
            if c is None:
                c = self._all[key] = Catalog(key)
            return c

    def find(self, cfg: Mapping[str, Any]) -> Catalog | None:
        with self._lock:
            return self._all.get(config_key(cfg))

    def close_all(self) -> None:
        with self._lock:
            all_, self._all = list(self._all.values()), {}
        for c in all_:
            with contextlib.suppress(Exception):
                c.close()


__all__ = [
    "Catalog",
    "CatalogBusy",
    "CatalogError",
    "Catalogs",
    "ConnectError",
    "config_key",
    "split_name",
    "unquote",
]
