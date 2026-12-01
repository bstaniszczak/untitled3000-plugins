"""The Databases tree in a fake editor with the real backend handlers on SQLite: the levels,
loaded lazily from the schema cache, and the commands of its context menu."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from sql_client import main as plugin
from sql_client import schema_tree as st

from .fakes_sql import FakeTreeView, SqlContext, SqlView, SqlWindow
from .test_plugin import LOCAL, client, write_user


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    import sqlite3

    path = tmp_path / "proj" / "data" / "app.db"
    path.parent.mkdir(parents=True)
    c = sqlite3.connect(path)
    c.executescript(
        """
        create table customers (id integer primary key, "Full Name" text not null default 'x');
        create table orders (id integer primary key, customer_id int, total real,
            foreign key (customer_id) references customers (id));
        create index ix_orders_customer on orders (customer_id);
        create view big_orders as select id, total from orders where total > 100;
        insert into customers (id) values (1), (2), (3);
        """
    )
    c.close()
    return path


@pytest.fixture
def ctx(tmp_path: Path, shop: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SqlContext]:
    home = tmp_path / "home"
    monkeypatch.setenv("U3K_HOME", str(home))
    write_user(home, [LOCAL])
    c = SqlContext(SqlWindow(shop.parent.parent), {"page_size": 100})
    plugin.activate(c)
    c.run_all()
    yield c
    c.discard()


def tree(ctx: SqlContext) -> FakeTreeView:
    return ctx.trees[st.VIEW_ID]


def menu_item(item: api.TreeItem) -> dict[str, Any]:
    """What a context menu command gets as ``item``."""
    return {
        "id": item.id,
        "label": item.label,
        "context": item.context,
        "data": item.data,
        "view": "sql_client.databases",
    }


def test_the_tree_is_declared_and_made(ctx: SqlContext) -> None:
    t = tree(ctx)
    assert t.kwargs["show_filter"] is True and "title" not in t.kwargs  # from the manifest
    (conn,) = t.children()
    assert (conn.label, conn.icon, conn.context, conn.collapsible) == (
        "local",
        "server",
        "connection",
        True,
    )
    assert conn.description == "sqlite:data/app.db"
    assert t.message is None
    assert t.refreshed[-1] is None  # the connections were read: the tree asked again


def test_levels_are_loaded_lazily(ctx: SqlContext) -> None:
    t = tree(ctx)
    requests = ctx.fake_backend.requests
    before = len(requests)
    folders = t.children(t.find("local"))  # SQLite: no schema level
    assert [(f.label, f.description) for f in folders] == [("Tables", "2"), ("Views", "1")]
    assert [m for m, _ in requests[before:]] == ["catalog_objects"]
    tables = t.children(folders[0])
    assert [(i.label, i.icon, i.context) for i in tables] == [
        ("customers", "table", "table"),
        ("orders", "table", "table"),
    ]
    assert [m for m, _ in requests[before:]] == ["catalog_objects"]  # kept: not asked again
    sub = t.children(tables[1])
    assert [(s.label, s.description, s.expanded) for s in sub] == [
        ("Columns", "3", True),
        ("Indexes", "1", False),
        ("Foreign Keys", "1", False),
    ]
    cols = t.children(sub[0])
    assert [(c.label, c.icon, c.description) for c in cols] == [
        ("id", "key", "INTEGER · PK · NOT NULL"),
        ("customer_id", "column", "INT"),
        ("total", "column", "REAL"),
    ]
    (ix,) = t.children(sub[1])
    assert (ix.label, ix.icon, ix.description) == ("ix_orders_customer", "index", "(customer_id)")
    (fk,) = t.children(sub[2])
    assert fk.icon == "key" and fk.description == "(customer_id) → main.customers(id)"
    view = t.find("local", "Views", "big_orders")
    assert [c.label for c in t.children(view)] == ["id", "total"]  # a view: its columns
    ids = [i.id for i in [*folders, *tables, *sub, *cols, ix, fk]]
    assert len(ids) == len(set(ids))


def test_names_are_escaped_in_ids() -> None:
    assert st.node_id("a/b", "c%d") == "a%2Fb/c%25d"
    assert st.quote_name("Full Name", "postgresql") == '"Full Name"'
    assert st.quote_name("Users", "postgresql") == '"Users"'
    assert st.quote_name("Users", "mysql") == "Users"
    assert st.quote_name("a b", "mysql") == "`a b`"
    data = {"name": "items", "schema": "sales"}
    assert st.select_sql(data, "postgresql") == "SELECT * FROM sales.items LIMIT 100;"
    assert st.select_sql({**data, "schema": "main"}, "sqlite") == "SELECT * FROM items LIMIT 100;"


def test_an_error_shows_under_the_node(ctx: SqlContext, shop: Path) -> None:
    t = tree(ctx)
    conn = t.find("local")
    shop.unlink()
    with pytest.raises(RuntimeError, match="unable to open"):
        t.children(conn)


def test_select_first_rows_runs_in_a_console(ctx: SqlContext) -> None:
    t = tree(ctx)
    item = t.find("local", "Tables", "customers")
    ctx.run_cmd("sql.select_rows", None, item=menu_item(item))
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = window.views()[-1]
    assert view.path is None and view.syntax == "sql"
    assert view.text() == "SELECT * FROM customers LIMIT 100;"
    ctx.run_all()
    tab = client(ctx).tab(view)
    assert tab.model.results[0]["rows"] == [["1", "x"], ["2", "x"], ["3", "x"]]
    # again: the active console is reused, the statement appended and run
    ctx.run_cmd("sql.select_rows", None, item=menu_item(t.find("local", "Views", "big_orders")))
    assert len(window.views()) == 1
    assert view.text().endswith(";\n\nSELECT * FROM big_orders LIMIT 100;")
    ctx.run_all()
    assert tab.model.results[0]["columns"][0]["name"] == "id"
    # a folder is no table
    ctx.run_cmd("sql.select_rows", None, item=menu_item(t.find("local", "Tables")))
    assert "select a table" in window.statuses[-1]


def test_select_first_rows_brings_a_console_of_its_connection_forward(
    ctx: SqlContext,
) -> None:
    t = tree(ctx)
    customers = menu_item(t.find("local", "Tables", "customers"))
    ctx.run_cmd("sql.select_rows", None, item=customers)
    ctx.run_all()
    window = ctx.window
    assert isinstance(window, SqlWindow)
    console = window.views()[-1]
    assert isinstance(console, SqlView)
    other = window.add(SqlView("select 1", syntax="sql", path=Path("q.sql")))  # a file tab
    client(ctx).tab(other)
    ctx.run_cmd("sql.select_rows", None, item=customers)
    assert console.activated == [True]  # View.activate: shown and focused
    assert window.active_view() is console and len(window.views()) == 2
    assert console.text().count("SELECT * FROM customers") == 2
    ctx.run_all()
    # a console closed meanwhile: a new one
    console.close()
    ctx.run_cmd("sql.select_rows", None, item=customers)
    assert window.views()[-1] is not console and len(window.views()) == 3
    ctx.run_all()


def test_select_first_rows_from_the_selection(ctx: SqlContext) -> None:
    t = tree(ctx)
    t.selected = t.find("local", "Tables", "orders")
    ctx.run_cmd("sql.select_rows", None)
    window = ctx.window
    assert isinstance(window, SqlWindow)
    assert window.views()[-1].text() == "SELECT * FROM orders LIMIT 100;"


def test_open_console_here(ctx: SqlContext) -> None:
    t = tree(ctx)
    ctx.run_cmd("sql.open_console", None, item=menu_item(t.find("local")))
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = window.views()[-1]
    assert view.get_state() == {"connection": "local"}
    assert window.titles[-1] == "SQL: local"


def test_copy_and_insert_names(ctx: SqlContext) -> None:
    t = tree(ctx)
    col = t.find("local", "Tables", "customers", "Columns", "Full Name")
    ctx.run_cmd("sql.copy_name", None, item=menu_item(col))
    assert ctx.clipboard.text == '"Full Name"'  # the editor's clipboard
    window = ctx.window
    assert isinstance(window, SqlWindow)
    assert window.statuses[-1] == 'SQL: copied "Full Name"'
    ctx.run_cmd("sql.copy_name", None, item=menu_item(t.find("local", "Tables", "orders")))
    assert ctx.clipboard.text == "orders"
    ctx.clipboard.fail_with = OSError("the clipboard is in use")
    ctx.run_cmd("sql.copy_name", None, item=menu_item(col))
    assert window.errors[-1] == "SQL: could not copy: the clipboard is in use"
    view = window.add(SqlView("select  from x", syntax="sql"))
    view.set_selections([(7, 7)])
    ctx.run_cmd("sql.insert_name", None, item=menu_item(col))
    assert view.text() == 'select "Full Name" from x'
    # double-click on a column inserts it too
    t.provider.on_activate(t.find("local", "Tables", "customers", "Columns", "id"))
    assert view.text().startswith('select "Full Name"id')


def test_show_ddl(ctx: SqlContext) -> None:
    t = tree(ctx)
    ctx.run_cmd("sql.show_ddl", None, item=menu_item(t.find("local", "Tables", "orders")))
    ctx.run_all()
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = window.views()[-1]
    assert view.text().startswith("CREATE TABLE orders")
    assert "CREATE INDEX ix_orders_customer" in view.text()
    assert window.titles[-1] == "DDL: orders" and view.get_state() == {"connection": "local"}


def test_refresh_reads_the_schema_again(ctx: SqlContext, shop: Path) -> None:
    import sqlite3

    t = tree(ctx)
    assert [i.label for i in t.children(t.find("local", "Tables"))] == ["customers", "orders"]
    c = sqlite3.connect(shop)
    c.execute("create table later (id int)")
    c.close()
    assert [i.label for i in t.children(t.find("local", "Tables"))] == ["customers", "orders"]
    ctx.run_cmd("sql.refresh_databases", None, item=menu_item(t.find("local")))
    ctx.run_all()
    assert ("catalog_refresh", {"connection": ctx.fake_backend.requests[-1][1]["connection"]}) in [
        (m, p) for m, p in ctx.fake_backend.requests if m == "catalog_refresh"
    ]
    assert t.refreshed[-1] == "local"
    assert "later" in [i.label for i in t.children(t.find("local", "Tables"))]


def test_a_ddl_statement_refreshes_the_tree(ctx: SqlContext) -> None:
    t = tree(ctx)
    assert "extra" not in [i.label for i in t.children(t.find("local", "Tables"))]
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = window.add(SqlView("create table extra (id int)", syntax="sql"))
    client(ctx).tab(view)
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    assert t.refreshed[-1] == "local"
    assert "extra" in [i.label for i in t.children(t.find("local", "Tables"))]


def test_no_connections_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "home"))
    c = SqlContext(SqlWindow(tmp_path))
    plugin.activate(c)
    c.run_all()
    t = c.trees[st.VIEW_ID]
    assert t.children() == []
    assert t.message is not None and "SQL: Add Connection" in t.message
    c.discard()


def test_edit_connection_from_the_tree(ctx: SqlContext) -> None:
    t = tree(ctx)
    ctx.run_cmd("sql.edit_connection", None, item=menu_item(t.find("local")))
    window = ctx.window
    assert isinstance(window, SqlWindow)
    assert window.dialogs[-1].data["connection"]["name"] == "local"


def test_another_project_shows_its_connections(ctx: SqlContext, tmp_path: Path) -> None:
    t = tree(ctx)
    assert [i.label for i in t.children()] == ["local"]
    window = ctx.window
    assert isinstance(window, SqlWindow)
    other = tmp_path / "other"
    other.mkdir()
    (other / ".untitled").mkdir()
    (other / ".untitled" / "project.json").write_text(
        '{"settings": {"sql_client": {"connections": [{"name": "o", "dialect": "sqlite",'
        ' "path": "o.db"}]}}}',
        encoding="utf-8",
    )
    window._root = other
    client(ctx).on_view_activated(api.Event("view_activated"))
    ctx.run_all()
    assert [i.label for i in t.children()] == ["local", "o"]
    window._root = tmp_path / "proj"
    refreshed = len(t.refreshed)
    client(ctx).on_view_activated(api.Event("view_activated"))  # known: no reading
    assert len(t.refreshed) == refreshed + 1
    assert [i.label for i in t.children()] == ["local"]
