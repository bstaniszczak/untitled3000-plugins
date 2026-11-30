"""The backend against real databases: SQLite always; PostgreSQL and MySQL / MariaDB when a
server is configured (``U3K_TEST_POSTGRES`` / ``U3K_TEST_MYSQL``, the CI's service
containers) — otherwise those cases are skipped."""

from __future__ import annotations

import csv
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from sql_client.backend import server as srv
from sql_client.backend.server import Handlers

from .conftest import Db, FakeServer, RpcError


def stmts(text: str) -> list[dict[str, Any]]:
    from sql_client.backend.statements import split

    return [s.as_json() for s in split(text)]


def run(
    handlers: Handlers, db: Db, text: str, *, session: str = "s1", **extra: Any
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    server = handlers.server
    before = len(server.progressed)
    params = {
        "session": session,
        "connection": db.connection(**extra.pop("connection", {})),
        "password": db.password,
        "statements": stmts(text),
        **extra,
    }
    out = handlers.execute(params)
    return out, server.progressed[before:]


def items_table(db: Db, rows: int = 0) -> str:
    t = db.table()
    db.exec(
        f"create table {t} (id integer primary key, name varchar(40), price decimal(10, 2),"
        f" data {db.blob}, created date)"
    )
    if rows:
        db.insert_rows(t, rows)
    return t


def test_setup_registers_every_method(server: FakeServer, handlers: Handlers) -> None:
    assert set(server.methods) == set(srv.METHODS)
    assert server.shutdown


def test_select_first_page_and_values(handlers: Handlers, db: Db) -> None:
    t = items_table(db)
    db.exec(
        f"insert into {t} (id, name, price, data, created) values"
        f" (1, 'zażółć', 12.50, {db.hex_literal(b'\x00\xff')}, '2026-11-30'),"
        f" (2, NULL, NULL, NULL, NULL)"
    )
    out, progress = run(handlers, db, f"select id, name, price, data, created from {t} order by id")
    assert out == {"executed": 1, "total": 1, "error": False, "cancelled": False}
    (p,) = progress
    assert p["kind"] == "result" and p["index"] == 0
    result = p["result"]
    assert [c["name"] for c in result["columns"]] == ["id", "name", "price", "data", "created"]
    assert [c["numeric"] for c in result["columns"]] == [True, False, True, False, False]
    first, second = result["rows"]
    assert first[0] == "1" and first[1] == "zażółć"
    assert first[2] in ("12.50", "12.5")
    assert first[3] == {"hex": "00ff", "size": 2}
    assert first[4] == "2026-11-30"
    assert second == ["2", None, None, None, None]
    assert result["has_more"] is False


def test_paging_forward_and_back(handlers: Handlers, db: Db) -> None:
    t = items_table(db, rows=1234)
    _, (p,) = run(handlers, db, f"select id from {t} order by id", page_size=100)
    r = p["result"]
    assert len(r["rows"]) == 100 and r["has_more"] is True and r["total"] is None
    page = handlers.fetch({"session": "s1", "result": r["id"], "offset": 1200, "count": 100})
    assert [row[0] for row in page["rows"]] == [str(i) for i in range(1201, 1235)]
    assert page["has_more"] is False and page["total"] == 1234
    back = handlers.fetch({"session": "s1", "result": r["id"], "offset": 100, "count": 3})
    assert [row[0] for row in back["rows"]] == ["101", "102", "103"]
    assert back["has_more"] is True


def test_forward_only_results_keep_max_rows(handlers: Handlers, db: Db) -> None:
    t = items_table(db, rows=500)
    _, (p,) = run(handlers, db, f"select id from {t} order by id", page_size=100, max_rows=150)
    rid = p["result"]["id"]
    if db.dialect == "postgresql":  # a scrollable server-side cursor: any page
        page = handlers.fetch({"session": "s1", "result": rid, "offset": 400, "count": 100})
        assert page["rows"][0] == ["401"]
        return
    page = handlers.fetch({"session": "s1", "result": rid, "offset": 100, "count": 100})
    assert len(page["rows"]) == 50 and page["has_more"] is True
    with pytest.raises(RpcError) as e:
        handlers.fetch({"session": "s1", "result": rid, "offset": 200, "count": 100})
    assert e.value.code == srv.ROWS_RELEASED


def test_dml_reports_rows_affected(handlers: Handlers, db: Db) -> None:
    t = items_table(db, rows=5)
    out, progress = run(
        handlers, db, f"update {t} set name = 'x' where id <= 3; delete from {t} where id = 5"
    )
    assert out["executed"] == 2
    assert [p["rowcount"] for p in progress] == [3, 1]
    assert all(p["result"] is None for p in progress)
    if db.dialect == "postgresql":
        assert [p["status"] for p in progress] == ["UPDATE 3", "DELETE 1"]


def test_an_error_stops_the_run_and_says_where(handlers: Handlers, db: Db) -> None:
    t = items_table(db, rows=1)
    text = f"select 1;\nselect id,\n  nmae\n from {t};\ninsert into {t} (id) values (99)"
    out, progress = run(handlers, db, text)
    assert out == {"executed": 1, "total": 3, "error": True, "cancelled": False}
    err = progress[-1]
    assert err["kind"] == "error" and err["index"] == 1
    assert "nmae" in err["message"]
    sql = stmts(text)[1]["sql"]
    if db.dialect == "postgresql":
        assert err["position"] == sql.index("nmae") + 1  # through the server-side cursor
        assert err["sqlstate"] == "42703"
    else:
        assert err["position"] is None
    count = handlers.execute(
        {
            "session": "s1",
            "connection": db.connection(),
            "password": db.password,
            "statements": stmts(f"select count(*) from {t} where id = 99"),
        }
    )
    assert count["executed"] == 1
    assert handlers.server.progressed[-1]["result"]["rows"] == [["0"]]  # the insert never ran


def test_postgres_error_position_of_a_plain_statement(handlers: Handlers, db: Db) -> None:
    if db.dialect != "postgresql":
        pytest.skip("PostgreSQL reports positions")
    text = "update nowhere set x = 1"
    _, progress = run(handlers, db, text)
    assert progress[-1]["position"] == text.index("nowhere") + 1


def test_mysql_error_line(handlers: Handlers, db: Db) -> None:
    if db.dialect != "mysql":
        pytest.skip("MySQL reports lines")
    _, progress = run(handlers, db, "select 1,\n  2\n  frm dual")
    err = progress[-1]
    assert err["kind"] == "error" and err["line"] == 3


def test_read_only_connection_is_enforced_by_the_session(handlers: Handlers, db: Db) -> None:
    t = items_table(db, rows=2)
    out, progress = run(
        handlers,
        db,
        f"select count(*) from {t}; insert into {t} (id) values (7)",
        connection={"read_only": True},
    )
    assert out["executed"] == 1 and out["error"]
    assert progress[0]["result"]["rows"] == [["2"]]
    err = progress[1]["message"].lower()
    assert "read" in err  # "read-only transaction" / "attempt to write a readonly database"


def test_cancel_interrupts_a_running_statement(handlers: Handlers, db: Db) -> None:
    result: dict[str, Any] = {}

    def go() -> None:
        result["out"], result["progress"] = run(handlers, db, db.sleep(30) + "; select 2")

    th = threading.Thread(target=go)
    t0 = time.monotonic()
    th.start()
    session = None
    for _ in range(200):
        session = handlers.sessions.find("s1")
        if session is not None and session.running:
            break
        time.sleep(0.02)
    time.sleep(0.3)
    assert handlers.cancel({"session": "s1"}) == {"cancelled": True}
    th.join(20)
    assert not th.is_alive()
    assert time.monotonic() - t0 < 15
    out = result["out"]
    assert out["executed"] < 2
    assert out["cancelled"] or result["progress"][-1].get("cancelled")
    # the session still works afterwards
    out2, progress2 = run(handlers, db, "select 3")
    assert out2["executed"] == 1 and progress2[0]["result"]["rows"] == [["3"]]


def test_cancel_without_a_running_statement(handlers: Handlers, db: Db) -> None:
    assert handlers.cancel({"session": "nope"}) == {"cancelled": False}
    run(handlers, db, "select 1")
    assert handlers.cancel({"session": "s1"}) == {"cancelled": False}


def read_csv(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def test_export_all_rows_and_one_page(handlers: Handlers, db: Db, tmp_path: Path) -> None:
    t = items_table(db, rows=2345)
    _, (p,) = run(
        handlers, db, f"select id, name from {t} order by id", page_size=100, max_rows=500
    )
    rid = p["result"]["id"]
    out = tmp_path / "all.csv"
    done = handlers.export({"session": "s1", "result": rid, "path": str(out), "scope": "all"})
    assert done == {"rows": 2345, "path": str(out)}
    rows = read_csv(out)
    assert rows[0] == ["id", "name"] and rows[1] == ["1", "n1"] and rows[-1] == ["2345", "n2345"]
    assert any(isinstance(x, dict) and x.get("rows") for x in handlers.server.progressed)
    page = tmp_path / "page.csv"
    done = handlers.export(
        {
            "session": "s1",
            "result": rid,
            "path": str(page),
            "scope": "page",
            "offset": 100,
            "count": 100,
        }
    )
    assert done["rows"] == 100
    assert read_csv(page)[1] == ["101", "n101"]
    # paging still works after the export
    again = handlers.fetch({"session": "s1", "result": rid, "offset": 0, "count": 2})
    assert again["rows"] == [["1", "n1"], ["2", "n2"]]


def test_export_of_a_released_query_runs_it_again(
    handlers: Handlers, db: Db, tmp_path: Path
) -> None:
    t = items_table(db, rows=300)
    _, progress = run(handlers, db, f"select id from {t} order by id; select 1", page_size=10)
    rid = progress[0]["result"]["id"]
    out = tmp_path / "again.csv"
    assert handlers.export({"session": "s1", "result": rid, "path": str(out)})["rows"] == 300


def test_export_to_a_bad_path(handlers: Handlers, db: Db, tmp_path: Path) -> None:
    _, (p,) = run(handlers, db, "select 1")
    with pytest.raises(RpcError) as e:
        handlers.export(
            {"session": "s1", "result": p["result"]["id"], "path": str(tmp_path / "no" / "x.csv")}
        )
    assert e.value.code == srv.BAD_REQUEST


def test_plan_counts_rows_of_a_risky_statement(handlers: Handlers, db: Db) -> None:
    t = items_table(db, rows=42)
    plan = handlers.plan(
        {
            "text": f"select 1; delete from {t}; update {t} set name = 'x' where id = 1",
            "mode": "file",
            "check_risks": True,
            "count": True,
            "session": "s1",
            "connection": db.connection(),
            "password": db.password,
        }
    )
    a, b, c = plan["statements"]
    assert a["risks"] == [] and c["risks"] == []
    assert [r["kind"] for r in b["risks"]] == ["delete_all"]
    assert b["count"] == 42
    db.exec(f"select count(*) from {t}")  # nothing was deleted


def test_plan_without_checks_never_connects(handlers: Handlers) -> None:
    plan = handlers.plan({"text": "delete from t", "mode": "caret", "caret": 0})
    assert plan["statements"][0]["risks"] == []
    assert handlers.sessions.find("s1") is None
    with pytest.raises(RpcError):
        handlers.plan({"text": "x", "mode": "bogus"})


def test_schemas_and_columns(handlers: Handlers, db: Db) -> None:
    t = items_table(db)
    out = handlers.schemas(
        {"session": "s1", "connection": db.connection(), "password": db.password}
    )
    assert out["schemas"]
    expected = {"postgresql": "public", "sqlite": "main", "mysql": db.cfg.get("database")}
    assert out["current"] == expected[db.dialect]
    cols = handlers.columns({"session": "s1", "table": t})
    assert cols is not None
    assert [c["name"] for c in cols] == ["id", "name", "price", "data", "created"]
    assert handlers.columns({"session": "s1", "table": "no_such_table"}) == []
    assert handlers.columns({"session": "other", "table": t}) is None


def test_use_schema(handlers: Handlers, db: Db) -> None:
    if db.dialect == "postgresql":
        schema = f"u3k_{db.table()}"
        db.names.remove(schema[4:])
        db.exec(f"create schema {schema}", f"create table {schema}.only_here (a int)")
        try:
            out, progress = run(handlers, db, "select count(*) from only_here", schema=schema)
            assert out["executed"] == 1 and progress[0]["result"]["rows"] == [["0"]]
        finally:
            db.exec(f"drop schema {schema} cascade")
    elif db.dialect == "mysql":
        out, progress = run(handlers, db, "select database()", schema="information_schema")
        assert progress[0]["result"]["rows"] == [["information_schema"]]
    else:
        out, _ = run(handlers, db, "select 1", schema="main")
        assert out["executed"] == 1


def test_test_connection(handlers: Handlers, db: Db) -> None:
    out = handlers.test({"connection": db.connection(), "password": db.password})
    assert out["version"]
    if db.dialect == "sqlite":
        return
    with pytest.raises(RpcError) as e:
        handlers.test({"connection": db.connection(), "password": "definitely-wrong"})
    assert e.value.code == srv.AUTH_FAILED


def test_sqlite_missing_file_and_create(handlers: Handlers, tmp_path: Path) -> None:
    missing = {"name": "m", "dialect": "sqlite", "path": str(tmp_path / "missing.db")}
    with pytest.raises(RpcError) as e:
        handlers.test({"connection": missing})
    assert e.value.code == srv.CONNECT_FAILED
    assert not (tmp_path / "missing.db").exists()
    handlers.test({"connection": {**missing, "options": {"create": True}}})
    assert (tmp_path / "missing.db").exists()


def test_bad_requests(handlers: Handlers) -> None:
    with pytest.raises(RpcError) as e:
        handlers.execute({"session": "s", "connection": {"dialect": "oracle"}, "statements": []})
    assert e.value.code == srv.BAD_REQUEST
    with pytest.raises(RpcError) as e:
        handlers.fetch({"session": "nobody", "result": 1})
    assert e.value.code == srv.NOT_CONNECTED


def test_reconnects_when_the_connection_changes_and_closes(handlers: Handlers, db: Db) -> None:
    run(handlers, db, "select 1")
    session = handlers.sessions.find("s1")
    assert session is not None
    first = session.conn
    run(handlers, db, "select 1")
    assert session.conn is first
    run(handlers, db, "select 1", connection={"read_only": True})
    assert session.conn is not first
    assert handlers.close({"session": "s1"}) == {"closed": True}
    assert handlers.sessions.find("s1") is None
    assert handlers.close({"session": "s1"}) == {"closed": False}


def test_a_new_run_releases_the_old_results(handlers: Handlers, db: Db) -> None:
    _, (p,) = run(handlers, db, "select 1")
    run(handlers, db, "select 2")
    with pytest.raises(RpcError) as e:
        handlers.fetch({"session": "s1", "result": p["result"]["id"], "offset": 0, "count": 1})
    assert e.value.code == srv.NO_RESULT


def test_postgres_keeps_several_results_open(handlers: Handlers, db: Db) -> None:
    if db.dialect != "postgresql":
        pytest.skip("only PostgreSQL reads several results at once")
    t = items_table(db, rows=50)
    _, progress = run(handlers, db, f"select id from {t} order by id; select 2", page_size=10)
    page = handlers.fetch(
        {"session": "s1", "result": progress[0]["result"]["id"], "offset": 40, "count": 10}
    )
    assert page["rows"][0] == ["41"] and page["has_more"] is False
