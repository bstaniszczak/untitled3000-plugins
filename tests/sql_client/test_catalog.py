"""The schema cache of the backend against real databases (SQLite always, PostgreSQL and
MySQL / MariaDB with ``U3K_TEST_POSTGRES`` / ``U3K_TEST_MYSQL``): schemas, a schema's
objects, a table's columns / indexes / foreign keys, DDL, completion and the hover from the
cache, and the cache dropped after a DDL statement."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from sql_client.backend.catalog import split_name
from sql_client.backend.server import CONNECT_FAILED, Handlers

from .conftest import Db, RpcError


@dataclass
class Shop:
    """A schema of its own with ``customers``, ``orders`` (a foreign key, an index), a
    view ``big_orders`` and — where the database has them — a function and a sequence."""

    db: Db
    schema: str

    def cfg(self) -> dict[str, Any]:
        return {"connection": self.db.connection(), "password": self.db.password}


@pytest.fixture
def shop(db: Db) -> Iterator[Shop]:
    if db.dialect == "sqlite":
        schema = "main"
        q = ""
    else:
        schema = f"u3k_{uuid.uuid4().hex[:8]}"
        q = f"{schema}."
        db.exec(f"create {'schema' if db.dialect == 'postgresql' else 'database'} {schema}")
    pk = "integer primary key" if db.dialect == "sqlite" else "int primary key"
    db.exec(
        f"create table {q}customers (id {pk}, name varchar(80) not null default 'x')",
        f"create table {q}orders (id {pk}, customer_id int, total numeric(10, 2),"
        f" foreign key (customer_id) references {q}customers (id))",
        f"create index ix_orders_customer on {q}orders (customer_id)",
        f"create view {q}big_orders as select id, total from {q}orders where total > 100",
    )
    if db.dialect == "postgresql":
        db.exec(
            f"create sequence {q}ticket_seq",
            f"create materialized view {q}order_totals as select customer_id, sum(total) s"
            f" from {q}orders group by customer_id",
            f"create function {q}double_it(x int) returns int language sql as 'select x * 2'",
        )
    if db.dialect == "mysql":
        db.exec(f"create function {q}double_it(x int) returns int deterministic return x * 2")
    try:
        yield Shop(db, schema)
    finally:
        if db.dialect == "postgresql":
            db.exec(f"drop schema if exists {schema} cascade")
        elif db.dialect == "mysql":
            db.exec(f"drop database if exists {schema}")


def test_schemas(handlers: Handlers, shop: Shop) -> None:
    out = handlers.catalog_schemas(shop.cfg())
    assert shop.schema in out["schemas"]
    expected = {"postgresql": "public", "sqlite": "main", "mysql": shop.db.cfg.get("database")}
    assert out["current"] == expected[shop.db.dialect]
    if shop.db.dialect == "mysql":
        assert "information_schema" not in out["schemas"]
        assert "mysql" not in out["schemas"]


def test_objects(handlers: Handlers, shop: Shop) -> None:
    out = handlers.catalog_objects({**shop.cfg(), "schema": shop.schema})
    assert [t["name"] for t in out["tables"]] == ["customers", "orders"]
    assert [v["name"] for v in out["views"]] == ["big_orders"]
    if shop.db.dialect == "postgresql":
        assert [m["name"] for m in out["matviews"]] == ["order_totals"]
        assert [s["name"] for s in out["sequences"]] == ["ticket_seq"]
        (f,) = out["functions"]
        assert (f["name"], f["args"], f["kind"], f["result"]) == (
            "double_it",
            "x integer",
            "function",
            "integer",
        )
    elif shop.db.dialect == "mysql":
        assert [f["name"] for f in out["functions"]] == ["double_it"]
    else:
        assert out["functions"] == [] and out["sequences"] == []


def test_table(handlers: Handlers, shop: Shop) -> None:
    out = handlers.catalog_table({**shop.cfg(), "schema": shop.schema, "table": "orders"})
    assert out is not None
    cols = {c["name"]: c for c in out["columns"]}
    assert list(cols) == ["id", "customer_id", "total"]
    assert cols["id"]["pk"] and not cols["id"]["nullable"]
    assert cols["customer_id"]["nullable"] and not cols["customer_id"]["pk"]
    assert "numeric" in cols["total"]["type"].lower() or "decimal" in cols["total"]["type"]
    names = {i["name"]: i for i in out["indexes"]}
    assert names["ix_orders_customer"]["columns"] == ["customer_id"]
    assert not names["ix_orders_customer"]["unique"]
    assert any(i["primary"] for i in out["indexes"]) == (shop.db.dialect != "sqlite")
    (fk,) = out["foreign_keys"]
    assert (fk["columns"], fk["ref_table"], fk["ref_columns"]) == (
        ["customer_id"],
        "customers",
        ["id"],
    )
    customers = handlers.catalog_table({**shop.cfg(), "schema": shop.schema, "table": "customers"})
    assert customers is not None
    name = customers["columns"][1]
    assert not name["nullable"] and "x" in str(name["default"])
    assert handlers.catalog_table({**shop.cfg(), "schema": shop.schema, "table": "nope"}) is None


def test_ddl(handlers: Handlers, shop: Shop) -> None:
    def ddl(name: str, kind: str, args: str | None = None) -> str:
        out = handlers.catalog_ddl(
            {**shop.cfg(), "schema": shop.schema, "name": name, "kind": kind, "args": args}
        )
        return str(out["ddl"])

    table = ddl("orders", "table")
    assert "CREATE TABLE" in table.upper() and "customer_id" in table
    assert "references" in table.lower()
    assert "select" in ddl("big_orders", "view").lower()
    if shop.db.dialect == "postgresql":
        assert "ix_orders_customer" in table  # the index after the table
        assert ddl("ticket_seq", "sequence").startswith("CREATE SEQUENCE")
        assert "MATERIALIZED VIEW" in ddl("order_totals", "matview")
        assert "x * 2" in ddl("double_it", "function", "x integer")
        assert "ix_orders_customer" in ddl("ix_orders_customer", "index")
    if shop.db.dialect == "mysql":
        assert "x * 2" in ddl("double_it", "function")


def test_completion_from_the_cache(handlers: Handlers, shop: Shop) -> None:
    db = shop.db
    if db.dialect != "sqlite":  # completion connects only once a tab is connected
        handlers.schemas({"session": "tab", **shop.cfg()})

    def labels(text: str, caret: int | None = None) -> list[str]:
        out = handlers.complete(
            {
                "connection": db.connection(),
                "text": text,
                "caret": len(text) if caret is None else caret,
                "schema": shop.schema,
            }
        )
        return [i["label"] for i in out["items"]]

    assert {"customers", "orders", "big_orders"} <= set(labels("select * from "))
    assert labels(f"select * from {shop.schema}.")[:3] == ["customers", "orders", "big_orders"]
    text = "select o. from orders o join customers c on c.id = o.customer_id"
    assert labels(text, text.index(". ") + 1) == ["id", "customer_id", "total"]
    assert labels("select * from customers c where c.") == ["id", "name"]
    assert labels("insert into orders (") == ["id", "customer_id", "total"]
    assert "SELECT" in labels("sel")
    assert labels("select 'o.") == []


def test_completion_waits_for_a_connected_tab(handlers: Handlers, shop: Shop) -> None:
    if shop.db.dialect == "sqlite":
        pytest.skip("SQLite needs no password")
    out = handlers.complete(
        {"connection": shop.db.connection(), "text": "select * from ", "caret": 14}
    )
    assert out["items"] == []  # no tab connected: no catalog (and no password prompt)


def test_hover_columns(handlers: Handlers, shop: Shop) -> None:
    db = shop.db
    if db.dialect != "sqlite":
        handlers.schemas({"session": "tab", **shop.cfg()})
    params = {"connection": db.connection(), "schema": shop.schema}
    cols = handlers.columns({**params, "table": "customers"})
    assert cols is not None and [c["name"] for c in cols] == ["id", "name"]
    cols = handlers.columns({**params, "table": f"{shop.schema}.orders"})
    assert cols is not None and len(cols) == 3
    assert handlers.columns({**params, "table": "no_such_table"}) is None


def test_a_ddl_statement_drops_the_cache(handlers: Handlers, shop: Shop) -> None:
    db = shop.db
    q = "" if db.dialect == "sqlite" else f"{shop.schema}."
    before = handlers.catalog_objects({**shop.cfg(), "schema": shop.schema})
    assert "extra" not in [t["name"] for t in before["tables"]]
    out = handlers.execute(
        {
            "session": "tab",
            **shop.cfg(),
            "statements": [
                {"sql": "select 1", "start": 0, "end": 8},
                {"sql": f"create table {q}extra (id int)", "start": 9, "end": 30},
            ],
        }
    )
    assert out["schema_changed"] is True and out["executed"] == 2
    after = handlers.catalog_objects({**shop.cfg(), "schema": shop.schema})
    assert "extra" in [t["name"] for t in after["tables"]]
    out = handlers.execute(
        {"session": "tab", **shop.cfg(), "statements": [{"sql": "select 2", "start": 0, "end": 8}]}
    )
    assert out["schema_changed"] is False


def test_refresh_forgets_what_was_read(handlers: Handlers, shop: Shop) -> None:
    db = shop.db
    q = "" if db.dialect == "sqlite" else f"{shop.schema}."
    handlers.catalog_objects({**shop.cfg(), "schema": shop.schema})
    db.exec(f"create table {q}later (id int)")  # outside the plugin
    cached = handlers.catalog_objects({**shop.cfg(), "schema": shop.schema})
    assert "later" not in [t["name"] for t in cached["tables"]]
    assert handlers.catalog_refresh({"connection": db.connection()}) == {"refreshed": True}
    fresh = handlers.catalog_objects({**shop.cfg(), "schema": shop.schema})
    assert "later" in [t["name"] for t in fresh["tables"]]
    assert handlers.catalog_refresh({"connection": {**db.connection(), "path": "x"}}) == {
        "refreshed": False
    }


def test_the_catalog_connection_is_read_only(handlers: Handlers, shop: Shop) -> None:
    handlers.catalog_schemas(shop.cfg())
    catalog = handlers.catalogs.find(shop.db.connection())
    assert catalog is not None and catalog.conn is not None
    q = "" if shop.db.dialect == "sqlite" else f"{shop.schema}."
    cur = catalog.conn.cursor()
    with pytest.raises(Exception):  # noqa: B017 - each driver has its own error class
        cur.execute(f"insert into {q}customers (id, name) values (99, 'z')")


def test_a_missing_sqlite_file_is_not_created(handlers: Handlers, tmp_path: Any) -> None:
    cfg = {"name": "x", "dialect": "sqlite", "path": str(tmp_path / "missing.db")}
    with pytest.raises(RpcError) as e:
        handlers.catalog_schemas({"connection": {**cfg, "options": {"create": True}}})
    assert e.value.code == CONNECT_FAILED
    assert not (tmp_path / "missing.db").exists()


def test_split_name() -> None:
    assert split_name('public."My ""x"" Table"') == ["public", 'My "x" Table']
    assert split_name("`db`.`t`") == ["db", "t"]
    assert split_name("items") == ["items"]
