"""The results panel's model in the editor and the texts of the Messages tab."""

from __future__ import annotations

from sql_client.results import ResultsModel, duration, outcome_text, summary


def test_summary_and_duration() -> None:
    assert summary("select *\n  from   t") == "select * from t"
    assert summary("x" * 100, 10) == "xxxxxxxxx…"
    assert duration(12) == "12 ms"
    assert duration(1500) == "1.50 s"
    assert duration(None) == ""


def test_outcome_texts() -> None:
    rows = {
        "kind": "result",
        "result": {"rows": [[1]] * 3, "has_more": False, "total": 3},
        "duration_ms": 5,
    }
    assert outcome_text(rows, "select 1") == ("info", "select 1 — 3 rows (5 ms)")
    more = {
        "kind": "result",
        "result": {"rows": [[1]] * 2, "has_more": True, "total": None},
        "duration_ms": 5,
    }
    assert outcome_text(more, "select 1")[1] == "select 1 — more than 2 rows (5 ms)"
    pg = {"kind": "result", "result": None, "rowcount": 3, "status": "UPDATE 3", "duration_ms": 1}
    assert (
        outcome_text(pg, "update t set a=1")[1]
        == "update t set a=1 — UPDATE 3, 3 rows affected (1 ms)"
    )
    ddl = {"kind": "result", "result": None, "rowcount": None, "status": None, "duration_ms": 1}
    assert outcome_text(ddl, "create table t (a int)")[1].endswith("— done (1 ms)")
    err = {"kind": "error", "message": 'relation "t" does not exist'}
    assert outcome_text(err, "select * from t") == (
        "error",
        'select * from t — relation "t" does not exist',
    )
    cancelled = {"kind": "error", "message": "canceling statement", "cancelled": True}
    assert outcome_text(cancelled, "select pg_sleep(9)")[0] == "warning"


def test_model_keeps_results_and_messages_for_a_late_page() -> None:
    m = ResultsModel()
    assert m.reset("dev") == {"kind": "reset", "running": True, "connection": "dev"}
    m.message("info", "hello", now=0)
    added = m.add_result(
        {"id": 1, "columns": [], "rows": [["a"]], "offset": 0, "has_more": True, "total": None},
        "select a from t",
        0,
    )
    assert added["result"]["title"] == "1: select a from t"
    page = m.page({"id": 1, "rows": [["b"]], "offset": 500, "has_more": False, "total": 501})
    assert page == {
        "kind": "rows",
        "id": 1,
        "rows": [["b"]],
        "offset": 500,
        "has_more": False,
        "total": 501,
    }
    assert m.page({"id": 9}) is None
    replay = m.replay(page_size=500)
    assert replay["kind"] == "replay" and replay["running"] and replay["page_size"] == 500
    assert replay["results"][0]["rows"] == [["b"]]
    assert [x["text"] for x in replay["messages"]] == ["hello"]
    assert m.finish() == {"kind": "state", "running": False}
    m.reset("dev")
    assert m.results == [] and len(m.messages) == 1  # messages stay across runs
    assert m.clear_messages() == {"kind": "clear_messages"} and m.messages == []


def test_messages_are_capped() -> None:
    m = ResultsModel()
    for i in range(600):
        m.message("info", str(i))
    assert len(m.messages) == 500 and m.messages[0]["text"] == "100"
