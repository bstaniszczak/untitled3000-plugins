"""Completion: what the caret is in (keyword → candidates, aliases, ``schema.``) and what is
offered there, against a schema cache stand-in."""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from sql_client.backend import complete as cp
from sql_client.backend import statements as st


class Look:
    """Two schemas: ``public`` (``items``, ``orders``, a view, a function) and ``sales``."""

    tables: ClassVar[dict[str, dict[str, list[dict[str, Any]]]]] = {
        "public": {
            "tables": [{"name": "items", "comment": "what we sell"}, {"name": "orders"}],
            "views": [{"name": "big_orders"}],
            "matviews": [],
            "functions": [{"name": "double_it", "args": "x integer", "kind": "function"}],
            "sequences": [],
        },
        "sales": {
            "tables": [{"name": "Invoices"}],
            "views": [],
            "matviews": [],
            "functions": [],
            "sequences": [],
        },
    }
    columns_of: ClassVar[dict[tuple[str, str], list[dict[str, Any]]]] = {
        ("public", "items"): [
            {"name": "id", "type": "integer", "pk": True, "nullable": False},
            {"name": "name", "type": "text"},
        ],
        ("public", "orders"): [
            {"name": "id", "type": "integer"},
            {"name": "item_id", "type": "integer"},
        ],
        ("sales", "Invoices"): [{"name": "Total", "type": "numeric"}],
    }

    def schemas(self) -> list[str]:
        return ["public", "sales"]

    def search(self) -> list[str]:
        return ["public"]

    def objects(self, schema: str) -> dict[str, list[dict[str, Any]]]:
        return self.tables.get(schema, {})

    def find_table(self, name: str, schema: str | None) -> tuple[str, str] | None:
        for s in [schema] if schema else self.search():
            for o in self.tables.get(s, {}).get("tables", []):
                if o["name"].lower() == name.lower():
                    return s, o["name"]
        return None

    def columns(self, schema: str, table: str) -> list[dict[str, Any]]:
        return self.columns_of.get((schema, table), [])


def at(text: str) -> tuple[str, int]:
    """``text`` with ``|`` marking the caret."""
    i = text.index("|")
    return text[:i] + text[i + 1 :], i


def kind(text: str) -> str:
    return cp.context(*at(text)).kind


def labels(text: str, dialect: str = "postgresql") -> list[str]:
    return [i["label"] for i in cp.candidates(cp.context(*at(text)), Look(), dialect)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("|", "keyword"),
        ("sel|", "keyword"),
        ("select * from |", "table"),
        ("select * from it|", "table"),
        ("select * from items i join |", "table"),
        ("select * from items i left outer join |", "table"),
        ("insert into |", "table"),
        ("update |", "table"),
        ("drop table |", "table"),
        ("select * from items, |", "table"),
        ("select a, |", "column"),
        ("select |", "column"),
        ("select * from items where |", "column"),
        ("select * from items where id = |", "column"),
        ("select * from items i join orders o on |", "column"),
        ("select * from items order by |", "column"),
        ("update items set |", "column"),
        ("select count(|", "column"),
        ("select * from items |", "after"),
        ("select * from items i where i.|", "qualified"),
        ("insert into items (|", "insert_columns"),
        ("insert into public.items (|", "insert_columns"),
        ("select 'abc|", "none"),
        ("select x -- note |", "none"),
        ("select * from items i join orders o on o.item_id = i.id, |", "table"),
        ('select "Ta|', "none"),
        ("create |", "keyword"),
    ],
)
def test_context_kind(text: str, expected: str) -> None:
    assert kind(text) == expected


def test_statement_tables_with_aliases() -> None:
    sql = (
        "select * from public.items i join orders as o on o.item_id = i.id,"
        ' sales."Invoices" inv where exists (select 1 from items)'
    )
    tables = cp.statement_tables(cp._tokens(sql))
    assert tables == [
        cp.TableRef("items", "public", "i"),
        cp.TableRef("orders", None, "o"),
        cp.TableRef("Invoices", "sales", "inv"),
        cp.TableRef("items", None, None),
    ]
    assert cp.statement_tables(cp._tokens("update items set a = 1 where b = 2")) == [
        cp.TableRef("items")
    ]


def test_alias_resolves_to_its_table() -> None:
    assert labels("select i.| from items i") == ["id", "name"]
    assert labels("select * from items i join orders o on o.|") == ["id", "item_id"]
    assert labels("select x.| from items as x") == ["id", "name"]
    # a table without an alias, by its name
    assert labels("select items.| from items") == ["id", "name"]
    assert labels("select orders.| from items") == ["id", "item_id"]  # in the search path


def test_schema_dot_offers_its_objects() -> None:
    assert labels("select * from public.|") == ["items", "orders", "big_orders"]
    assert labels("select public.|") == ["items", "orders", "big_orders", "double_it"]
    assert labels("select * from sales.Invoices s where s.|") == ["Total"]
    assert labels("select sales.Invoices.|") == ["Total"]


def test_tables_after_from() -> None:
    out = labels("select * from |")
    assert out == ["items", "orders", "big_orders", "public", "sales"]
    assert labels("insert into |")[:2] == ["items", "orders"]
    assert "big_orders" not in labels("insert into |")  # a view is no INSERT target


def test_columns_where_an_expression_goes() -> None:
    out = cp.candidates(cp.context(*at("select | from items i")), Look(), "postgresql")
    by_label = {i["label"]: i for i in out}
    assert by_label["id"]["kind"] == "field" and "items" not in by_label["id"]["detail"]
    assert by_label["id"]["detail"] == "integer · i"
    assert "primary key" in by_label["id"]["documentation"]
    assert by_label["i"]["kind"] == "variable"
    assert by_label["double_it"]["kind"] == "function"
    assert by_label["count"]["kind"] == "function"
    assert by_label["SELECT"]["kind"] == "keyword"
    assert [i["label"] for i in out][:2] == ["id", "name"]


def test_insert_columns() -> None:
    assert labels("insert into items (|") == ["id", "name"]
    assert labels("insert into sales.Invoices (|") == ["Total"]


def test_keywords_follow_the_typed_case() -> None:
    lower = cp.candidates(cp.context(*at("sel|")), Look(), "postgresql")
    assert next(i for i in lower if i["label"] == "SELECT")["insert"] == "select"
    upper = cp.candidates(cp.context(*at("SEL|")), Look(), "postgresql")
    assert "insert" not in next(i for i in upper if i["label"] == "SELECT")
    assert "PRAGMA" in labels("|", "sqlite") and "PRAGMA" not in labels("|", "postgresql")
    assert "ILIKE" in labels("|", "postgresql") and "SHOW" in labels("|", "mysql")


def test_names_that_need_quotes() -> None:
    out = cp.candidates(cp.context(*at("select * from sales.|")), Look(), "postgresql")
    assert out[0]["label"] == "Invoices" and out[0]["insert"] == '"Invoices"'
    out = cp.candidates(cp.context(*at("select * from sales.|")), Look(), "mysql")
    assert "insert" not in out[0]
    assert cp.quoted("my table", "mysql") == "`my table`"
    assert cp.quoted("my table", "sqlite") == '"my table"'


def test_nothing_in_strings_and_comments() -> None:
    assert labels("select 'i.|' from items i") == []
    assert labels("select * from items -- i.|") == []
    assert labels("select * from items /* from | */") == []


def test_statement_around_the_caret() -> None:
    text = "select 1;\nselect i. from items i;\nselect 3"
    caret = text.index("i. ") + 2
    sql, offset = cp.statement_around(text, caret, st.split)
    assert sql.strip().startswith("select i. from items i")
    assert sql[offset - 2 : offset] == "i."
    # after the last statement's ";": an empty new statement
    sql, offset = cp.statement_around("select 1;\n", 10, st.split)
    assert sql == "\n" and offset == 1
    assert cp.context(sql, offset).kind == "keyword"
