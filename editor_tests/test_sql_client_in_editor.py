"""The SQL client inside the real editor (plugin API 1.2): its environment is created with
the editor's uv, a ``.sql`` file runs against SQLite through the backend process, the
results panel and the toolbar, an error marked in the editor, cancel, and a console that
keeps its connection in the session.

Run from an editor checkout with API 1.2 (editor 0.4.0, its ``api12`` branch before that);
older editors skip it. The plugin's environment is installed from PyPI with the editor's
uv (``uv`` on PATH on CI), which takes a while the first time."""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import pump
from untitled3000 import api

pytestmark = pytest.mark.skipif(
    not hasattr(api.PluginContext, "tab_toolbar"),
    reason="sql_client needs plugin API 1.2 (editor 0.4.0)",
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
