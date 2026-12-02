"""The plugin inside a fake editor (API 1.2 stand-ins) with the real backend handlers on
SQLite: running, the results panel, the confirmation, errors in the editor, cancel, the
toolbar, consoles, the connection form and passwords."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from sql_client import connections as cx
from sql_client import main as plugin

from .fakes_sql import (
    FakeSurface,
    SqlContext,
    SqlView,
    SqlWindow,
    project_settings_path,
    user_settings_path,
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def dbfile(tmp_path: Path) -> Path:
    path = tmp_path / "proj" / "data" / "app.db"
    path.parent.mkdir(parents=True)
    c = sqlite3.connect(path)
    c.execute("create table items (id integer primary key, name text)")
    c.executemany("insert into items (name) values (?)", [(f"n{i}",) for i in range(1, 1001)])
    c.commit()
    c.close()
    return path


def rows_in(dbfile: Path) -> tuple[int]:
    c = sqlite3.connect(dbfile)
    try:
        return c.execute("select count(*) from items").fetchone()
    finally:
        c.close()


def write_user(home: Path, connections: list[dict[str, Any]]) -> Path:
    f = home / "config" / "settings.jsonc"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"sql_client": {"connections": connections}}), encoding="utf-8")
    return f


LOCAL = {"name": "local", "dialect": "sqlite", "path": "data/app.db"}


@pytest.fixture
def ctx(home: Path, dbfile: Path) -> Iterator[SqlContext]:
    write_user(home, [LOCAL])
    window = SqlWindow(dbfile.parent.parent)
    c = SqlContext(window, {"page_size": 100})
    plugin.activate(c)
    c.run_all()
    yield c
    c.discard()


def client(ctx: SqlContext) -> plugin.SqlClient:
    assert plugin.CLIENT is not None and plugin.CLIENT.ctx is ctx
    return plugin.CLIENT


def sql_tab(ctx: SqlContext, text: str, caret: int = 0) -> tuple[SqlView, FakeSurface]:
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = SqlView(text, syntax="sql")
    window.add(view)
    view.set_selections([(caret, caret)])
    client(ctx).tab(view)
    return view, ctx.open_results(view)


def test_activation_registers_everything(ctx: SqlContext) -> None:
    assert set(ctx.commands.registered) == {
        "sql.run_statement",
        "sql.run_file",
        "sql.cancel",
        "sql.new_console",
        "sql.add_connection",
        "sql.edit_connection",
        "sql.choose_connection",
        "sql.toggle_results",
        "sql.refresh_databases",
        "sql.select_rows",
        "sql.open_console",
        "sql.copy_name",
        "sql.insert_name",
        "sql.show_ddl",
    }
    assert set(ctx.trees) == {"databases"}
    results = ctx.providers["results"]
    assert results["placement"] == "bottom" and results["mode"] == "always"
    assert results["syntaxes"] == ["sql"] and results["entry"] == "web/results.html"
    assert ctx.toolbar is not None
    assert [i.id for i in ctx.toolbar.items] == [
        "conn",
        "schema",
        "ro",
        "run",
        "cancel",
        "state",
        "results",
    ]
    assert ctx.toolbar.item("run").when == "!sql_client.running"
    assert ctx.hovers
    assert [c.name for c in client(ctx).known_connections()] == ["local"]


def test_run_statement_at_the_caret(ctx: SqlContext) -> None:
    text = "select count(*) from items;\nselect id, name from items order by id"
    view, page = sql_tab(ctx, text, caret=len(text))
    assert page.kinds() == ["replay"]
    tab = client(ctx).tab(view)
    assert tab.connection == "local"  # the only connection
    ctx.run_cmd("sql.run_statement", view)
    assert ctx.context[("sql_client.running", view.id)] is True
    ctx.run_all()
    assert ctx.context[("sql_client.running", view.id)] is None
    assert page.kinds()[1] == "reset"
    (result,) = page.of("result")
    assert [c["name"] for c in result["result"]["columns"]] == ["id", "name"]
    assert len(result["result"]["rows"]) == 100 and result["result"]["has_more"]
    texts = [m["text"] for m in page.of("message")]
    assert texts == [
        "select id, name from items order by id — more than 100 rows (" + texts[0].split("(")[-1]
    ]
    assert page.kinds()[-1] == "state"
    methods = [m for m in ctx.fake_backend.methods() if m != "complete"]  # not the warm-up
    assert methods == ["plan", "execute", "schemas"]
    assert not tab.running and tab.connected
    # the next page through the panel
    page.send({"kind": "page", "id": result["result"]["id"], "offset": 100})
    ctx.run_all()
    (rows,) = page.of("rows")
    assert rows["offset"] == 100 and rows["rows"][0] == ["101", "n101"]


def test_run_file_and_selection(ctx: SqlContext) -> None:
    text = "select 1;\nselect 2;\nselect 3"
    view, page = sql_tab(ctx, text)
    ctx.run_cmd("sql.run_file", view)
    ctx.run_all()
    assert len(page.of("result")) == 3
    assert page.of("message")[-1]["text"].startswith("3 statements done")
    view.set_selections([(10, len(text))])
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    assert len(page.of("result")) == 5


def test_nothing_to_run(ctx: SqlContext) -> None:
    view, page = sql_tab(ctx, "-- just a comment")
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    assert page.of("message")[-1]["text"] == "Nothing to run here"
    assert "execute" not in ctx.fake_backend.methods()


def test_risky_statement_asks_first(ctx: SqlContext, dbfile: Path) -> None:
    view, page = sql_tab(ctx, "delete from items")
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    window = ctx.window
    assert isinstance(window, SqlWindow)
    (dialog,) = window.dialogs
    assert dialog.entry == "web/confirm.html"
    (item,) = dialog.data["statements"]
    assert item["count"] == 1000 and "WHERE" in item["reasons"][0]
    assert "execute" not in ctx.fake_backend.methods()
    dialog.close(None)  # Cancel / Escape
    assert page.of("message")[-1]["text"].startswith("Not run")
    assert not client(ctx).tab(view).running
    assert rows_in(dbfile) == (1000,)
    # again, and run it
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    window.dialogs[-1].close("run")
    ctx.run_all()
    assert rows_in(dbfile) == (0,)


def test_safe_statements_and_read_only_connections_never_ask(ctx: SqlContext, home: Path) -> None:
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view, _ = sql_tab(ctx, "update items set name = 'x' where id = 1")
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    assert window.dialogs == []
    write_user(home, [{**LOCAL, "read_only": True}])
    client(ctx).reload_connections()
    ctx.run_all()
    view2, page2 = sql_tab(ctx, "delete from items")
    assert ctx.toolbar is not None
    assert ctx.toolbar.values[(view2.id, "ro")] == "read-only"
    ctx.run_cmd("sql.run_statement", view2)
    ctx.run_all()
    assert window.dialogs == []
    assert page2.of("message")[-1]["level"] == "error"  # mode=ro refused it


def test_an_error_is_marked_in_the_editor(ctx: SqlContext) -> None:
    text = "select 1;\nselect id,\n  nmae\nfrom items"
    view, page = sql_tab(ctx, text, caret=len(text))
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    assert page.of("message")[-1]["level"] == "error"
    (problem,) = ctx.problems["sql_client"].items[view.id]  # a diagnostic: Problems, F8
    assert problem.severity == "error" and "nmae" in problem.message
    region = problem.region
    assert region is not None
    assert text[region.begin : region.end] == "select id,"  # SQLite: the first line
    line, note = view.annotations[plugin.ERROR_KEY]
    assert line == 1 and note is not None and "nmae" in note
    # the next run clears it
    view.set_selections([(0, 0)])
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    assert plugin.ERROR_KEY not in view.annotations
    assert view.id not in ctx.problems["sql_client"].items


def test_no_error_marks_after_edits(ctx: SqlContext) -> None:
    view, _ = sql_tab(ctx, "select nmae from items")
    ctx.run_cmd("sql.run_statement", view)
    view.type_text(0, "\n")  # the user types while it runs
    ctx.run_all()
    assert view.annotations == {}
    assert view.id not in ctx.problems["sql_client"].items


def test_cancel_stops_the_backend_when_the_database_does_not(
    ctx: SqlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin, "CANCEL_GRACE_S", 0.01)
    view, page = sql_tab(ctx, "select 1")
    tab = client(ctx).tab(view)
    ctx.run_cmd("sql.cancel", view)
    assert ctx.window is not None
    assert "nothing is running" in ctx.window.statuses[-1]  # type: ignore[attr-defined]
    ctx.run_cmd("sql.run_statement", view)
    ctx.drain()  # the plan; the statement "runs" now
    assert tab.running
    tab.backend = ctx.fake_backend
    ctx.discard()  # it never finishes on its own
    ctx.run_cmd("sql.cancel", view)
    ctx.run_all()
    assert ("cancel", {"session": tab.session}) in ctx.fake_backend.requests
    assert ctx.fake_backend.stopped == 1
    assert not tab.connected
    assert "restarting the SQL backend" in page.of("message")[-1]["text"]


def test_toolbar_choices_and_schema(ctx: SqlContext) -> None:
    view, _ = sql_tab(ctx, "select 1")
    c = client(ctx)
    assert c.connection_choices(view) == ["local", plugin.ADD_CONNECTION]
    ctx.run_all()
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    assert c.schema_choices(view) == ["main"]  # loaded after the first run
    assert ctx.toolbar is not None
    assert ctx.toolbar.values[(view.id, "state")] == "connected"
    c.on_schema_picked(view, "main")
    assert view.get_state() == {"connection": "local", "schema": "main"}


def test_a_tab_without_connection_asks_for_one(ctx: SqlContext, home: Path) -> None:
    write_user(home, [LOCAL, {**LOCAL, "name": "other"}])
    client(ctx).reload_connections()
    ctx.run_all()
    view, page = sql_tab(ctx, "select 42")
    c = client(ctx)
    assert c.tab(view).connection is None
    assert c.connection_choices(view)[0] == plugin.NO_CONNECTION
    ctx.run_cmd("sql.run_statement", view)
    window = ctx.window
    assert isinstance(window, SqlWindow)
    assert [i.text for i in window.panels[-1][0]] == ["local", "other", plugin.ADD_CONNECTION]
    window.pick("other")
    ctx.run_all()
    assert view.get_state() == {"connection": "other"}
    assert page.of("result")[0]["result"]["rows"] == [["42"]]


def test_new_console_keeps_its_connection(ctx: SqlContext) -> None:
    ctx.run_cmd("sql.new_console", None)
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = window.views()[-1]
    assert view.syntax == "sql"
    assert view.get_state() == {"connection": "local"}
    assert window.titles[-1] == "SQL: local"
    assert client(ctx).tab(view).connection == "local"


def test_default_connection_setting(home: Path, dbfile: Path) -> None:
    write_user(home, [LOCAL, {**LOCAL, "name": "b"}])
    ctx = SqlContext(SqlWindow(dbfile.parent.parent), {"default_connection": "b"})
    plugin.activate(ctx)
    ctx.run_all()
    view, _ = sql_tab(ctx, "select 1")
    assert client(ctx).tab(view).connection == "b"
    ctx.discard()


def test_a_project_connection_never_replaces_a_user_one(home: Path, dbfile: Path) -> None:
    """A project entry with a user connection's name (any case) is not used — it would
    borrow the name the user's password, default and tabs go by — and says so on the
    project's project.json in the Problems pane."""
    write_user(home, [{**LOCAL, "read_only": True}, {**LOCAL, "name": "user_only"}])
    root = dbfile.parent.parent
    project = project_settings_path(root)
    project.parent.mkdir()
    entries = [LOCAL, {**LOCAL, "name": "USER_ONLY"}, {**LOCAL, "name": "own"}]
    project.write_text(
        json.dumps({"settings": {"sql_client": {"connections": entries}}}), encoding="utf-8"
    )
    ctx = SqlContext(SqlWindow(root))
    plugin.activate(ctx)
    ctx.run_all()
    conns = client(ctx).known_connections()
    assert [(c.name, c.source, c.read_only) for c in conns] == [
        ("local", "user", True),
        ("user_only", "user", False),
        ("own", "project", False),
    ]
    shown = ctx.problems["sql_client.settings"].items[str(project)]
    assert [d.severity for d in shown] == ["warning", "warning"]
    assert "'local' is not used" in shown[0].message
    assert "'USER_ONLY' is not used" in shown[1].message
    ctx.discard()


def test_add_connection_form_tests_and_saves(ctx: SqlContext, home: Path) -> None:
    window = ctx.window
    assert isinstance(window, SqlWindow)
    ctx.run_cmd("sql.add_connection", None)
    (dialog,) = window.dialogs
    assert dialog.entry == "web/connection.html"
    assert dialog.data["mode"] == "add" and dialog.data["names"] == ["local"]
    assert dialog.data["project"] == str(window.project_root)
    # Test connection: through the backend
    dialog.send(
        {"kind": "test", "connection": {"name": "x", "dialect": "sqlite", "path": "data/app.db"}}
    )
    ctx.run_all()
    assert dialog.of("test_result")[-1]["ok"] is True
    assert "SQLite" in dialog.of("test_result")[-1]["message"]
    dialog.send(
        {"kind": "test", "connection": {"name": "x", "dialect": "sqlite", "path": "nope.db"}}
    )
    ctx.run_all()
    assert dialog.of("test_result")[-1]["ok"] is False
    # Save: a PostgreSQL connection in the project, its password in the secrets
    dialog.close(
        {
            "connection": {
                "name": "Prod DB",
                "dialect": "postgresql",
                "host": "db1",
                "user": "app",
            },
            "password": "s3cret",
            "layer": "project",
        }
    )
    ctx.run_all()
    assert window.project_root is not None
    (write,) = ctx.settings.writes
    assert write[:2] == ("project", "connections")
    text = project_settings_path(window.project_root).read_text(encoding="utf-8")
    assert json.loads(text)["settings"]["sql_client"]["connections"] == [
        {"name": "Prod DB", "dialect": "postgresql", "host": "db1", "port": 5432, "user": "app"}
    ]
    assert "s3cret" not in text
    # a project connection's password: under a key bound to the folder and the server
    saved = client(ctx).find_connection("Prod DB")
    assert saved is not None and saved.from_project
    assert ctx.secrets.values == {saved.secret_key: "s3cret"}
    assert saved.secret_key.startswith("project::")
    assert [c.name for c in client(ctx).known_connections()] == ["local", "Prod DB"]


def test_edit_connection_renames_and_moves_the_password(ctx: SqlContext, home: Path) -> None:
    write_user(home, [{"name": "pg", "dialect": "postgresql", "host": "h"}])
    client(ctx).reload_connections()
    ctx.run_all()
    ctx.secrets.values["pg"] = "pw"
    window = ctx.window
    assert isinstance(window, SqlWindow)
    ctx.run_cmd("sql.edit_connection", None, name="pg")
    ctx.run_all()
    (dialog,) = window.dialogs
    assert dialog.data["mode"] == "edit" and dialog.data["has_password"] is True
    assert dialog.data["connection"]["host"] == "h"
    dialog.close(
        {"connection": {"name": "pg2", "dialect": "postgresql", "host": "h2"}, "layer": "user"}
    )
    ctx.run_all()
    text = user_settings_path().read_text(encoding="utf-8")
    assert [c["name"] for c in json.loads(text)["sql_client"]["connections"]] == ["pg2"]
    assert ctx.secrets.values == {"pg2": "pw"}


def test_moving_a_connection_to_the_project_removes_it_from_the_user_settings(
    ctx: SqlContext, home: Path
) -> None:
    write_user(home, [LOCAL, {"name": "pg", "dialect": "postgresql", "host": "h"}])
    client(ctx).reload_connections()
    ctx.run_all()
    window = ctx.window
    assert isinstance(window, SqlWindow)
    ctx.run_cmd("sql.edit_connection", None, name="pg")
    ctx.run_all()
    window.dialogs[-1].close(
        {
            "connection": {"name": "pg", "dialect": "postgresql", "host": "h", "user": "u"},
            "layer": "project",
        }
    )
    ctx.run_all()
    assert [(s, k) for s, k, _v in ctx.settings.writes] == [
        ("project", "connections"),
        ("user", "connections"),
    ]
    assert ctx.settings.writes[1][2] == [LOCAL]
    conns = client(ctx).known_connections()
    assert [(c.name, c.source) for c in conns] == [("local", "user"), ("pg", "project")]


def test_a_failed_settings_write_is_reported(ctx: SqlContext) -> None:
    window = ctx.window
    assert isinstance(window, SqlWindow)
    ctx.settings.fail_with = ValueError("1:5: not valid JSONC")
    ctx.run_cmd("sql.add_connection", None)
    window.dialogs[-1].close(
        {"connection": {"name": "x", "dialect": "sqlite", "path": "x.db"}, "layer": "user"}
    )
    ctx.run_all()
    assert "could not save the connection: 1:5: not valid JSONC" in window.errors[-1]
    assert [c.name for c in client(ctx).known_connections()] == ["local"]


def test_forget_password(ctx: SqlContext, home: Path) -> None:
    write_user(home, [{"name": "pg", "dialect": "postgresql"}])
    client(ctx).reload_connections()
    ctx.run_all()
    ctx.secrets.values["pg"] = "pw"
    original = client(ctx).find_connection("pg")
    assert original is not None
    asyncio.run(client(ctx).store_password(original, original, None, True))
    assert ctx.secrets.values == {}


def test_password_is_asked_when_the_server_refuses(ctx: SqlContext) -> None:
    conn = cx.parse({"name": "pg", "dialect": "postgresql"})[0]
    assert conn is not None
    backend = ctx.fake_backend
    backend.fail_with["test"] = [
        api.BackendError(plugin.AUTH_FAILED, "password authentication failed")
    ]
    calls: list[Any] = []

    async def fake_request(method: str, params: Any = None, **kw: Any) -> Any:
        calls.append(params["password"])
        if params["password"] != "right":
            raise api.BackendError(plugin.AUTH_FAILED, "password authentication failed")
        return {"ok": True}

    backend.request = fake_request  # type: ignore[method-assign]
    ctx.secrets.answers = ["right"]
    out = asyncio.run(client(ctx).call(conn, backend, "test", {}, root=None, timeout=1))
    assert out == {"ok": True}
    assert calls == [None, "right"]
    assert ctx.secrets.prompts[0][:2] == ("pg", "Password for pg")
    assert ctx.secrets.values == {"pg": "right"}  # remembered by the prompt
    # a cancelled prompt
    ctx.secrets.values.clear()
    ctx.secrets.answers = [None]
    with pytest.raises(plugin.Cancelled):
        asyncio.run(client(ctx).call(conn, backend, "test", {}, root=None, timeout=1))


def test_export_from_the_panel(ctx: SqlContext, tmp_path: Path) -> None:
    view, page = sql_tab(ctx, "select id, name from items order by id")
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    rid = page.of("result")[0]["result"]["id"]
    window = ctx.window
    assert isinstance(window, SqlWindow)
    window.save_answer = tmp_path / "items.csv"
    page.send({"kind": "export", "id": rid, "scope": "all", "offset": 0})
    (asked,) = window.save_dialogs
    assert asked["title"] == "Export all rows to CSV"
    assert str(asked["default_path"]).startswith("local-") and asked["default_path"].endswith(
        ".csv"
    )
    assert asked["filters"][0] == ("CSV files", "*.csv")
    ctx.run_all()
    out = tmp_path / "items.csv"
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1001
    assert page.of("message")[-1]["text"].startswith("Exported 1000 rows")
    # this page only
    window.save_answer = tmp_path / "page.csv"
    page.send({"kind": "export", "id": rid, "scope": "page", "offset": 100})
    ctx.run_all()
    lines = (tmp_path / "page.csv").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 101 and lines[1].startswith("101,")
    assert window.save_dialogs[-1]["title"] == "Export this page to CSV"
    # cancelled: nothing happens
    window.save_answer = None
    before = len(page.of("message"))
    page.send({"kind": "export", "id": rid, "scope": "all", "offset": 0})
    ctx.run_all()
    assert len(page.of("message")) == before


def test_hover_shows_the_columns_of_a_table(ctx: SqlContext) -> None:
    text = "select * from items"
    view, _ = sql_tab(ctx, text)
    hover = ctx.hovers[0]
    result = asyncio.run(hover(view, 16))  # SQLite: from the schema cache at once
    assert isinstance(result, api.Hover)
    assert "**items** (2 columns)" in result.markdown and "`id`" in result.markdown
    region = result.region
    assert region is not None and text[region.begin : region.end] == "items"
    assert asyncio.run(hover(view, 2)) is None  # "select" is no table


def test_completion_offers_the_columns_of_an_alias(ctx: SqlContext) -> None:
    (fn, kwargs) = ctx.completions[0]
    assert kwargs["syntaxes"] == ["sql"] and kwargs["trigger_characters"] == ["."]
    text = "select i. from items i"
    view, _ = sql_tab(ctx, text)
    result = asyncio.run(fn(view, text.index(".") + 1))
    assert [(c.label, c.kind) for c in result] == [("id", "field"), ("name", "field")]
    assert result[0].detail == "INTEGER · i"
    assert result[0].sort_text is not None and result[0].sort_text.startswith("0")
    tables = asyncio.run(fn(view, text.index("items")))  # "from |items"
    assert [c.label for c in tables if c.kind == "class"] == ["items"]
    keywords = asyncio.run(fn(view, 0))
    assert {c.kind for c in keywords} == {"keyword"}


def test_a_new_sql_tab_warms_the_backend_up_once(ctx: SqlContext) -> None:
    # The backend starts lazily and its first answer is slower than the completion
    # provider's timeout: a tab's first sight of a connection asks for a quiet completion.
    sql_tab(ctx, "select 1")
    ctx.run_all()
    backend = ctx.fake_backend
    assert backend.methods().count("complete") == 1
    sql_tab(ctx, "select 2")
    ctx.run_all()
    assert backend.methods().count("complete") == 1  # same backend, same connection
    asyncio.run(backend.stop())  # a restarted backend is cold again
    sql_tab(ctx, "select 3")
    ctx.run_all()
    assert backend.methods().count("complete") == 2


def test_no_completion_without_a_connection(ctx: SqlContext, home: Path) -> None:
    write_user(home, [LOCAL, {**LOCAL, "name": "other"}])
    client(ctx).reload_connections()
    ctx.run_all()
    view, _ = sql_tab(ctx, "select * from ")
    fn, _kw = ctx.completions[0]
    assert fn(view, 14) is None


def test_a_closed_tab_closes_its_session(ctx: SqlContext) -> None:
    view, _ = sql_tab(ctx, "select 1")
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    tab = client(ctx).tab(view)
    assert ctx.fake_backend.handlers.sessions.find(tab.session) is not None
    view.close()
    assert tab.page is not None
    tab.page.dispose()
    ctx.run_all()
    assert ctx.fake_backend.handlers.sessions.find(tab.session) is None
    assert view.id not in client(ctx).tabs


def test_a_late_panel_gets_everything_again(ctx: SqlContext) -> None:
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = SqlView("select 7", syntax="sql")
    window.add(view)
    results = ctx.preview_providers["results"]
    results.collapsed[view.id] = True
    ctx.run_cmd("sql.run_statement", view)
    assert results.calls == [("show", view.id)]  # collapsed: running expands it
    ctx.run_all()
    page = ctx.open_results(view)
    (replay,) = page.of("replay")
    assert replay["results"][0]["rows"] == [["7"]]
    assert replay["page_size"] == 100


def test_the_results_toggle(ctx: SqlContext) -> None:
    view, _page = sql_tab(ctx, "select 1")
    assert ctx.toolbar is not None
    toggle = ctx.toolbar.item("results")
    assert toggle.command == "sql.toggle_results"
    results = ctx.preview_providers["results"]
    assert toggle.checked(view) is True
    updates = ctx.toolbar.updates
    ctx.run_cmd("sql.toggle_results", view)
    assert results.calls[-1] == ("hide", view.id) and toggle.checked(view) is False
    assert ctx.toolbar.updates > updates  # layout_changed: the toggle reads its state again
    ctx.run_cmd("sql.toggle_results", view)
    assert results.calls[-1] == ("show", view.id) and toggle.checked(view) is True
    # the user collapses it, a statement runs: it opens again
    results.hide(view)
    ctx.run_cmd("sql.run_statement", view)
    assert results.calls[-1] == ("show", view.id) and toggle.checked(view) is True
    ctx.run_all()
    # a tab that shows another preview: no toggle state, the command says so
    results.foreign.add(view.id)
    assert toggle.checked(view) is False
    ctx.run_cmd("sql.toggle_results", view)
    assert ctx.window is not None
    assert "no results panel" in ctx.window.statuses[-1]  # type: ignore[attr-defined]


def test_results_panel_setting_collapses_new_tabs(home: Path, dbfile: Path) -> None:
    write_user(home, [LOCAL])
    ctx = SqlContext(SqlWindow(dbfile.parent.parent), {"results_panel": "collapsed"})
    plugin.activate(ctx)
    ctx.run_all()
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = window.add(SqlView("select 1", syntax="sql"))
    client(ctx).tab(view)
    results = ctx.preview_providers["results"]
    assert results.calls == [("hide", view.id)]
    assert view.get_state()["results"] == "collapsed"
    # a tab seen before (its state says so: restored from the session) keeps its layout
    again = window.add(SqlView("select 2", syntax="sql"))
    again.state = {"connection": "local", "results": "collapsed"}
    client(ctx).tab(again)
    assert ("hide", again.id) not in results.calls
    ctx.discard()


def test_backend_restart_marks_tabs_disconnected(ctx: SqlContext) -> None:
    view, _ = sql_tab(ctx, "select 1")
    ctx.run_cmd("sql.run_statement", view)
    ctx.run_all()
    tab = client(ctx).tab(view)
    assert tab.connected
    asyncio.run(ctx.fake_backend.stop())
    assert not tab.connected
    assert ctx.toolbar is not None and ctx.toolbar.values[(view.id, "state")] == ""


def test_the_active_tab_gets_its_connection_at_activation(home: Path, dbfile: Path) -> None:
    write_user(home, [LOCAL])
    window = SqlWindow(dbfile.parent.parent)
    view = window.add(SqlView("select 1", syntax="sql"))
    ctx = SqlContext(window)
    plugin.activate(ctx)  # the active tab is known at once, the connections with it
    assert client(ctx).tab(view).connection == "local"
    ctx.discard()


def test_cancel_before_anything_runs_drops_the_run(ctx: SqlContext) -> None:
    view, page = sql_tab(ctx, "select 1")
    tab = client(ctx).tab(view)
    ctx.run_cmd("sql.run_statement", view)
    assert tab.running and tab.phase == "plan"
    ctx.run_cmd("sql.cancel", view)
    assert not tab.running
    assert page.of("message")[-1]["text"] == "Cancelled — nothing ran"
    ctx.run_all()  # the plan's answer comes back: ignored
    assert "execute" not in ctx.fake_backend.methods()
    assert ctx.fake_backend.stopped == 0
