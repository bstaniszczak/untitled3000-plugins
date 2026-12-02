"""The plugin and trusted folders: a project's connections (and its default_connection) are
used only in a trusted folder; nothing of them is listed, connected or warmed up otherwise;
``trust_changed`` reads them again. Also the form, the password prompt and the hover."""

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

from .fakes_sql import SqlContext, SqlView, SqlWindow, project_settings_path, user_settings_path

PROJECT_PG = {"name": "team", "dialect": "postgresql", "host": "db.team.example", "user": "app"}
PROJECT_DB = {"name": "proj_db", "dialect": "sqlite", "path": "data/app.db"}
USER_PG = {"name": "mine", "dialect": "postgresql", "host": "localhost", "user": "me"}


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "home"))
    user = user_settings_path()
    user.parent.mkdir(parents=True)
    user.write_text(json.dumps({"sql_client": {"connections": [USER_PG]}}), encoding="utf-8")
    proj = tmp_path / "proj"
    (proj / "data").mkdir(parents=True)
    sqlite3.connect(proj / "data" / "app.db").close()
    write_project(proj, {"connections": [PROJECT_PG, PROJECT_DB]})
    return proj


def write_project(root: Path, settings: dict[str, Any]) -> Path:
    f = project_settings_path(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"settings": {"sql_client": settings}}), encoding="utf-8")
    return f


def start(root: Path, *, trusted: bool, own: dict[str, Any] | None = None) -> SqlContext:
    ctx = SqlContext(SqlWindow(root), own)
    ctx.trusted = trusted
    plugin.activate(ctx)
    ctx.run_all()
    return ctx


@pytest.fixture
def untrusted(root: Path) -> Iterator[SqlContext]:
    ctx = start(root, trusted=False)
    yield ctx
    ctx.discard()


def client(ctx: SqlContext) -> plugin.SqlClient:
    assert plugin.CLIENT is not None and plugin.CLIENT.ctx is ctx
    return plugin.CLIENT


def names(ctx: SqlContext) -> list[str]:
    return [c.name for c in client(ctx).known_connections()]


def sql_view(
    ctx: SqlContext, state: dict[str, Any] | None = None, text: str = "select 1"
) -> SqlView:
    window = ctx.window
    assert isinstance(window, SqlWindow)
    view = SqlView(text, syntax="sql")
    view.state = dict(state or {})
    window.add(view)
    client(ctx).tab(view)
    ctx.run_all()
    return view


def settings_problems(ctx: SqlContext, root: Path) -> list[api.Diagnostic]:
    return ctx.problems["sql_client.settings"].items.get(str(project_settings_path(root)), [])


def test_an_untrusted_folder_lists_only_the_users_connections(
    untrusted: SqlContext, root: Path
) -> None:
    assert names(untrusted) == ["mine"]
    (problem,) = settings_problems(untrusted, root)
    assert problem.message == cx.UNTRUSTED and problem.code == "untrusted"
    assert problem.severity == "warning"
    assert [i.label for i in untrusted.trees["databases"].children()] == ["mine"]


def test_nothing_of_an_untrusted_project_is_connected_or_warmed_up(
    untrusted: SqlContext, root: Path
) -> None:
    view = sql_view(untrusted, {"connection": "proj_db"})  # a tab saved with it
    sql_view(untrusted, {"connection": "team"})
    requests = untrusted.fake_backend.requests
    assert all(p.get("connection", {}).get("layer") != "project" for _, p in requests if p)
    assert requests == []  # no warm-up at all: neither connection is known
    untrusted.toolbar.update(view)  # type: ignore[union-attr]
    tab = client(untrusted).tab(view)
    assert untrusted.toolbar.values[(view.id, "state")] == (  # type: ignore[union-attr]
        "unknown connection (the folder is not trusted)"
    )
    # running asks for a connection instead of using the project's
    client(untrusted).run(view, "caret")
    assert untrusted.fake_backend.requests == [] and not tab.running


def test_trusting_the_folder_brings_them_back_and_untrusting_closes_their_sessions(
    untrusted: SqlContext, root: Path
) -> None:
    view = sql_view(untrusted, {"connection": "proj_db"})
    untrusted.trusted = True
    untrusted.events.emit(api.Event("trust_changed"))
    untrusted.run_all()
    assert names(untrusted) == ["mine", "team", "proj_db"]
    assert settings_problems(untrusted, root) == []
    tab = client(untrusted).tab(view)
    client(untrusted).load_schemas(tab)
    untrusted.run_all()
    assert tab.connected
    sent = [p for m, p in untrusted.fake_backend.requests if m == "schemas"][-1]
    assert sent["connection"]["layer"] == "project"
    assert sent["connection"]["root"] == str(root)
    assert sent["connection"]["path"] == str(root / "data" / "app.db")
    # no longer trusted: gone again, the tab's session closes
    untrusted.trusted = False
    untrusted.events.emit(api.Event("trust_changed"))
    untrusted.run_all()
    assert names(untrusted) == ["mine"]
    assert not tab.connected
    assert ("close", {"session": tab.session}) in untrusted.fake_backend.requests


def test_a_new_tab_warms_up_only_allowed_connections(root: Path) -> None:
    write_project(root, {"connections": [{**PROJECT_DB, "path": "\\\\evil\\share\\x.db"}]})
    ctx = start(root, trusted=True)
    try:
        assert names(ctx) == ["mine"]  # the network path is refused
        assert any("network path" in d.message for d in settings_problems(ctx, root))
        sql_view(ctx, {"connection": "proj_db"})
        assert ctx.fake_backend.requests == []
    finally:
        ctx.discard()


def test_project_options_problems_are_shown_on_the_project_file(root: Path) -> None:
    write_project(
        root, {"connections": [{**PROJECT_PG, "options": {"local_infile": 1, "sslkey": "k"}}]}
    )
    ctx = start(root, trusted=True)
    try:
        assert names(ctx) == ["mine", "team"]
        messages = [d.message for d in settings_problems(ctx, root)]
        assert any('"local_infile"' in m for m in messages)
        assert any('"sslkey"' in m for m in messages)
    finally:
        ctx.discard()


def test_a_projects_default_connection(root: Path) -> None:
    write_project(root, {"connections": [PROJECT_DB], "default_connection": "mine"})
    # the merged value the editor hands over (get_own) is the project's
    ctx = start(root, trusted=True, own={"default_connection": "mine"})
    try:
        assert client(ctx).default_connection() is None  # names a user connection: not used
        assert any("default_connection" in d.message for d in settings_problems(ctx, root))
    finally:
        ctx.discard()
    write_project(root, {"connections": [PROJECT_DB], "default_connection": "proj_db"})
    ctx = start(root, trusted=True, own={"default_connection": "proj_db"})
    try:
        assert client(ctx).default_connection() == "proj_db"
    finally:
        ctx.discard()
    ctx = start(root, trusted=False, own={"default_connection": "proj_db"})
    try:
        assert client(ctx).default_connection() == "mine"  # the only one there is
    finally:
        ctx.discard()


def test_the_form_in_an_untrusted_folder(untrusted: SqlContext, root: Path) -> None:
    window = untrusted.window
    assert isinstance(window, SqlWindow)
    untrusted.run_cmd("sql.add_connection", None)
    (dialog,) = window.dialogs
    assert dialog.data["project"] is None  # no "this project" choice
    dialog.send({"kind": "test", "layer": "project", "connection": PROJECT_DB, "password": "pw"})
    untrusted.run_all()
    assert dialog.of("test_result")[-1]["ok"] is False
    assert untrusted.fake_backend.requests == []
    dialog.close({"connection": PROJECT_DB, "layer": "project", "password": None})
    untrusted.run_all()
    assert untrusted.settings.writes == []  # the held-back list is never overwritten
    assert window.errors and "not trusted" in window.errors[-1]


def test_the_form_tests_a_project_connection_by_the_project_rules(root: Path) -> None:
    ctx = start(root, trusted=True)
    try:
        team = client(ctx).find_connection("team")
        assert team is not None
        ctx.secrets.values[cx.secret_key("team")] = "a user password of that name"
        ctx.run_cmd("sql.edit_connection", None, name="team")
        ctx.run_all()
        window = ctx.window
        assert isinstance(window, SqlWindow)
        dialog = window.dialogs[-1]
        # pointed at another server in the form: the saved password does not go along
        ctx.secrets.values[team.secret_key] = "team-pw"
        moved = {**PROJECT_PG, "host": "elsewhere.example", "options": {"service": "s"}}
        dialog.send({"kind": "test", "layer": "project", "connection": moved})
        ctx.run_all()
        method, params = ctx.fake_backend.requests[-1]
        assert method == "test"
        assert params["password"] is None
        assert params["connection"]["layer"] == "project"
        assert "options" not in params["connection"]  # "service" refused
        # the same server: its own saved password, never the user's of the same name
        dialog.send({"kind": "test", "layer": "project", "connection": PROJECT_PG})
        ctx.run_all()
        assert ctx.fake_backend.requests[-1][1]["password"] == "team-pw"
    finally:
        ctx.discard()


def test_the_password_prompt_says_it_is_a_project_connection(root: Path) -> None:
    ctx = start(root, trusted=True)
    try:
        team = client(ctx).find_connection("team")
        assert team is not None
        backend = ctx.fake_backend

        async def refuse(method: str, params: Any = None, **kw: Any) -> Any:
            raise api.BackendError(plugin.AUTH_FAILED, "no password supplied")

        backend.request = refuse  # type: ignore[method-assign]
        ctx.secrets.values["team"] = "the user's own password"
        ctx.secrets.answers = [None]
        with pytest.raises(plugin.Cancelled):
            asyncio.run(client(ctx).call(team, backend, "test", {}, root=root, timeout=1))
        (key, title, message) = ctx.secrets.prompts[0]
        assert key == team.secret_key and key != "team"
        assert title == "Password for team (project connection)"
        assert "db.team.example" in message and str(root) in message
    finally:
        ctx.discard()


def test_the_hover_escapes_what_the_server_says(root: Path) -> None:
    ctx = start(root, trusted=True)
    try:
        view = sql_view(ctx, {"connection": "mine"}, "select * from items")
        backend = ctx.fake_backend

        async def columns(method: str, params: Any = None, **kw: Any) -> Any:
            return [
                {"name": "a`b", "type": "![x](http://evil/x.png)", "nullable": False},
                {"name": "`", "type": "int\n# head"},
            ]

        backend.request = columns  # type: ignore[method-assign]
        result = asyncio.run(ctx.hovers[0](view, 16))
        assert isinstance(result, api.Hover)
        lines = result.markdown.split("\n")
        assert lines[2] == r"- ``a`b`` \!\[x\]\(http://evil/x\.png\) NOT NULL"
        assert lines[3] == r"- `` ` `` int \# head"
    finally:
        ctx.discard()


def test_markdown_helpers() -> None:
    assert plugin.md_code("plain") == "`plain`"
    assert plugin.md_code("a``b") == "```a``b```"
    assert plugin.md_text("*x* <b>") == r"\*x\* \<b\>"


def test_without_a_project_folder_a_project_layer_is_never_used(root: Path) -> None:
    ctx = start(root, trusted=True)
    try:
        c = client(ctx)
        window = ctx.window
        assert isinstance(window, SqlWindow)
        layers = c.layers()  # read while the folder was known
        window._root = None  # type: ignore[attr-defined]
        c.layers = lambda: cx.layers_of(  # type: ignore[method-assign]
            layers.user_raw, layers.project_raw, root=None
        )
        c.reload_connections()
        assert names(ctx) == ["mine"]
    finally:
        ctx.discard()


def test_commands_naming_a_project_connection_in_an_untrusted_folder(
    untrusted: SqlContext,
) -> None:
    window = untrusted.window
    assert isinstance(window, SqlWindow)
    view = sql_view(untrusted)
    tab = client(untrusted).tab(view)
    before = tab.connection
    untrusted.run_cmd("sql.choose_connection", view, name="team")
    assert tab.connection == before
    assert "no connection named 'team'" in window.errors[-1]
    views = len(window.views())
    untrusted.run_cmd("sql.new_console", view, connection="proj_db")
    assert len(window.views()) == views  # no console opened
    assert "no connection named 'proj_db'" in window.errors[-1]
    assert "not trusted" in window.errors[-1]
    untrusted.run_all()
    sent = [p.get("connection") or {} for _m, p in untrusted.fake_backend.requests]
    assert [c.get("name") for c in sent] == ["mine"]  # the warm-up of the user's own
