"""The *Databases* tree (plugin API 1.3 tree views): connection → schema (MySQL: database;
SQLite: none) → *Tables*, *Views*, *Materialized Views*, *Functions / Procedures*,
*Sequences* → a table's *Columns*, *Indexes*, *Foreign Keys*. Every level is read lazily
from the backend's schema cache (``catalog_*`` requests; a password is asked for like
everywhere else) and kept here until the tree is refreshed.

Its context menu (``contributes.menus`` → ``tree/sql_client.databases``) runs the commands
of this module: *Select First 100 Rows*, *Open Console Here*, *Copy Name*, *Insert Name at
Caret*, *Show DDL*, *Refresh*. Standard library and ``untitled3000.api`` only.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from untitled3000 import api

if TYPE_CHECKING:
    from .main import SqlClient

VIEW_ID = "databases"
META_TIMEOUT_S = 30.0
SELECT_LIMIT = 100

FOLDERS = {
    "tables": ("Tables", "table", "table"),
    "views": ("Views", "view", "view"),
    "matviews": ("Materialized Views", "view", "matview"),
    "functions": ("Functions / Procedures", "function", "function"),
    "sequences": ("Sequences", "sequence", "sequence"),
}
"""A schema's folders: (label, the icon of its items, their ``context``)."""

TABLE_FOLDERS = {
    "columns": "Columns",
    "indexes": "Indexes",
    "foreign_keys": "Foreign Keys",
}

NAMED = ("table", "view", "matview", "function", "sequence", "column", "index", "foreign_key")
"""The contexts of items with a name (Copy / Insert Name)."""

DDL_KINDS = {
    "table": "table",
    "view": "view",
    "matview": "matview",
    "function": "function",
    "sequence": "sequence",
    "index": "index",
}

_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def esc(part: str) -> str:
    """One part of an item id: ``/`` and ``%`` escaped (names may hold them)."""
    return part.replace("%", "%25").replace("/", "%2F")


def node_id(*parts: str) -> str:
    """A unique, stable item id: the escaped path of names (``local/public/:tables``)."""
    return "/".join(esc(p) for p in parts)


def quote_name(name: str, dialect: str) -> str:
    """``name`` as it can be written in SQL: quoted when it is not a plain lower case name
    (PostgreSQL) / a plain name (MySQL backticks, SQLite double quotes)."""
    plain = _PLAIN.fullmatch(name) is not None
    if plain and (dialect != "postgresql" or name == name.lower()):
        return name
    if dialect == "mysql":
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def qualified(data: dict[str, Any], dialect: str) -> str:
    """``schema.name`` of a table-like item (SQLite's ``main`` left out)."""
    name = quote_name(str(data["name"]), dialect)
    schema = str(data.get("schema") or "")
    if not schema or (dialect == "sqlite" and schema == "main"):
        return name
    return f"{quote_name(schema, dialect)}.{name}"


def column_note(col: dict[str, Any]) -> str:
    """``integer · PK · NOT NULL · default 0``."""
    parts = [str(col.get("type") or "")]
    if col.get("pk"):
        parts.append("PK")
    if not col.get("nullable", True):
        parts.append("NOT NULL")
    if col.get("default") is not None:
        parts.append(f"default {col['default']}")
    return " · ".join(p for p in parts if p)


def select_sql(data: dict[str, Any], dialect: str, limit: int = SELECT_LIMIT) -> str:
    return f"SELECT * FROM {qualified(data, dialect)} LIMIT {limit};"


class Databases(api.TreeDataProvider):
    """The tree's items; what the backend said is kept per node until a refresh."""

    def __init__(self, tree: SchemaTree) -> None:
        self.tree = tree

    def children(
        self, parent: api.TreeItem | None
    ) -> Sequence[api.TreeItem] | Awaitable[Sequence[api.TreeItem]]:
        t = self.tree
        if parent is None:
            return t.connection_items()
        data = parent.data if isinstance(parent.data, dict) else {}
        node = data.get("node")
        if node == "connection":
            return t.connection_children(parent.id, data)
        if node == "schema":
            return t.schema_children(parent.id, data)
        if node == "folder":
            return t.folder_children(parent.id, data)
        if node in ("table", "view", "matview"):
            return t.table_children(parent.id, data)
        return []

    def on_activate(self, item: api.TreeItem) -> None:
        data = item.data if isinstance(item.data, dict) else {}
        if item.context in ("column",):
            self.tree.insert_name(data)


class SchemaTree:
    """The tree view, its cache of answers and its commands."""

    def __init__(self, client: SqlClient) -> None:
        self.client = client
        self.view: api.TreeView | None = None
        self.answers: dict[str, Any] = {}  # node id → the backend's answer for its children
        self.shown_for: str | None = None  # the project whose connections the tree shows

    def create(self, ctx: api.PluginContext) -> None:
        self.view = ctx.tree_view(VIEW_ID, provider=Databases(self), show_filter=True)

    # == items ===================================================================================
    def connection_items(self) -> list[api.TreeItem]:
        conns = self.client.known_connections()
        self.shown_for = self.client.project_key()
        if self.view is not None:
            loaded = self.client.connections_loaded()
            self.view.set_message(
                None
                if conns or not loaded
                else "No connections — run SQL: Add Connection… (sql.add_connection)"
            )
        return [
            api.TreeItem(
                node_id(c.name),
                c.name,
                description=c.describe() + (" · read-only" if c.read_only else ""),
                icon="server",
                tooltip=f"{c.describe()} ({c.source} settings)",
                collapsible=True,
                context="connection",
                data={"node": "connection", "conn": c.name, "dialect": c.dialect},
            )
            for c in conns
        ]

    async def _ask(self, conn_name: str, method: str, params: dict[str, Any]) -> Any:
        client = self.client
        conn = client.find_connection(conn_name)
        if conn is None:
            raise RuntimeError(f"no connection named {conn_name!r}")
        try:
            return await client.call(
                conn,
                client.shared_backend(),
                method,
                params,
                root=client.project_root(),
                timeout=META_TIMEOUT_S,
            )
        except Exception as e:
            raise RuntimeError(client.describe_error(e)) from None

    def _answer(
        self,
        node: str,
        conn: str,
        method: str,
        params: dict[str, Any],
        build: Callable[[Any], list[api.TreeItem]],
    ) -> Sequence[api.TreeItem] | Awaitable[Sequence[api.TreeItem]]:
        """``build(answer)`` at once when the answer is kept, else a coroutine that asks."""
        if node in self.answers:
            return build(self.answers[node])

        async def ask() -> list[api.TreeItem]:
            answer = await self._ask(conn, method, params)
            self.answers[node] = answer
            return build(answer)

        return ask()

    def connection_children(
        self, nid: str, data: dict[str, Any]
    ) -> Sequence[api.TreeItem] | Awaitable[Sequence[api.TreeItem]]:
        conn, dialect = str(data["conn"]), str(data.get("dialect") or "")
        if dialect == "sqlite":  # one database: its folders right under the connection
            return self.schema_children(nid, {"conn": conn, "schema": "main", "dialect": dialect})

        def build(answer: Any) -> list[api.TreeItem]:
            current = answer.get("current") if isinstance(answer, dict) else None
            schemas = answer.get("schemas", []) if isinstance(answer, dict) else []
            return [
                api.TreeItem(
                    node_id(conn, s),
                    s,
                    description="default" if s == current else None,
                    icon="database" if dialect == "mysql" else "schema",
                    collapsible=True,
                    expanded=s == current,
                    context="schema",
                    data={"node": "schema", "conn": conn, "schema": s, "dialect": dialect},
                )
                for s in schemas
            ]

        return self._answer(nid, conn, "catalog_schemas", {}, build)

    def schema_children(
        self, nid: str, data: dict[str, Any]
    ) -> Sequence[api.TreeItem] | Awaitable[Sequence[api.TreeItem]]:
        conn, schema, dialect = str(data["conn"]), str(data["schema"]), str(data["dialect"])

        def build(answer: Any) -> list[api.TreeItem]:
            objects = answer if isinstance(answer, dict) else {}
            out = []
            for key, (label, _icon, _ctx) in FOLDERS.items():
                items = objects.get(key) or []
                shown = (
                    key in ("tables", "views")
                    or (key == "matviews" and dialect == "postgresql")
                    or (key == "functions" and dialect != "sqlite")
                    or bool(items)
                )
                if not shown:
                    continue
                out.append(
                    api.TreeItem(
                        node_id(conn, schema, f":{key}"),
                        label,
                        description=str(len(items)),
                        icon="folder",
                        collapsible=bool(items),
                        context="folder",
                        data={
                            "node": "folder",
                            "conn": conn,
                            "schema": schema,
                            "dialect": dialect,
                            "folder": key,
                            "of": nid,
                        },
                    )
                )
            return out

        return self._answer(nid, conn, "catalog_objects", {"schema": schema}, build)

    def folder_children(
        self, nid: str, data: dict[str, Any]
    ) -> Sequence[api.TreeItem] | Awaitable[Sequence[api.TreeItem]]:
        if data.get("table"):
            return self.table_folder_children(nid, data)
        conn, schema, dialect = str(data["conn"]), str(data["schema"]), str(data["dialect"])
        key = str(data["folder"])
        _label, icon, context = FOLDERS[key]
        parent = str(data.get("of") or node_id(conn, schema))

        def build(answer: Any) -> list[api.TreeItem]:
            objects = answer if isinstance(answer, dict) else {}
            out = []
            for o in objects.get(key) or []:
                name = str(o.get("name"))
                base = {"conn": conn, "schema": schema, "dialect": dialect, "name": name}
                if key == "functions":
                    args = str(o.get("args") or "")
                    result = str(o.get("result") or "")
                    kind = str(o.get("kind") or "function")
                    out.append(
                        api.TreeItem(
                            node_id(conn, schema, f":{key}", f"{name}({args})"),
                            f"{name}({args})" if args or dialect == "postgresql" else name,
                            description=f"{kind}{' → ' + result if result else ''}",
                            icon="function",
                            context="function",
                            data={**base, "node": "function", "args": args, "kind": kind},
                        )
                    )
                    continue
                note = str(o.get("detail") or "")
                comment = str(o.get("comment") or "")
                out.append(
                    api.TreeItem(
                        node_id(conn, schema, f":{key}", name),
                        name,
                        description=" · ".join(x for x in (note, comment) if x) or None,
                        icon=icon,  # type: ignore[arg-type]
                        tooltip=comment or None,
                        collapsible=key != "sequences",
                        context=context,
                        data={**base, "node": context},
                    )
                )
            return out

        return self._answer(parent, conn, "catalog_objects", {"schema": schema}, build)

    def table_children(
        self, nid: str, data: dict[str, Any]
    ) -> Sequence[api.TreeItem] | Awaitable[Sequence[api.TreeItem]]:
        conn, schema, name = str(data["conn"]), str(data["schema"]), str(data["name"])
        dialect = str(data["dialect"])
        table_view = data.get("node") != "table"

        def build(answer: Any) -> list[api.TreeItem]:
            info = answer if isinstance(answer, dict) else {}
            if table_view:  # a view: its columns
                return self.column_items(nid, data, info.get("columns") or [])
            return [
                api.TreeItem(
                    node_id(conn, schema, ":t", name, f":{key}"),
                    label,
                    description=str(len(info.get(key) or [])),
                    icon="folder",
                    collapsible=bool(info.get(key)),
                    expanded=key == "columns",
                    context="folder",
                    data={
                        "node": "folder",
                        "conn": conn,
                        "schema": schema,
                        "dialect": dialect,
                        "table": name,
                        "folder": key,
                        "of": nid,
                    },
                )
                for key, label in TABLE_FOLDERS.items()
            ]

        params = {"schema": schema, "table": name}
        return self._answer(nid, conn, "catalog_table", params, build)

    def table_folder_children(
        self, nid: str, data: dict[str, Any]
    ) -> Sequence[api.TreeItem] | Awaitable[Sequence[api.TreeItem]]:
        conn, schema, table = str(data["conn"]), str(data["schema"]), str(data["table"])
        dialect = str(data["dialect"])
        key = str(data["folder"])
        parent = str(data["of"])
        base = {"conn": conn, "schema": schema, "dialect": dialect, "table": table}

        def build(answer: Any) -> list[api.TreeItem]:
            info = answer if isinstance(answer, dict) else {}
            if key == "columns":
                return self.column_items(nid, base, info.get("columns") or [])
            if key == "indexes":
                return [
                    api.TreeItem(
                        f"{nid}/{esc(str(ix.get('name')))}",
                        str(ix.get("name")),
                        description=f"({', '.join(ix.get('columns') or [])})"
                        + (" primary" if ix.get("primary") else "")
                        + (" unique" if ix.get("unique") and not ix.get("primary") else ""),
                        icon="index",
                        context="index",
                        data={**base, "node": "index", "name": str(ix.get("name"))},
                    )
                    for ix in info.get("indexes") or []
                ]
            out = []
            for fk in info.get("foreign_keys") or []:
                target = ".".join(x for x in (fk.get("ref_schema"), fk.get("ref_table")) if x)
                cols = ", ".join(fk.get("columns") or [])
                ref = ", ".join(fk.get("ref_columns") or [])
                out.append(
                    api.TreeItem(
                        f"{nid}/{esc(str(fk.get('name')))}",
                        str(fk.get("name")),
                        description=f"({cols}) → {target}({ref})",
                        icon="key",
                        context="foreign_key",
                        data={**base, "node": "foreign_key", "name": str(fk.get("name"))},
                    )
                )
            return out

        params = {"schema": schema, "table": table}
        return self._answer(parent, conn, "catalog_table", params, build)

    def column_items(
        self, parent: str, data: dict[str, Any], columns: Sequence[dict[str, Any]]
    ) -> list[api.TreeItem]:
        table = str(data.get("table") or data.get("name") or "")
        base = {
            "conn": data["conn"],
            "schema": data["schema"],
            "dialect": data["dialect"],
            "table": table,
        }
        return [
            api.TreeItem(
                f"{parent}/{esc(str(c.get('name')))}",
                str(c.get("name")),
                description=column_note(c),
                icon="key" if c.get("pk") else "column",
                context="column",
                data={**base, "node": "column", "name": str(c.get("name"))},
            )
            for c in columns
        ]

    # == refreshing ==============================================================================
    def forget(self, conn: str | None = None) -> None:
        """Drop the kept answers (of one connection)."""
        if conn is None:
            self.answers.clear()
            return
        prefix = node_id(conn)
        for key in [k for k in self.answers if k == prefix or k.startswith(prefix + "/")]:
            del self.answers[key]

    def refresh(self, conn: str | None = None) -> None:
        """Read the connection(s) again: the backend's cache, then the tree's levels."""
        self.forget(conn)
        if self.view is None:
            return
        self.view.refresh(node_id(conn) if conn is not None else None)

    def refresh_from_backend(self, conn: str | None = None) -> None:
        client = self.client
        names = [conn] if conn is not None else [c.name for c in client.known_connections()]
        backend = client.shared_backend()
        root = client.project_root()

        async def drop() -> None:
            for name in names:
                c = client.find_connection(name)
                if c is not None:
                    await backend.request(
                        "catalog_refresh", {"connection": c.to_backend(root)}, timeout=10
                    )

        client.ctx.run_async(
            drop(), on_done=lambda _: self.refresh(conn), on_error=lambda _e: self.refresh(conn)
        )

    # == the commands ============================================================================
    def target(self, item: dict[str, Any] | None) -> tuple[str | None, dict[str, Any]]:
        """The item a command is for: the context menu's, else the tree's selection."""
        if isinstance(item, dict):
            data = item.get("data")
            return item.get("context"), data if isinstance(data, dict) else {}
        selected = self.view.selection if self.view is not None else None
        if selected is None:
            return None, {}
        data = selected.data if isinstance(selected.data, dict) else {}
        return selected.context, data

    def status(self, text: str) -> None:
        window = self.client.ctx.window
        if window is not None:
            window.status_message(f"SQL: {text}")

    def cmd_refresh(self, c: api.CommandContext, item: dict[str, Any] | None = None) -> None:
        """Read the schema of a connection (the tree's item) or of every connection again."""
        _ctx, data = self.target(item) if item is not None else (None, {})
        self.refresh_from_backend(data.get("conn"))
        self.status("reading the schema again…")

    def cmd_select_rows(self, c: api.CommandContext, item: dict[str, Any] | None = None) -> None:
        """Run SELECT * … LIMIT 100 on the table or view in a console of its connection."""
        context, data = self.target(item)
        if context not in ("table", "view", "matview"):
            self.status("select a table or a view in the Databases tree")
            return
        self.client.run_in_console(str(data["conn"]), select_sql(data, str(data["dialect"])))

    def cmd_open_console(self, c: api.CommandContext, item: dict[str, Any] | None = None) -> None:
        """Open a SQL console for the item's connection (and its schema)."""
        _context, data = self.target(item)
        if not data.get("conn"):
            self.status("select a connection in the Databases tree")
            return
        schema = data.get("schema") if data.get("dialect") != "sqlite" else None
        self.client.open_console(str(data["conn"]), schema=str(schema) if schema else None)

    def _name(self, context: str | None, data: dict[str, Any]) -> str | None:
        if context not in NAMED:
            return None
        dialect = str(data.get("dialect") or "")
        if context in ("table", "view", "matview", "sequence", "function"):
            return qualified(data, dialect)
        return quote_name(str(data["name"]), dialect)

    def cmd_copy_name(self, c: api.CommandContext, item: dict[str, Any] | None = None) -> None:
        """Copy the item's name (schema-qualified, quoted where needed) to the clipboard."""
        context, data = self.target(item)
        name = self._name(context, data)
        if name is None:
            self.status("select a table, a column … in the Databases tree")
            return
        client = self.client

        def failed(e: BaseException) -> None:
            window = client.ctx.window
            if window is not None:
                window.show_error(f"SQL: could not copy: {client.describe_error(e)}")

        client.ctx.run_async(
            client.shared_backend().request("clipboard", {"text": name}, timeout=10),
            on_done=lambda _: self.status(f"copied {name}"),
            on_error=failed,
        )

    def cmd_insert_name(self, c: api.CommandContext, item: dict[str, Any] | None = None) -> None:
        """Insert the item's name at the caret of the active tab."""
        context, data = self.target(item)
        if self._name(context, data) is None:
            self.status("select a table, a column … in the Databases tree")
            return
        self.insert_name(data, context)

    def insert_name(self, data: dict[str, Any], context: str | None = None) -> None:
        name = self._name(context or str(data.get("node")), data)
        window = self.client.ctx.window
        view = window.active_view() if window is not None else None
        if name is None or view is None:
            self.status("no tab to insert into")
            return
        sels = sorted(view.selections(), key=lambda r: r.begin)
        with view.edit():
            for sel in reversed(sels):
                view.replace(api.Region(sel.begin, sel.end), name)
        carets, shift = [], 0
        for sel in sels:  # each caret after its name
            shift += len(name) - (sel.end - sel.begin)
            carets.append((sel.end + shift, sel.end + shift))
        view.set_selections(carets)

    def cmd_show_ddl(self, c: api.CommandContext, item: dict[str, Any] | None = None) -> None:
        """Open the item's DDL (CREATE statement) in a new SQL tab."""
        context, data = self.target(item)
        kind = DDL_KINDS.get(str(context))
        if kind is None:
            self.status("select a table, a view, a function … in the Databases tree")
            return
        if (
            kind == "function"
            and data.get("dialect") == "mysql"
            and data.get("kind") == "procedure"
        ):
            kind = "procedure"  # MySQL: SHOW CREATE PROCEDURE
        conn = str(data["conn"])
        params = {
            "schema": data.get("schema"),
            "name": data.get("name"),
            "kind": kind,
            "args": data.get("args"),
        }
        client = self.client

        def done(out: Any) -> None:
            ddl = out.get("ddl") if isinstance(out, dict) else None
            window = client.ctx.window
            if not ddl:
                self.status(f"the database gives no DDL for {data.get('name')}")
                return
            if window is not None:
                window.new_file(
                    str(ddl),
                    title=f"DDL: {data.get('name')}",
                    syntax="sql",
                    state={"connection": conn},
                )

        def failed(e: BaseException) -> None:
            window = client.ctx.window
            if window is not None:
                window.show_error(f"SQL: no DDL: {e}")

        client.ctx.run_async(self._ask(conn, "catalog_ddl", params), on_done=done, on_error=failed)
