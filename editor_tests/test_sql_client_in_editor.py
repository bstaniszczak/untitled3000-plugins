"""The SQL client inside the real editor (plugin API 1.4): its environment is created with
the editor's uv, a ``.sql`` file runs against SQLite through the backend process, the
results panel and the toolbar, an error marked in the editor, cancel, a console that
keeps its connection in the session, the Databases tree loading lazily, completion after
``alias.``, and the Results toggle.

Run from an editor checkout with API 1.4 (editor 0.6.0: trusted folders);
older editors skip it. The plugin's environment is installed from PyPI with the editor's
uv (``uv`` on PATH on CI), which takes a while the first time."""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import pump
from untitled3000 import api

pytestmark = pytest.mark.skipif(
    not hasattr(api.PluginContext, "is_trusted"),
    reason="sql_client needs plugin API 1.4 (editor 0.6.0)",
)

PLUGIN_SRC = Path(__file__).resolve().parent.parent / "sql_client"
MODULE = "u3k_plugins.sql_client.main"
ENV_TIMEOUT = 600  # creating the environment: drivers from PyPI
TIMEOUT = 60
LONG_QUERY = (
    "with recursive c(x) as (select 1 union all select x + 1 from c where x < 5000000000)"
    " select count(*) from c"
)


@pytest.fixture
def sql_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    data = home / "data"
    (data / "plugins").mkdir(parents=True)
    shutil.copytree(
        PLUGIN_SRC, data / "plugins" / "sql_client", ignore=shutil.ignore_patterns("__pycache__")
    )
    (data / "plugins.json").write_text(json.dumps({"sql_client": {"enabled": True}}))
    db = tmp_path / "app.db"
    c = sqlite3.connect(db)
    c.execute("create table items (id integer primary key, name text)")
    c.executemany("insert into items (name) values (?)", [(f"n{i}",) for i in range(1, 1001)])
    c.commit()
    c.close()
    config = home / "config"
    config.mkdir(parents=True)
    settings = {
        "sql_client": {"connections": [{"name": "local", "dialect": "sqlite", "path": str(db)}]}
    }
    (config / "settings.jsonc").write_text(json.dumps(settings))
    return home


@pytest.fixture
def frame(sql_home: Path, u3k: Any) -> Iterator[Any]:
    host = u3k.app.plugins
    host.start(defer=False)
    rec = host.records["sql_client"]
    if rec.state == "env_missing":
        host.envs.ensure("sql_client", quiet=True)
        assert pump(lambda: rec.state != "env_missing", timeout=ENV_TIMEOUT), rec.error
    assert rec.state in ("inactive", "active"), rec.error
    yield u3k
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def client() -> Any:
    return sys.modules[MODULE].CLIENT


def open_sql(frame: Any, path: Path, text: str) -> Any:
    path.write_text(text, encoding="utf-8")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    assert pump(lambda: MODULE in sys.modules and client() is not None, timeout=TIMEOUT)
    assert pump(lambda: client().known_connections() != [], timeout=TIMEOUT)
    return view


def focused(frame: Any, view: Any) -> Any:
    frame.focus_view(view)
    assert pump(lambda: frame.active_view() is view, timeout=TIMEOUT)
    return view


def tab_of(view: Any) -> Any:
    assert pump(lambda: view.buffer.id in client().tabs, timeout=TIMEOUT)
    return client().tabs[view.buffer.id]


def messages(tab: Any) -> list[str]:
    return [m["text"] for m in tab.model.messages]


def run_and_wait(frame: Any, tab: Any, command: str = "sql.run_statement") -> None:
    assert frame.run_command(command)
    assert pump(lambda: not tab.running and tab.model.messages, timeout=TIMEOUT), messages(tab)


def test_run_a_statement_and_see_the_result(frame: Any, tmp_path: Path) -> None:
    view = open_sql(frame, tmp_path / "q.sql", "select count(*) from items;\nselect 1")
    view.GotoPos(0)
    tab = tab_of(view)
    assert tab.connection == "local"
    run_and_wait(frame, tab)
    assert messages(tab)[-1].startswith("select count(*) from items — 1 row")
    assert tab.model.results[0]["rows"] == [["1000"]]
    assert tab.connected
    backend = tab.backend
    assert backend is not None and backend.state == "ready"  # a real process


def test_run_file_paging_and_the_toolbar(frame: Any, tmp_path: Path) -> None:
    view = open_sql(frame, tmp_path / "f.sql", "select id from items order by id;\nselect 2;")
    tab = tab_of(view)
    page = view.page
    assert pump(lambda: "sql_client.sql" in page.toolbars.panels, timeout=TIMEOUT)
    panel = page.toolbars.panels["sql_client.sql"]
    assert "local" in list(panel.controls["conn"][1].GetItems())
    assert panel.controls["run"][1].IsEnabled()
    run_and_wait(frame, tab, "sql.run_file")
    assert len(tab.model.results) == 2
    assert messages(tab)[-1].startswith("2 statements done")
    assert pump(lambda: tab.schemas == ["main"], timeout=TIMEOUT)


def test_the_results_panel_is_below_the_editor(frame: Any, tmp_path: Path) -> None:
    import wx

    view = open_sql(frame, tmp_path / "p.sql", "select 1")
    sp = view.page.splitter
    assert pump(lambda: sp.IsSplit(), timeout=TIMEOUT)
    assert sp.GetSplitMode() == wx.SPLIT_HORIZONTAL  # bottom, always shown
    tab = tab_of(view)
    assert pump(lambda: tab.page is not None, timeout=TIMEOUT)


def test_an_error_is_marked_in_the_editor(frame: Any, tmp_path: Path) -> None:
    view = open_sql(frame, tmp_path / "e.sql", "select 1;\nselect nmae\nfrom items")
    view.GotoPos(view.GetLength())
    tab = tab_of(view)
    run_and_wait(frame, tab)
    assert tab.model.messages[-1]["level"] == "error"
    assert "nmae" in messages(tab)[-1]
    assert "nmae" in view.AnnotationGetText(1)


def test_cancel_a_long_statement(frame: Any, tmp_path: Path) -> None:
    view = open_sql(frame, tmp_path / "c.sql", "select 1")
    tab = tab_of(view)
    run_and_wait(frame, tab)  # the backend runs and the tab is connected
    view.SetText(LONG_QUERY)
    assert frame.run_command("sql.run_statement")
    pump(lambda: False, timeout=1.5)  # the plan, then the statement runs
    assert tab.running
    assert frame.run_command("sql.cancel")
    assert pump(lambda: not tab.running, timeout=TIMEOUT)
    last = tab.model.messages[-1]
    assert last["level"] == "warning" and "cancelled" in last["text"], messages(tab)
    assert tab.backend.state == "ready"  # SQLite stopped: no restart was needed


def test_console_keeps_its_connection_in_the_session(frame: Any) -> None:
    from untitled3000.ui.workspace import capture

    assert frame.run_command("sql.new_console", {"connection": "local"})
    assert pump(lambda: frame.active_view() is not None and frame.active_view().buffer.path is None)
    view = frame.active_view()
    assert view.buffer.syntax == "sql"
    session, _b, _h = capture(frame)
    states = [t.plugin_state for g in session.groups for t in g.tabs if t.path is None]
    assert {"sql_client": {"connection": "local"}} in states
    tab = tab_of(view)
    assert tab.connection == "local"
    view.SetText("select 41 + 1")
    run_and_wait(frame, tab)
    assert tab.model.results[0]["rows"] == [["42"]]


def test_the_databases_tree_loads_lazily(frame: Any, tmp_path: Path) -> None:
    open_sql(frame, tmp_path / "t.sql", "select 1")
    tree = client().schema_tree.view
    assert tree is not None and tree.id == "sql_client.databases"
    assert frame.run_command("plugins.toggle_pane", {"pane": tree.id})
    panel = tree.panel_in(frame)
    assert panel is not None
    assert pump(lambda: panel.shown_ids() == ["local"], timeout=TIMEOUT)
    panel.tree.Expand(panel.item_of("local"))  # SQLite: the folders right below
    folders = ["local/main/:tables", "local/main/:views"]
    assert pump(lambda: panel.shown_ids("local") == folders, timeout=TIMEOUT)
    assert panel.shown_ids("local/main/:views") == []  # nothing asked for yet
    panel.tree.Expand(panel.item_of("local/main/:tables"))
    table = "local/main/:tables/items"
    assert pump(lambda: panel.shown_ids("local/main/:tables") == [table], timeout=TIMEOUT)
    panel.tree.Expand(panel.item_of(table))
    columns = "local/main/:t/items/:columns"
    assert pump(lambda: columns in panel.shown_ids(table), timeout=TIMEOUT)
    assert pump(
        lambda: panel.shown_ids(columns) == [f"{columns}/id", f"{columns}/name"],
        timeout=TIMEOUT,
    )  # "Columns" comes expanded
    assert panel.row_texts(columns)[0].startswith("id — INTEGER · PK")


def test_completion_offers_the_columns_after_an_alias(frame: Any, tmp_path: Path) -> None:
    view = focused(frame, open_sql(frame, tmp_path / "c.sql", "select  from items i"))
    tab_of(view)
    feats = frame.lsp.features

    def labels() -> list[str]:
        return [r.label for r in feats.popup().rows] if feats.completion_visible() else []

    # In this test the first "." is the backend's first request: it starts the process,
    # connects and reads the schema, which on a slow CI machine takes longer than the
    # provider's 2 s timeout (COMPLETE_TIMEOUT_S) — that answer is dropped and nothing asks
    # again. So, like a user would, type "i." again until the list comes (the backend is
    # warm by then); the overall limit stays TIMEOUT.
    deadline = time.monotonic() + TIMEOUT
    while True:
        view.SetText("select  from items i")
        view.GotoPos(len("select "))
        for ch in "i.":  # typed as the keyboard would: "." is the provider's trigger
            view.AddText(ch)
            frame.lsp.char_typed(view, ord(ch))
            frame.lsp.caret_moved(view)
        if pump(lambda: labels() == ["id", "name"], timeout=5) or time.monotonic() > deadline:
            break
        feats.completion_cancel()
    assert labels() == ["id", "name"], labels()
    feats.completion_accept()
    assert view.GetLine(0).startswith("select i.id from items i")


def test_the_results_toggle_and_running_expands(frame: Any, tmp_path: Path) -> None:
    view = focused(frame, open_sql(frame, tmp_path / "r.sql", "select 5"))
    tab = tab_of(view)
    page = view.page
    sp = page.splitter
    assert pump(lambda: sp.IsSplit(), timeout=TIMEOUT)
    assert pump(lambda: "sql_client.sql" in page.toolbars.panels, timeout=TIMEOUT)
    toggle = page.toolbars.panels["sql_client.sql"].controls["results"][1]
    assert pump(lambda: toggle.GetValue(), timeout=TIMEOUT)  # pressed: the panel is open
    assert frame.run_command("sql.toggle_results")
    assert pump(lambda: not sp.IsSplit() and not toggle.GetValue(), timeout=TIMEOUT)
    assert frame.run_command("sql.toggle_results")
    assert pump(lambda: sp.IsSplit() and toggle.GetValue(), timeout=TIMEOUT)
    # the editor's own key collapses it: the toggle follows (layout_changed)
    assert frame.run_command("view.toggle_preview_panel")
    assert pump(lambda: not sp.IsSplit() and not toggle.GetValue(), timeout=TIMEOUT)
    # running a statement expands it
    run_and_wait(frame, tab)
    assert pump(lambda: sp.IsSplit() and toggle.GetValue(), timeout=TIMEOUT)
    assert tab.model.results[0]["rows"] == [["5"]]


def test_tree_commands_copy_name_and_select_rows(frame: Any, tmp_path: Path) -> None:
    file_view = focused(frame, open_sql(frame, tmp_path / "s.sql", "select 1"))
    tab_of(file_view)
    tree = client().schema_tree.view
    assert frame.run_command("plugins.toggle_pane", {"pane": tree.id})
    panel = tree.panel_in(frame)
    assert pump(lambda: panel.shown_ids() == ["local"], timeout=TIMEOUT)
    panel.tree.Expand(panel.item_of("local"))
    assert pump(lambda: "local/main/:tables" in panel.shown_ids("local"), timeout=TIMEOUT)
    panel.tree.Expand(panel.item_of("local/main/:tables"))
    table = "local/main/:tables/items"
    assert pump(lambda: panel.shown_ids("local/main/:tables") == [table], timeout=TIMEOUT)
    panel.tree.SelectItem(panel.item_of(table))
    assert pump(lambda: tree.selection is not None and tree.selection.id == table)
    # Copy Name: the editor's clipboard
    assert frame.run_command("sql.copy_name")
    assert client().ctx.clipboard.get_text() == "items"
    # Select First 100 Rows: a new console runs it; again from the file tab: the console
    # comes back to the front (View.activate) and runs it once more
    assert frame.run_command("sql.select_rows")
    assert pump(lambda: frame.active_view() is not file_view, timeout=TIMEOUT)
    console = frame.active_view()
    assert console.buffer.path is None
    ctab = tab_of(console)
    assert pump(lambda: not ctab.running and ctab.model.results, timeout=TIMEOUT)
    assert len(ctab.model.results[0]["rows"]) == 100
    focused(frame, file_view)
    assert frame.run_command("sql.select_rows")
    assert pump(lambda: frame.active_view() is console, timeout=TIMEOUT)
    assert console.GetText().count("SELECT * FROM items LIMIT 100;") == 2
    assert pump(lambda: not ctab.running, timeout=TIMEOUT)
