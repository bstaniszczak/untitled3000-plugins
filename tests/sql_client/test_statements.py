"""Statements: splitting with offsets, the statement at the caret, the risk analysis (a table
per dialect) and which statements are plain queries."""

from __future__ import annotations

import itertools

import pytest

from sql_client.backend import statements as st


def sqls(text: str) -> list[str]:
    return [s.sql for s in st.split(text)]


def test_split_keeps_offsets_into_the_text() -> None:
    text = "select 1;\n-- next\nselect 2 ;\n\n  update t set a = 1"
    stmts = st.split(text)
    assert [s.sql for s in stmts] == ["select 1", "select 2", "update t set a = 1"]
    for s in stmts:
        assert text[s.start : s.end] == s.sql
    # the zones cover the whole text
    assert stmts[0].zone_start == 0
    assert stmts[-1].zone_end == len(text)
    assert all(a.zone_end == b.zone_start for a, b in itertools.pairwise(stmts))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SELECT 'a;b'; select 2", ["SELECT 'a;b'", "select 2"]),
        ('select "x;y" from t; select 2', ['select "x;y" from t', "select 2"]),
        ("select `a;` from t; select 2", ["select `a;` from t", "select 2"]),
        ("select $$x;y$$; select 2", ["select $$x;y$$", "select 2"]),
        ("select 1 /* ; */ + 1; select 2", ["select 1 /* ; */ + 1", "select 2"]),
        ("select 1 -- ; \n; select 2", ["select 1", "select 2"]),
        (
            "CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END $$ LANGUAGE plpgsql;"
            " select 1;",
            [
                "CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END $$ LANGUAGE plpgsql",
                "select 1",
            ],
        ),
        ("-- only a comment\n/* and another */", []),
        ("", []),
        (";;", []),
    ],
)
def test_split_respects_strings_comments_and_bodies(text: str, expected: list[str]) -> None:
    assert sqls(text) == expected


TEXT = "select 1; -- one\n\nselect 2;\n\n-- three\nselect 3"


@pytest.mark.parametrize(
    ("caret", "index"),
    [
        (0, 0),
        (5, 0),
        (9, 0),  # right after the ;
        (16, 0),  # at the end of the trailing comment on the same line
        (17, 1),  # the blank line belongs to the next statement
        (20, 1),
        (27, 1),  # right after the second ;
        (28, 2),
        (30, 2),  # on the comment line before select 3
        (len(TEXT), 2),
    ],
)
def test_statement_at_caret(caret: int, index: int) -> None:
    assert st.statement_at(TEXT, caret) == index


def test_statement_at_without_statements() -> None:
    assert st.statement_at("-- nothing", 3) == -1
    assert st.select("-- nothing", "caret", caret=3) == []


def test_select_modes() -> None:
    text = "select 1;\nselect 2;\nselect 3;"
    assert [s.sql for s in st.select(text, "file")] == ["select 1", "select 2", "select 3"]
    assert [s.sql for s in st.select(text, "caret", caret=12)] == ["select 2"]
    sel = st.select(text, "selection", sel_start=10, sel_end=len(text))
    assert [s.sql for s in sel] == ["select 2", "select 3"]
    assert [text[s.start : s.end] for s in sel] == ["select 2", "select 3"]
    # a selection inside a statement runs just that part
    part = st.select(text, "selection", sel_start=0, sel_end=6)
    assert [s.sql for s in part] == ["select"]


def kinds(sql: str) -> list[str]:
    return [r.kind for r in st.analyze(sql)]


SAFE = [
    "SELECT * FROM t",
    "select 'DELETE FROM t'",
    "/* delete from t */ select 1",
    "-- drop table t\nselect 1",
    "INSERT INTO t VALUES (1)",
    "DELETE FROM t WHERE id = 1",
    "UPDATE t SET a = 1 WHERE id = 2",
    "update t set note = 'no where here' where id = 1",
    "CREATE TABLE t (id int)",
    "ALTER TABLE t ADD COLUMN c int",
    "ALTER TABLE t ALTER COLUMN c DROP DEFAULT",
    "ALTER TABLE t ALTER COLUMN c DROP NOT NULL",
    "ALTER TABLE t RENAME TO u",
    "EXPLAIN DELETE FROM t",
    "BEGIN",
    "COMMIT",
    "SET search_path TO app",
    "SHOW TABLES",
    "WITH x AS (SELECT 1) SELECT * FROM x",
    "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET a = s.a",
]


@pytest.mark.parametrize("sql", SAFE)
def test_safe_statements_never_ask(sql: str) -> None:
    assert st.analyze(sql) == []


RISKY_COMMON = [
    ("DELETE FROM t", ["delete_all"]),
    ("delete from t -- where id = 1", ["delete_all"]),
    ("UPDATE t SET a = 1", ["update_all"]),
    ("UPDATE t SET a = (SELECT b FROM u WHERE u.id = 1)", ["update_all"]),
    ("update t set a = 'where'", ["update_all"]),
    ("DROP TABLE t", ["drop"]),
    ("drop database shop", ["drop"]),
    ("TRUNCATE t", ["truncate"]),
    ("TRUNCATE TABLE a, b", ["truncate"]),
    ("ALTER TABLE t DROP COLUMN c", ["alter"]),
    ("ALTER TABLE t DROP c", ["alter"]),
    ("MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE", ["delete_all"]),
    ("CALL cleanup()", ["unchecked"]),
    ("frobnicate the database", ["unchecked"]),
]

RISKY_MYSQL = [
    ("DELETE FROM t LIMIT 10", ["delete_all"]),
    ("DELETE FROM t ORDER BY id LIMIT 10", ["delete_all"]),
    ("UPDATE a JOIN b ON a.id = b.id SET a.x = 1", ["update_all"]),
    ("DELETE a FROM a JOIN b ON a.id = b.id", ["delete_all"]),
    ("ALTER TABLE t MODIFY c bigint", ["alter"]),
    ("ALTER TABLE t CHANGE c d bigint", ["alter"]),
]

SAFE_MYSQL = [
    "DELETE FROM t WHERE id = 1 LIMIT 10",
    "UPDATE a JOIN b ON a.id = b.id SET a.x = 1 WHERE b.y = 2",
    "DELETE a FROM a JOIN b ON a.id = b.id WHERE b.gone",
    "INSERT INTO t (a) VALUES (1) ON DUPLICATE KEY UPDATE a = 2",
    "REPLACE INTO t (a) VALUES (1)",
    "USE shop",
]

RISKY_PG = [
    ("DELETE FROM a USING b", ["delete_all"]),
    ("WITH x AS (SELECT 1) DELETE FROM t", ["delete_all"]),
    ("WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d", ["delete_all"]),
    ("WITH u AS (UPDATE t SET a = 1 RETURNING *) SELECT count(*) FROM u", ["update_all"]),
    ("EXPLAIN ANALYZE DELETE FROM t", ["delete_all"]),
    ("EXPLAIN (ANALYZE, BUFFERS) UPDATE t SET a = 1", ["update_all"]),
    ("ALTER TABLE t ALTER COLUMN c TYPE bigint", ["alter"]),
    ("ALTER TABLE t ALTER COLUMN c SET DATA TYPE text", ["alter"]),
    ("DO $$ BEGIN DELETE FROM t; END $$", ["unchecked"]),
    ("DROP SCHEMA app CASCADE", ["drop"]),
]

SAFE_PG = [
    "DELETE FROM a USING b WHERE a.id = b.id",
    "WITH x AS (SELECT 1) DELETE FROM t WHERE id IN (SELECT * FROM x)",
    "WITH d AS (DELETE FROM t WHERE old RETURNING *) SELECT * FROM d",
    "UPDATE t SET a = u.a FROM u WHERE t.id = u.id",
    "INSERT INTO t VALUES (1) ON CONFLICT (id) DO UPDATE SET a = 2",
    "COPY t TO STDOUT",
]

SAFE_SQLITE = ["PRAGMA table_info(t)", "VACUUM", "ATTACH 'x.db' AS x", "ANALYZE"]


@pytest.mark.parametrize(("sql", "expected"), RISKY_COMMON + RISKY_MYSQL + RISKY_PG)
def test_risky_statements(sql: str, expected: list[str]) -> None:
    assert kinds(sql) == expected


@pytest.mark.parametrize("sql", SAFE_MYSQL + SAFE_PG + SAFE_SQLITE)
def test_safe_dialect_statements(sql: str) -> None:
    assert st.analyze(sql) == []


@pytest.mark.parametrize(
    ("sql", "count_sql", "limit"),
    [
        ("DELETE FROM t", "SELECT COUNT(*) FROM t", None),
        ("delete from app.orders", "SELECT COUNT(*) FROM app.orders", None),
        ('UPDATE "My Table" SET a = 1', 'SELECT COUNT(*) FROM "My Table"', None),
        ("update public.users u set name = 'x'", "SELECT COUNT(*) FROM public.users", None),
        ("delete from `db`.`t` limit 5", "SELECT COUNT(*) FROM `db`.`t`", 5),
        ("UPDATE a JOIN b ON a.id = b.id SET a.x = 1", None, None),
        ("DELETE FROM a USING b", None, None),
        ("DELETE a FROM a JOIN b ON a.id = b.id", None, None),
        ("UPDATE a, b SET a.x = b.x", None, None),
    ],
)
def test_count_query_only_for_one_plain_table(
    sql: str, count_sql: str | None, limit: int | None
) -> None:
    (risk,) = st.analyze(sql)
    assert risk.count_sql == count_sql
    assert risk.limit == limit


def test_reasons_are_readable() -> None:
    (risk,) = st.analyze("DELETE FROM t LIMIT 3")
    assert "WHERE" in risk.reason and "LIMIT 3" in risk.reason
    assert st.analyze("DROP TABLE t")[0].reason.startswith("DROP TABLE")
    assert risk.as_json()["kind"] == "delete_all"


@pytest.mark.parametrize(
    ("sql", "query"),
    [
        ("select 1", True),
        ("SELECT * FROM t WHERE a = 1", True),
        ("values (1), (2)", True),
        ("TABLE t", True),
        ("with a as (select 1) select * from a", True),
        ("select 1 into x", False),
        ("select * from t for update", False),
        ("update t set x = 1", False),
        ("with d as (delete from t returning *) select * from d", False),
        ("insert into t select * from u", False),
        ("show tables", False),
        ("explain select 1", False),
        ("-- c\n", False),
    ],
)
def test_is_query(sql: str, query: bool) -> None:
    assert st.is_query(sql) is query
