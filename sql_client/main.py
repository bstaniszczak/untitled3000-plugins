"""SQL Client: run SQL against PostgreSQL, MySQL / MariaDB and SQLite from ``.sql`` files and
SQL consoles (plugin API 1.2).

This part runs inside the editor and imports only the standard library and
``untitled3000.api``. Every database call goes to the plugin's **backend**
(``backend/server.py``, its own process in the plugin's environment), so a driver that
hangs never freezes the editor; a statement that does not stop when cancelled ends with the
backend process.

* the results panel below the editor of SQL tabs — a preview provider (bottom, always
  shown): a tab per result set, a Messages tab, paging, CSV export (``web/results.html``);
* a tab toolbar: connection, database / schema, read-only flag, Run / Cancel;
* commands ``sql.*``; the connection form (``web/connection.html``), the confirmation of
  risky statements (``web/confirm.html``); CSV exports go where the system's Save dialog
  says;
* passwords in the editor's secrets, one per connection name.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from untitled3000 import api
from untitled3000.api.backend import BACKEND_CRASHED, BACKEND_STOPPED, REQUEST_CANCELLED

from . import connections as cx
from .positions import error_spot
from .results import ResultsModel, duration, outcome_text, summary
from .schema_tree import SchemaTree

NAME = "sql_client"
SYNTAX = "sql"
PROVIDER = "results"
TOOLBAR = "sql"
ERROR_KEY = "sql_error"
SETTINGS_PROBLEMS = f"{NAME}.settings"  # the diagnostics on a project's project.json
RUNNING_KEY = f"{NAME}.running"
RESULTS_KEY = "results"  # in a tab's state: the default layout was applied
NO_CONNECTION = "(no connection)"
ADD_CONNECTION = "Add connection…"
NO_SCHEMA = "(default)"
CANCEL_GRACE_S = 5.0
PLAN_TIMEOUT_S = 30.0
META_TIMEOUT_S = 20.0
TEST_TIMEOUT_S = 25.0
COMPLETE_TIMEOUT_S = 2.0
COMPLETE_WINDOW = 100_000  # characters around the caret sent for completion in a big file

# the backend's own error codes (backend/server.py)
AUTH_FAILED = 1001
CONNECT_FAILED = 1002
NOT_CONNECTED = 1003
CANCELLED = 1007


class Cancelled(Exception):
    """The user cancelled a password prompt."""


@dataclass
class Tab:
    """What the plugin knows about one SQL tab."""

    view: api.View
    connection: str | None = None
    schema: str | None = None  # the user's choice (kept with the tab)
    current_schema: str | None = None  # the server's default
    schemas: list[str] = field(default_factory=list)
    running: bool = False
    phase: str = ""  # while running: "plan", "confirm" or "execute"
    token: int = 0
    connected: bool = False
    server: str = ""
    model: ResultsModel = field(default_factory=ResultsModel)
    page: ResultsPage | None = None
    backend: api.Backend | None = None
    run_text: str = ""
    run_started: float = 0.0

    @property
    def session(self) -> str:
        return str(self.view.id)


class ResultsPage(api.PreviewSession):
    """The results panel of one tab (the preview provider's session)."""

    def __init__(self, client: SqlClient, view: api.View, surface: api.WebSurface) -> None:
        self.client = client
        self.view = view
        self.surface = surface
        self.tab = client.tab(view)
        self.tab.page = self
        surface.on_message(self.from_page)
        surface.post(self.tab.model.replay(page_size=client.page_size()))

    def post(self, message: dict[str, Any]) -> None:
        self.surface.post(message)

    def from_page(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        if kind == "page":
            self.client.fetch_page(self.tab, int(msg.get("id", 0)), int(msg.get("offset", 0)))
        elif kind == "export":
            self.client.export(
                self.tab,
                int(msg.get("id", 0)),
                "page" if msg.get("scope") == "page" else "all",
                int(msg.get("offset", 0)),
            )
        elif kind == "clear_messages":
            self.post(self.tab.model.clear_messages())
        elif kind == "cancel":
            self.client.cancel(self.tab)

    def layout_changed(self, state: api.PreviewLayoutState) -> None:
        """Collapsed / expanded (by the user or the plugin): the toolbar's *Results*
        toggle shows it."""
        if self.client.toolbar is not None and self.view.is_alive:
            self.client.toolbar.update(self.view)

    def dispose(self) -> None:
        if self.tab.page is self:
            self.tab.page = None
        if not self.view.is_alive:
            self.client.forget(self.tab)


class SqlClient:
    def __init__(self, ctx: api.PluginContext) -> None:
        self.ctx = ctx
        self.tabs: dict[int, Tab] = {}
        self.connections: dict[str, list[cx.Connection]] = {}  # by project folder
        self.problems: list[str] = []
        self.toolbar: api.TabToolbar | None = None
        self.results: api.PreviewProvider | None = None
        self.problems_of: api.DiagnosticCollection | None = None
        self.settings_problems: api.DiagnosticCollection | None = None
        self._watched: set[int] = set()
        self._warmed: set[tuple[int, str]] = set()  # (backend, connection) already warmed up
        self.schema_tree = SchemaTree(self)

    # == setup ===================================================================================
    def activate(self) -> None:
        ctx = self.ctx
        commands: dict[str, Callable[..., None]] = {
            "sql.run_statement": self.cmd_run_statement,
            "sql.run_file": self.cmd_run_file,
            "sql.cancel": self.cmd_cancel,
            "sql.new_console": self.cmd_new_console,
            "sql.add_connection": self.cmd_add_connection,
            "sql.edit_connection": self.cmd_edit_connection,
            "sql.choose_connection": self.cmd_choose_connection,
            "sql.toggle_results": self.cmd_toggle_results,
            "sql.refresh_databases": self.schema_tree.cmd_refresh,
            "sql.select_rows": self.schema_tree.cmd_select_rows,
            "sql.open_console": self.schema_tree.cmd_open_console,
            "sql.copy_name": self.schema_tree.cmd_copy_name,
            "sql.insert_name": self.schema_tree.cmd_insert_name,
            "sql.show_ddl": self.schema_tree.cmd_show_ddl,
        }
        for cid, fn in commands.items():
            ctx.commands.register(cid, fn)
        self.results = ctx.preview_provider(
            PROVIDER,
            title="Results",
            entry="web/results.html",
            syntaxes=[SYNTAX],
            placement="bottom",
            mode="always",
            factory=lambda view, surface: ResultsPage(self, view, surface),
        )
        self.toolbar = ctx.tab_toolbar(
            TOOLBAR,
            syntaxes=[SYNTAX],
            items=[
                api.ToolbarChoice(
                    "conn",
                    choices=self.connection_choices,
                    on_change=self.on_connection_picked,
                    tooltip="Connection (sql_client.connections)",
                ),
                api.ToolbarChoice(
                    "schema",
                    choices=self.schema_choices,
                    on_change=self.on_schema_picked,
                    tooltip="Database / schema",
                ),
                api.ToolbarLabel("ro", ""),
                api.ToolbarButton(
                    "run",
                    "Run",
                    command="sql.run_statement",
                    icon="web/run.svg",
                    tooltip="Run the statement at the caret or the selection (Ctrl+Enter)",
                    when=f"!{RUNNING_KEY}",
                ),
                api.ToolbarButton(
                    "cancel",
                    "Cancel",
                    command="sql.cancel",
                    icon="web/cancel.svg",
                    tooltip="Cancel the running statement",
                    when=RUNNING_KEY,
                ),
                api.ToolbarLabel("state", ""),
                api.ToolbarToggle(
                    "results",
                    "Results",
                    command="sql.toggle_results",
                    checked=self.results_open,
                    tooltip="Show / hide the results panel (SQL: Toggle Results)",
                ),
            ],
        )
        ctx.hover_provider(self.hover, syntaxes=[SYNTAX], timeout=2.0)
        ctx.completion_provider(
            self.complete, syntaxes=[SYNTAX], trigger_characters=["."], timeout=COMPLETE_TIMEOUT_S
        )
        self.schema_tree.create(ctx)
        self.problems_of = ctx.diagnostics(NAME)
        self.settings_problems = ctx.diagnostics(SETTINGS_PROBLEMS)
        ctx.events.on("settings_changed", self.on_settings_changed)
        ctx.events.on("view_activated", self.on_view_activated)
        ctx.events.on("file_opened", self.on_view_activated)
        ctx.events.on("trust_changed", self.on_trust_changed)
        self.reload_connections()
        window = ctx.window
        view = window.active_view() if window is not None else None
        if view is not None:
            self.tab(view)

    # == settings and connections ===============================================================
    def setting(self, key: str, default: Any) -> Any:
        value = self.ctx.settings.get_own(key, default)
        return default if value is None else value

    def results_default(self) -> str:
        """``sql_client.results_panel``: ``"shown"`` or ``"collapsed"`` for new tabs."""
        value = str(self.setting("results_panel", "shown") or "shown").strip().lower()
        return value if value in ("shown", "collapsed") else "shown"

    def page_size(self) -> int:
        try:
            return min(max(int(self.setting("page_size", 500)), 10), 10_000)
        except (TypeError, ValueError):
            return 500

    def max_rows(self) -> int:
        try:
            return min(max(int(self.setting("max_rows", 100_000)), 100), 10_000_000)
        except (TypeError, ValueError):
            return 100_000

    def project_root(self) -> Path | None:
        window = self.ctx.window
        return window.project_root if window is not None else None

    def _key(self, root: Path | None = None) -> str:
        root = self.project_root() if root is None else root
        return str(root) if root is not None else ""

    def known_connections(self) -> list[cx.Connection]:
        return self.connections.get(self._key(), [])

    def connections_loaded(self) -> bool:
        return self._key() in self.connections

    def project_key(self) -> str:
        """The active window's project (``""``: none) — whose connections are known."""
        return self._key()

    def find_connection(self, name: str | None) -> cx.Connection | None:
        return next((c for c in self.known_connections() if c.name == name), None)

    def is_trusted(self, root: Path | None = None) -> bool:
        """The project folder ``root`` (None: the active one) is trusted — only then are its
        connections used. No project: True (there is no project file). An editor that
        cannot say: False."""
        root = self.project_root() if root is None else root
        if root is None:
            return True
        try:
            return bool(self.ctx.is_trusted(root))
        except Exception:
            return False

    def layers(self) -> cx.Layers:
        """The connections of the user settings and the active project, layer by layer."""
        s = self.ctx.settings.inspect(cx.KEY)
        return cx.layers_of(
            s.user,
            s.project,
            has_user=s.has_user,
            has_project=s.has_project,
            root=self.project_root(),
        )

    def reload_connections(self, then: Callable[[], None] | None = None) -> None:
        """Read the connections of the active project again: the user's, and the project's
        when the folder is trusted (:func:`connections.effective`). Problems go to the log
        and the status bar; the project's also to the Problems pane (on its project.json)."""
        root = self.project_root()
        layers = self.layers()
        # no project folder: a project layer cannot be checked — never trusted
        trusted = root is not None and self.is_trusted(root)
        conns, project_extra = cx.effective(layers, trusted=trusted)
        self.connections[self._key(root)] = conns
        # an untrusted folder: one notice, not the details of what is not used anyway
        project_problems = [*layers.project_problems, *project_extra] if trusted else project_extra
        default_problem = self.project_default_problem(trusted)
        if default_problem is not None:
            project_problems.append(default_problem)
        user_problems = [p for p in layers.problems if p not in layers.project_problems]
        problems = [*user_problems, *project_problems]
        if problems and problems != self.problems:
            for p in problems:
                self.ctx.log.warning(p)
            window = self.ctx.window
            if window is not None:
                window.status_message(f"SQL: {problems[0]}", 8.0)
        self.problems = problems
        self.show_settings_problems(root, project_problems)
        for tab in self.tabs.values():  # tabs opened before the connections were known
            if tab.connection is None:
                tab.connection = self.default_connection()
                self.warm_up(tab)
        self.refresh_all()
        self.schema_tree.refresh()
        if then is not None:
            then()

    def show_settings_problems(self, root: Path | None, problems: list[str]) -> None:
        """The project's connection problems in the Problems pane, on its project.json."""
        if root is None or self.settings_problems is None:
            return
        target = root / ".untitled" / "project.json"
        items = [
            api.Diagnostic(p, "warning", line=0, code="untrusted" if p == cx.UNTRUSTED else None)
            for p in problems
        ]
        try:
            self.settings_problems.set(target, items)
        except (TypeError, ValueError, RuntimeError) as e:
            self.ctx.log.warning(f"cannot show the connection problems: {e}")

    def project_default_problem(self, trusted: bool) -> str | None:
        """A project's ``default_connection`` that names a user connection — it is not used
        (:meth:`default_setting`)."""
        s = self.ctx.settings.inspect("default_connection")
        value = s.project if s.has_project else None
        if not trusted or not isinstance(value, str) or not value.strip():
            return None
        conn = self.find_connection(value.strip())
        if conn is None or conn.from_project:
            return None
        return (
            f"project settings: default_connection {value.strip()!r} is not used — it names "
            "one of your own connections; a project may pick only one of its own"
        )

    def on_settings_changed(self, event: api.Event) -> None:
        if any(k == NAME or k.startswith(f"{NAME}.") for k in event.keys):
            self.reload_connections()

    def on_trust_changed(self, event: api.Event) -> None:
        """A folder was trusted or no longer is: every project's connections are read
        again; a tab whose connection is gone closes its database session."""
        self.connections.clear()
        self._warmed.clear()
        self.reload_connections()
        known = {c.name for c in self.known_connections()}
        for tab in list(self.tabs.values()):
            if not tab.view.is_alive or tab.connection in known or tab.backend is None:
                continue
            if self._key(tab.view.project_root) != self.project_key():
                continue  # another project's tab: checked when its project is active
            tab.connected, tab.server, tab.schemas = False, "", []
            self.ctx.run_async(
                self._quiet(tab.backend.request("close", {"session": tab.session}, timeout=10))
            )
            self.refresh(tab)

    def on_view_activated(self, event: api.Event) -> None:
        self.gc()
        if self._key() not in self.connections:
            self.reload_connections()
        elif self.schema_tree.shown_for not in (None, self.project_key()):
            self.schema_tree.refresh()  # another project: its connections
        view = event.view
        if view is not None and view.syntax == SYNTAX:
            self.tab(view)

    # == tabs ====================================================================================
    def tab(self, view: api.View) -> Tab:
        tab = self.tabs.get(view.id)
        if tab is None:
            tab = self.tabs[view.id] = Tab(view)
            state = view.get_state()
            tab.connection = state.get("connection") or None
            tab.schema = state.get("schema") or None
            if tab.connection is None:
                tab.connection = self.default_connection()
            self.apply_results_default(view, state)
            self.refresh(tab)
            self.warm_up(tab)
        return tab

    def apply_results_default(self, view: api.View, state: dict[str, Any]) -> None:
        """A tab seen for the first time starts with the results panel as
        ``sql_client.results_panel`` says; the tab remembers that it did (its layout is the
        user's afterwards, also after a restart)."""
        if self.results is None or state.get(RESULTS_KEY) or view.syntax != SYNTAX:
            return
        if self.results_default() != "collapsed":
            return
        if self.results.hide(view):
            view.set_state({**view.get_state(), RESULTS_KEY: "collapsed"})

    def results_open(self, view: api.View) -> bool:
        """The tab shows its results panel (the toolbar's *Results* toggle)."""
        state = self.results.state(view) if self.results is not None else None
        return state is not None and state.preview_visible

    def cmd_toggle_results(self, c: api.CommandContext) -> None:
        """Show or hide the results panel of this SQL tab."""
        view = self.view_of(c)
        if view is None or self.results is None:
            return
        if self.results.state(view) is None:
            if c.window is not None:
                c.window.status_message("SQL: this tab has no results panel")
            return
        if self.results_open(view):
            self.results.hide(view)
        else:
            self.results.show(view)
        if self.toolbar is not None:
            self.toolbar.update(view)

    def default_setting(self) -> str:
        """``sql_client.default_connection`` — a project's value only when the folder is
        trusted and it names one of the project's own connections (else the user's)."""
        value = self.setting("default_connection", "")
        value = value.strip() if isinstance(value, str) else ""
        s = self.ctx.settings.inspect("default_connection")
        if value and s.has_project and isinstance(s.project, str) and s.project.strip() == value:
            conn = self.find_connection(value)
            root = self.project_root()
            trusted = root is not None and self.is_trusted(root)
            if not (trusted and conn is not None and conn.from_project):
                user = s.user if s.has_user else ""
                return user.strip() if isinstance(user, str) else ""
        return value

    def default_connection(self) -> str | None:
        """``sql_client.default_connection`` (:meth:`default_setting`), else the only
        connection there is."""
        default = self.default_setting()
        known = self.known_connections()
        if default and any(c.name == default for c in known):
            return default
        return known[0].name if len(known) == 1 else None

    def forget(self, tab: Tab) -> None:
        """A closed tab: its database session goes."""
        if self.tabs.get(tab.view.id) is tab:
            del self.tabs[tab.view.id]
        if tab.backend is not None:
            self.ctx.run_async(
                self._quiet(tab.backend.request("close", {"session": tab.session}, timeout=10))
            )

    @staticmethod
    async def _quiet(coro: Coroutine[Any, Any, Any]) -> None:
        with contextlib.suppress(Exception):
            await coro

    def gc(self) -> None:
        for tab in [t for t in self.tabs.values() if not t.view.is_alive]:
            self.forget(tab)

    def remember(self, tab: Tab) -> None:
        state = tab.view.get_state()
        state.update(connection=tab.connection or "", schema=tab.schema or "")
        if not state["connection"]:
            state.pop("connection")
        if not state["schema"]:
            state.pop("schema")
        tab.view.set_state(state)

    def set_connection(self, tab: Tab, name: str | None) -> None:
        if name == tab.connection:
            return
        tab.connection, tab.schema, tab.current_schema, tab.schemas = name, None, None, []
        tab.connected, tab.server = False, ""
        self.remember(tab)
        self.refresh(tab)
        if name is not None:
            self.load_schemas(tab)

    # -- toolbar --------------------------------------------------------------------------------
    def connection_choices(self, view: api.View) -> list[str]:
        tab = self.tab(view)
        names = [c.name for c in self.known_connections()]
        if tab.connection and tab.connection not in names:
            names.insert(0, tab.connection)
        head = [] if tab.connection else [NO_CONNECTION]
        return [*head, *names, ADD_CONNECTION]

    def on_connection_picked(self, view: api.View, value: str) -> None:
        tab = self.tab(view)
        if value == ADD_CONNECTION:
            self.refresh(tab)  # the choice shows the tab's connection again
            self.open_form(None, tab)
            return
        if value == NO_CONNECTION:
            return
        self.set_connection(tab, value)

    def schema_choices(self, view: api.View) -> list[str]:
        tab = self.tab(view)
        out = list(tab.schemas)
        shown = tab.schema or tab.current_schema
        if shown and shown not in out:
            out.insert(0, shown)
        return out or [NO_SCHEMA]

    def on_schema_picked(self, view: api.View, value: str) -> None:
        tab = self.tab(view)
        if value in (NO_SCHEMA, tab.schema):
            return
        tab.schema = value
        self.remember(tab)
        self.load_schemas(tab, quiet=True)

    def refresh(self, tab: Tab) -> None:
        bar = self.toolbar
        if bar is None or not tab.view.is_alive or tab.view.syntax != SYNTAX:
            return
        conn = self.find_connection(tab.connection)
        bar.update(tab.view)
        bar.set_value(tab.view, "conn", tab.connection or NO_CONNECTION)
        bar.set_value(tab.view, "schema", tab.schema or tab.current_schema or NO_SCHEMA)
        bar.set_value(tab.view, "ro", "read-only" if conn is not None and conn.read_only else "")
        if tab.running:
            state = "running…"
        elif tab.connection and conn is None:
            trusted = self.is_trusted()
            state = "unknown connection" + ("" if trusted else " (the folder is not trusted)")
        elif tab.connected:
            state = tab.server or "connected"
        else:
            state = ""
        bar.set_value(tab.view, "state", state)

    def refresh_all(self) -> None:
        for tab in list(self.tabs.values()):
            if tab.view.is_alive:
                self.refresh(tab)

    # == backend =================================================================================
    def shared_backend(self) -> api.Backend:
        """The plugin's backend process (the tabs' sessions and the schema cache)."""
        b = self.ctx.backend("main")
        if id(b) not in self._watched:
            self._watched.add(id(b))
            b.on_state(lambda state, b=b: self.on_backend_state(b, state))
        return b

    def backend(self, tab: Tab) -> api.Backend:
        if tab.backend is None:
            tab.backend = self.shared_backend()
        return tab.backend

    def warm_up(self, tab: Tab) -> None:
        """Start the backend (it starts lazily) and let it connect the connection's schema
        cache before the first completion asks: that cold start takes longer than the
        completion provider's timeout, so the first list used to be dropped. One quiet
        background ``complete`` per backend start and connection; it needs no password
        (a server connection nobody has connected yet answers at once)."""
        conn = self.find_connection(tab.connection)
        if conn is None or tab.view.syntax != SYNTAX:
            return
        backend = self.shared_backend()
        key = (id(backend), conn.name)
        if key in self._warmed:
            return
        self._warmed.add(key)
        text = "select * from "  # a table name is expected there: the catalog is read
        params = {
            "connection": conn.to_backend(self.project_root()),
            "schema": tab.schema,
            "text": text,
            "caret": len(text),
        }

        async def ask() -> None:
            with contextlib.suppress(Exception):
                await backend.request("complete", params, timeout=30)

        self.ctx.run_async(ask())

    def on_backend_state(self, backend: api.Backend, state: str) -> None:
        if state in ("stopped", "crashed"):
            self._warmed.clear()
            for tab in self.tabs.values():
                if tab.backend is backend:
                    tab.connected, tab.server = False, ""
                    self.refresh(tab)

    async def call(
        self,
        conn: cx.Connection,
        backend: api.Backend,
        method: str,
        params: dict[str, Any],
        *,
        root: Path | None,
        timeout: float | None,
        on_progress: Callable[[Any], None] | None = None,
        password: str | None = None,
    ) -> Any:
        """``backend.request`` with the connection and its password; asks for the
        password when the server refuses the one it got (or none). Runs on the editor's
        loop (no API calls here but the secrets and the backend)."""
        if password is None and conn.needs_password:
            password = await self.ctx.secrets.get(conn.secret_key)
        asked = False
        while True:
            try:
                return await backend.request(
                    method,
                    {**params, "connection": conn.to_backend(root), "password": password},
                    timeout=timeout,
                    on_progress=on_progress,
                )
            except api.BackendError as e:
                if e.code != AUTH_FAILED or not conn.needs_password or asked:
                    raise
                asked = True
                title, message = password_prompt(conn, e.message if password else None)
                password = await self.ctx.secrets.prompt(conn.secret_key, title, message=message)
                if password is None:
                    raise Cancelled("no password") from None

    def load_schemas(self, tab: Tab, *, quiet: bool = False) -> None:
        conn = self.find_connection(tab.connection)
        if conn is None:
            return
        backend = self.backend(tab)
        root = self.project_root()
        token = tab.token

        def done(result: Any) -> None:
            if not isinstance(result, dict):
                return
            tab.schemas = [str(s) for s in result.get("schemas", [])]
            current = result.get("current")
            tab.current_schema = str(current) if current else None
            tab.connected = True
            self.refresh(tab)

        def failed(e: BaseException) -> None:
            if token == tab.token and not quiet:
                self.note(tab, "error", f"{conn.name}: {self.describe_error(e)}")
            tab.connected = False
            self.refresh(tab)

        self.ctx.run_async(
            self.call(
                conn,
                backend,
                "schemas",
                {"session": tab.session, "schema": tab.schema},
                root=root,
                timeout=META_TIMEOUT_S,
            ),
            on_done=done,
            on_error=failed,
        )

    @staticmethod
    def describe_error(e: BaseException) -> str:
        if isinstance(e, Cancelled):
            return "cancelled (no password)"
        if isinstance(e, TimeoutError):
            return "the database did not answer in time"
        if isinstance(e, api.BackendError):
            if e.code == AUTH_FAILED:
                return f"authentication failed: {e.message}"
            if e.code == BACKEND_STOPPED:
                return "stopped (the SQL backend was restarted; its connections are closed)"
            if e.code == BACKEND_CRASHED:
                return f"the SQL backend crashed: {e.message}"
            if e.code == REQUEST_CANCELLED:
                return "cancelled"
            return e.message
        return str(e) or type(e).__name__

    # == messages and decorations ================================================================
    def note(self, tab: Tab, level: str, text: str) -> None:
        msg = tab.model.message(level, text)
        if tab.page is not None:
            tab.page.post(msg)
        window = self.ctx.window
        if level == "error" and window is not None and tab.page is None:
            window.show_error(f"SQL: {text}")

    def post(self, tab: Tab, msg: dict[str, Any] | None) -> None:
        if msg is not None and tab.page is not None:
            tab.page.post(msg)

    def show_panel(self, tab: Tab) -> None:
        """Expand the results panel when it is collapsed (a statement runs)."""
        if self.results is not None and tab.view.is_alive and not self.results_open(tab.view):
            self.results.show(tab.view)

    def mark_error(self, tab: Tab, out: dict[str, Any]) -> None:
        view = tab.view
        if not view.is_alive or view.text() != tab.run_text:
            return  # edited meanwhile: the offsets no longer fit
        start, end = out.get("start"), out.get("end")
        if not isinstance(start, int) or not isinstance(end, int):
            return
        spot = error_spot(
            tab.run_text,
            start,
            end,
            position=out.get("position") if isinstance(out.get("position"), int) else None,
            line=out.get("line") if isinstance(out.get("line"), int) else None,
        )
        message = str(out.get("message", ""))
        if self.problems_of is not None:  # squiggle, Problems pane, F8; follows edits
            code = out.get("sqlstate")
            self.problems_of.set(
                view,
                [
                    api.Diagnostic(
                        message or "SQL error",
                        "error",
                        region=api.Region(spot.start, spot.end),
                        code=str(code) if code else None,
                    )
                ],
            )
        view.annotate(ERROR_KEY, spot.line, f"SQL error: {message}")

    def clear_error(self, view: api.View) -> None:
        view.clear_decorations(ERROR_KEY)
        if self.problems_of is not None:
            self.problems_of.clear(view)

    # == running =================================================================================
    def view_of(self, c: api.CommandContext) -> api.View | None:
        view = c.view or (c.window.active_view() if c.window is not None else None)
        if view is None and c.window is not None:
            c.window.status_message("SQL: no tab")
        return view

    def cmd_run_statement(self, c: api.CommandContext) -> None:
        """Run the statement at the caret, or every statement of the selection."""
        view = self.view_of(c)
        if view is not None:
            sel = view.selections()[0] if view.selections() else api.Region(0, 0)
            self.run(view, "caret" if sel.empty else "selection")

    def cmd_run_file(self, c: api.CommandContext) -> None:
        """Run every statement of the file, one after another."""
        view = self.view_of(c)
        if view is not None:
            self.run(view, "file")

    def run(self, view: api.View, mode: str) -> None:
        self.gc()
        tab = self.tab(view)
        window = self.ctx.window
        if tab.running:
            if window is not None:
                window.status_message("SQL: a statement is running — cancel it first (Cancel)")
            return
        conn = self.find_connection(tab.connection)
        if conn is None:
            self.choose_connection(view, then=lambda: self.run(view, mode))
            return
        text = view.text()
        sel = view.selections()[0] if view.selections() else api.Region(0, 0)
        caret = sel.b
        tab.token += 1
        token = tab.token
        tab.running, tab.run_text, tab.run_started = True, text, time.monotonic()
        tab.phase = "plan"
        self.remember(tab)  # the tab keeps the connection it ran against
        self.clear_error(view)
        self.ctx.set_context(RUNNING_KEY, True, view=view)
        self.post(tab, tab.model.reset(conn.name))
        self.refresh(tab)
        self.show_panel(tab)
        risky = not conn.read_only and conn.confirm_risky
        backend = self.backend(tab)
        root = self.project_root()
        params = {
            "text": text,
            "mode": mode,
            "caret": caret,
            "sel_start": sel.begin,
            "sel_end": sel.end,
            "check_risks": risky,
            "count": risky,
            "session": tab.session,
            "schema": tab.schema,
        }
        self.ctx.run_async(
            self.call(conn, backend, "plan", params, root=root, timeout=PLAN_TIMEOUT_S),
            on_done=lambda plan: self.planned(tab, token, conn, plan),
            on_error=lambda e: self.finish(tab, token, error=e),
        )

    def planned(self, tab: Tab, token: int, conn: cx.Connection, plan: Any) -> None:
        if token != tab.token:
            return
        stmts = plan.get("statements", []) if isinstance(plan, dict) else []
        if not stmts:
            self.note(tab, "info", "Nothing to run here")
            self.finish(tab, token)
            return
        flagged = [s for s in stmts if s.get("risks")]
        window = self.ctx.window
        if flagged and window is not None:
            tab.phase = "confirm"
            dialog = window.web_dialog(
                "web/confirm.html",
                title=f"Run on {conn.name}?",
                size=(640, 420),
                data={
                    "connection": conn.name,
                    "target": conn.describe(),
                    "total": len(stmts),
                    "statements": [
                        {
                            "sql": s.get("sql", "")[:4000],
                            "reasons": [r.get("reason", "") for r in s.get("risks", [])],
                            "count": s.get("count"),
                            "limit": next(
                                (r.get("limit") for r in s.get("risks", []) if r.get("limit")),
                                None,
                            ),
                        }
                        for s in flagged
                    ],
                },
            )

            def answered(result: Any) -> None:
                if result == "run":
                    self.execute(tab, token, conn, stmts)
                else:
                    self.note(tab, "warning", "Not run (cancelled in the confirmation)")
                    self.finish(tab, token)

            dialog.then(answered)
            return
        self.execute(tab, token, conn, stmts)

    def execute(
        self, tab: Tab, token: int, conn: cx.Connection, stmts: list[dict[str, Any]]
    ) -> None:
        if token != tab.token:
            return
        tab.phase = "execute"
        backend = self.backend(tab)
        by_index = {i: s for i, s in enumerate(stmts)}

        def progress(out: Any) -> None:
            if token != tab.token or not isinstance(out, dict):
                return
            sql = str(by_index.get(int(out.get("index", 0)), {}).get("sql", ""))
            level, text = outcome_text(out, sql)
            if out.get("kind") == "error":
                self.mark_error(tab, out)
            elif out.get("result") is not None:
                self.post(tab, tab.model.add_result(out["result"], sql, int(out.get("index", 0))))
            tab.connected = True
            self.note(tab, level, text)

        def done(summary_: Any) -> None:
            if token != tab.token:
                return
            took = duration(round((time.monotonic() - tab.run_started) * 1000))
            if isinstance(summary_, dict) and len(stmts) > 1:
                n, total = summary_.get("executed", 0), summary_.get("total", len(stmts))
                if summary_.get("cancelled"):
                    self.note(tab, "warning", f"Cancelled after {n} of {total} statements ({took})")
                elif not summary_.get("error"):
                    self.note(tab, "info", f"{n} statements done ({took})")
            elif isinstance(summary_, dict) and summary_.get("cancelled"):
                self.note(tab, "warning", f"Cancelled ({took})")
            if isinstance(summary_, dict) and summary_.get("schema_changed"):
                self.schema_tree.refresh(conn.name)  # the backend dropped its cache
            self.finish(tab, token)

        self.ctx.run_async(
            self.call(
                conn,
                backend,
                "execute",
                {
                    "session": tab.session,
                    "schema": tab.schema,
                    "statements": [
                        {"sql": s["sql"], "start": s["start"], "end": s["end"]} for s in stmts
                    ],
                    "page_size": self.page_size(),
                    "max_rows": self.max_rows(),
                },
                root=self.project_root(),
                timeout=None,
                on_progress=progress,
            ),
            on_done=done,
            on_error=lambda e: self.finish(tab, token, error=e),
        )

    def finish(self, tab: Tab, token: int, *, error: BaseException | None = None) -> None:
        if token != tab.token or not tab.running:
            return
        if error is not None:
            if isinstance(error, api.BackendError) and error.code in (AUTH_FAILED, CONNECT_FAILED):
                tab.connected = False
            self.note(tab, "error", f"{tab.connection}: {self.describe_error(error)}")
        tab.running, tab.phase = False, ""
        if tab.view.is_alive:
            self.ctx.set_context(RUNNING_KEY, None, view=tab.view)
        self.post(tab, tab.model.finish())
        self.refresh(tab)
        if error is None and tab.connected and not tab.schemas:
            self.load_schemas(tab, quiet=True)

    # -- cancel ---------------------------------------------------------------------------------
    def cmd_cancel(self, c: api.CommandContext) -> None:
        """Cancel the statement running in this tab; one that does not stop within a few
        seconds ends with the SQL backend (its connections close)."""
        view = self.view_of(c)
        if view is not None:
            self.cancel(self.tab(view))

    def cancel(self, tab: Tab) -> None:
        window = self.ctx.window
        if not tab.running or tab.backend is None:
            if window is not None:
                window.status_message("SQL: nothing is running in this tab")
            return
        backend, token = tab.backend, tab.token
        if tab.phase != "execute":  # nothing runs on the database yet: just drop the run
            self.note(tab, "warning", "Cancelled — nothing ran")
            self.finish(tab, token)
            tab.token += 1  # what the plan / the confirmation brings later is ignored
            return
        self.note(tab, "warning", "Cancelling…")
        self.ctx.run_async(
            self._quiet(backend.request("cancel", {"session": tab.session}, timeout=CANCEL_GRACE_S))
        )

        def still_running(_: Any) -> None:
            if tab.running and tab.token == token:
                self.note(
                    tab,
                    "warning",
                    "The database did not stop the statement: restarting the SQL backend "
                    "(every SQL tab's connection closes)",
                )
                self.ctx.run_async(backend.stop())

        self.ctx.run_async(asyncio.sleep(CANCEL_GRACE_S), on_done=still_running)

    # -- pages and export -----------------------------------------------------------------------
    def fetch_page(self, tab: Tab, result_id: int, offset: int) -> None:
        if tab.backend is None:
            return

        def done(page: Any) -> None:
            self.post(tab, tab.model.page(page) if isinstance(page, dict) else None)

        def failed(e: BaseException) -> None:
            self.post(
                tab, {"kind": "rows_error", "id": result_id, "message": self.describe_error(e)}
            )

        self.ctx.run_async(
            tab.backend.request(
                "fetch",
                {
                    "session": tab.session,
                    "result": result_id,
                    "offset": offset,
                    "count": self.page_size(),
                },
                timeout=60,
            ),
            on_done=done,
            on_error=failed,
        )

    def export(self, tab: Tab, result_id: int, scope: str, offset: int) -> None:
        """Ask where (the system's Save dialog), then stream the result (``scope``
        ``"all"``) or one page to that CSV file."""
        window = self.ctx.window
        if window is None or tab.backend is None:
            return
        backend = tab.backend
        stamp = time.strftime("%Y%m%d-%H%M%S")
        what = "page" if scope == "page" else "all"
        pending = window.save_file_dialog(
            title="Export this page to CSV" if what == "page" else "Export all rows to CSV",
            default_path=f"{file_stem(tab.connection or 'result')}-{stamp}.csv",
            filters=[("CSV files", "*.csv"), ("All files", "*")],
        )

        def chosen(path: Path | None) -> None:
            if path is None:
                return
            self.note(
                tab, "info", f"Exporting {'this page' if what == 'page' else 'all rows'} to {path}…"
            )

            def progress(value: Any) -> None:
                if isinstance(value, dict) and window is not None:
                    window.status_message(f"SQL: exported {value.get('rows', 0)} rows…", 2.0)

            def done(out: Any) -> None:
                n = out.get("rows", 0) if isinstance(out, dict) else 0
                self.note(tab, "info", f"Exported {n} rows to {path}")
                if window is not None:
                    window.status_message(f"SQL: exported {n} rows to {path.name}")

            self.ctx.run_async(
                backend.request(
                    "export",
                    {
                        "session": tab.session,
                        "result": result_id,
                        "path": str(path),
                        "scope": what,
                        "offset": offset,
                        "count": self.page_size(),
                        "delimiter": str(self.setting("csv_delimiter", ",") or ","),
                    },
                    timeout=None,
                    on_progress=progress,
                ),
                on_done=done,
                on_error=lambda e: self.note(
                    tab, "error", f"Export failed: {self.describe_error(e)}"
                ),
            )

        pending.then(chosen, on_error=lambda e: self.note(tab, "error", f"Export failed: {e}"))

    # == connections: commands ===================================================================
    def choose_connection(
        self, view: api.View | None, then: Callable[[], None] | None = None
    ) -> None:
        window = self.ctx.window
        if window is None:
            return
        known = self.known_connections()
        items = [
            api.QuickItem(c.name, c.describe() + (" · read-only" if c.read_only else ""), c.name)
            for c in known
        ]
        items.append(api.QuickItem(ADD_CONNECTION, "a new connection", None))

        def picked(item: api.QuickItem) -> None:
            if item.payload is None:
                self.open_form(None, self.tab(view) if view is not None else None, then=then)
                return
            if view is not None:
                self.set_connection(self.tab(view), str(item.payload))
            if then is not None:
                then()

        window.quick_panel(items, picked, placeholder="SQL connection…")

    def cmd_choose_connection(self, c: api.CommandContext, name: str | None = None) -> None:
        """Choose the connection of this SQL tab (kept with the tab, also after a restart)."""
        view = self.view_of(c)
        if view is None:
            return
        if name is not None:
            if self.find_connection(name) is None and c.window is not None:
                c.window.show_error(f"SQL: no connection named {name!r}")
                return
            self.set_connection(self.tab(view), name)
            return
        self.choose_connection(view)

    def cmd_new_console(self, c: api.CommandContext, connection: str | None = None) -> None:
        """Open an untitled SQL tab for a connection; the tab keeps its connection across
        restarts."""
        window = c.window
        if window is None:
            return

        def open_for(name: str) -> None:
            self.open_console(name)

        if connection is not None:
            if self.find_connection(connection) is None:
                trusted = self.is_trusted()
                window.show_error(
                    f"SQL: no connection named {connection!r}"
                    + ("" if trusted else " (this folder is not trusted: its own are not used)")
                )
                return
            open_for(connection)
            return
        known = self.known_connections()
        if len(known) == 1:
            open_for(known[0].name)
            return
        items = [api.QuickItem(k.name, k.describe(), k.name) for k in known]
        items.append(api.QuickItem(ADD_CONNECTION, "a new connection", None))

        def picked(item: api.QuickItem) -> None:
            if item.payload is None:
                self.open_form(None, None, then_name=open_for)
            else:
                open_for(str(item.payload))

        window.quick_panel(items, picked, placeholder="Console for connection…")

    def open_console(self, name: str, *, schema: str | None = None) -> api.View | None:
        """A new untitled SQL tab of the connection ``name`` (and ``schema``)."""
        window = self.ctx.window
        if window is None:
            return None
        state = {"connection": name, **({"schema": schema} if schema else {})}
        view = window.new_file(title=f"SQL: {name}", syntax=SYNTAX, state=state)
        self.tab(view)
        return view

    def run_in_console(self, name: str, sql: str) -> None:
        """Append ``sql`` to a console of the connection ``name`` — the active tab when it
        is one, else the newest other console of it (brought to the front), else a new
        console — select it and run it."""
        window = self.ctx.window
        if window is None:
            return

        def usable(v: api.View) -> bool:
            if not v.is_alive or v.path is not None or v.syntax != SYNTAX:
                return False
            tab = self.tabs.get(v.id)
            return tab is not None and tab.connection == name and not tab.running

        view = window.active_view()
        if view is None or not usable(view):
            view = None
            for v in reversed(window.views()):
                if usable(v) and v.activate():  # False: closed or in a project in the back
                    view = v
                    break
        if view is None:
            view = self.open_console(name)
        if view is None:
            return
        text = view.text()
        sep = "" if not text.strip() else ("\n" if text.endswith("\n") else "\n\n")
        start = view.length() + len(sep)
        view.insert(view.length(), sep + sql)
        view.set_selections([(start, start + len(sql))])
        self.run(view, "selection")

    def cmd_add_connection(self, c: api.CommandContext) -> None:
        """Add a connection with a form: dialect, server or SQLite file, read-only, and a
        password kept in the system keychain."""
        view = c.view or (c.window.active_view() if c.window is not None else None)
        tab = self.tab(view) if view is not None and view.syntax == SYNTAX else None
        self.open_form(None, tab)

    def cmd_edit_connection(
        self, c: api.CommandContext, name: str | None = None, item: dict[str, Any] | None = None
    ) -> None:
        """Edit a connection in the form (this tab's, else one you pick)."""
        window = c.window
        if window is None:
            return
        if name is None and isinstance(item, dict) and isinstance(item.get("data"), dict):
            name = item["data"].get("conn")  # the Databases tree's context menu
        view = c.view or window.active_view()
        tab = self.tab(view) if view is not None and view.syntax == SYNTAX else None
        target = name or (tab.connection if tab is not None else None)
        conn = self.find_connection(target)
        if conn is not None:
            self.open_form(conn, tab)
            return
        known = self.known_connections()
        if not known:
            self.open_form(None, tab)
            return
        items = [
            api.QuickItem(k.name, f"{k.describe()} · {k.source} settings", k.name) for k in known
        ]
        window.quick_panel(
            items,
            lambda item: self.open_form(self.find_connection(str(item.payload)), tab),
            placeholder="Edit connection…",
        )

    # -- the form -------------------------------------------------------------------------------
    def open_form(
        self,
        original: cx.Connection | None,
        tab: Tab | None,
        *,
        then: Callable[[], None] | None = None,
        then_name: Callable[[str], None] | None = None,
    ) -> None:
        window = self.ctx.window
        if window is None:
            return
        root = self.project_root()

        def show(has_password: bool) -> None:
            data = {
                "mode": "edit" if original is not None else "add",
                "connection": original.to_form() if original is not None else None,
                "has_password": has_password,
                # an untrusted folder: no "this project" choice (its connections are held
                # back, writing the list would replace them)
                "project": str(root) if root is not None and self.is_trusted(root) else None,
                "names": [c.name for c in self.known_connections() if c is not original],
                "dialects": list(cx.DIALECTS),
                "default_ports": cx.DEFAULT_PORTS,
            }
            dialog = window.web_dialog(
                "web/connection.html",
                title="Edit connection" if original is not None else "Add connection",
                size=(560, 600),
                data=data,
            )
            dialog.on_message(lambda msg: self.form_message(dialog, msg, original, root))
            dialog.then(
                lambda result: self.form_closed(result, original, tab, root, then, then_name)
            )

        if original is not None and original.needs_password:
            self.ctx.run_async(
                self.ctx.secrets.get(original.secret_key),
                on_done=lambda pw: show(pw is not None),
                on_error=lambda _e: show(False),
            )
        else:
            show(False)

    def form_message(
        self, dialog: api.WebDialog, msg: Any, original: cx.Connection | None, root: Path | None
    ) -> None:
        if not isinstance(msg, dict) or msg.get("kind") != "test":
            return
        # what the form says is tested by the rules of where it goes (and where it came
        # from): a project's connection never gets this machine's credentials
        project = root is not None and (
            msg.get("layer") == "project" or (original is not None and original.from_project)
        )
        if project and not self.is_trusted(root):
            dialog.post(
                {
                    "kind": "test_result",
                    "ok": False,
                    "message": "this folder is not trusted: its connections are not used",
                }
            )
            return
        conn, problems = cx.parse(
            msg.get("connection"),
            source="project" if project else "user",
            root=root if project else None,
        )
        if conn is None:
            dialog.post({"kind": "test_result", "ok": False, "message": "; ".join(problems)})
            return
        typed = str(msg.get("password") or "") or None
        # the saved password only for the same key — a user connection renamed in the form
        # keeps it, a project connection pointed elsewhere does not
        reuse = (
            original is not None
            and original.needs_password
            and (original.secret_key == conn.secret_key or not (project or original.from_project))
        )

        async def test() -> Any:
            password = typed
            if password is None and reuse and original is not None:
                password = await self.ctx.secrets.get(original.secret_key)
            backend = self.ctx.backend("main")
            return await backend.request(
                "test",
                {"connection": conn.to_backend(root), "password": password},
                timeout=TEST_TIMEOUT_S,
            )

        def ok(result: Any) -> None:
            version = result.get("version", "") if isinstance(result, dict) else ""
            if not dialog.done:
                dialog.post({"kind": "test_result", "ok": True, "message": f"Connected: {version}"})

        def failed(e: BaseException) -> None:
            text = self.describe_error(e)
            if isinstance(e, api.BackendError) and e.code == AUTH_FAILED and typed is None:
                text += " — enter the password"
            if not dialog.done:
                dialog.post({"kind": "test_result", "ok": False, "message": text})

        self.ctx.run_async(test(), on_done=ok, on_error=failed)

    def form_closed(
        self,
        result: Any,
        original: cx.Connection | None,
        tab: Tab | None,
        root: Path | None,
        then: Callable[[], None] | None,
        then_name: Callable[[str], None] | None,
    ) -> None:
        if not isinstance(result, dict):
            return
        window = self.ctx.window
        layer = "project" if result.get("layer") == "project" and root is not None else "user"
        if layer == "project" and not self.is_trusted(root):
            # the editor holds an untrusted folder's connections back: writing the list
            # would replace them with this one alone
            if window is not None:
                window.show_error(
                    "SQL: this folder is not trusted — trust it (Project: Trust This Folder) "
                    "before saving a connection into its project.json"
                )
            return
        conn, problems = cx.parse(
            result.get("connection"), source=layer, root=root if layer == "project" else None
        )
        if conn is None:
            if window is not None:
                window.show_error("SQL: " + "; ".join(problems))
            return
        password = str(result.get("password") or "") or None
        forget = bool(result.get("forget_password"))

        def saved() -> None:
            if window is not None:
                note = f" — {problems[0]}" if problems else ""
                window.status_message(
                    f"SQL: saved the connection {conn.name!r} ({layer} settings){note}",
                    8.0 if problems else 4.0,
                )
            self.ctx.run_async(self.store_password(conn, original, password, forget))

            def after() -> None:
                if tab is not None and (
                    tab.connection is None or (original and tab.connection == original.name)
                ):
                    tab.connection = None
                    self.set_connection(tab, conn.name)
                if then is not None:
                    then()
                if then_name is not None:
                    then_name(conn.name)

            self.reload_connections(then=after)

        def failed(e: BaseException) -> None:
            if window is not None:
                window.show_error(f"SQL: could not save the connection: {e}")

        def write(layers: cx.Layers) -> None:
            # the editor edits the files in place (comments kept), one after another
            writes = cx.plan_save(conn, layer=layer, layers=layers, original=original)

            def step(i: int) -> None:
                if i == len(writes):
                    saved()
                    return
                scope, value = writes[i]
                settings = self.ctx.settings
                try:
                    pending = (
                        settings.unset(cx.KEY, scope=scope)  # type: ignore[arg-type]
                        if value is None
                        else settings.set(cx.KEY, value, scope=scope)  # type: ignore[arg-type]
                    )
                except (TypeError, ValueError) as e:
                    failed(e)
                    return
                pending.then(lambda _: step(i + 1), on_error=failed)

            step(0)

        write(self.layers())

    async def store_password(
        self,
        conn: cx.Connection,
        original: cx.Connection | None,
        password: str | None,
        forget: bool,
    ) -> None:
        """Save the typed password (or forget it). When the form gave the connection another
        key — renamed, moved between user and project settings, a project connection
        pointed at another server — the saved password moves along: the user changed it in
        the form, so it is the user's choice (a project file changed by someone else gets a
        new key and nothing moves)."""
        secrets = self.ctx.secrets
        moved = original is not None and original.secret_key != conn.secret_key
        if not conn.needs_password:
            forget = True
        if password is not None and conn.needs_password:
            await secrets.set(conn.secret_key, password)
        elif forget:
            await secrets.delete(conn.secret_key)
        elif moved and original is not None:
            old = await secrets.get(original.secret_key)
            if old is not None:
                await secrets.set(conn.secret_key, old)
        if moved and original is not None:
            await secrets.delete(original.secret_key)

    # == hover: the columns of a table ==========================================================
    def hover(self, view: api.View, pos: int) -> Any:
        tab = self.tabs.get(view.id)
        conn = self.find_connection(tab.connection) if tab is not None else None
        if tab is None or conn is None:
            return None
        line = view.line_region(view.line_of(pos))
        text = view.substr(line)
        i = pos - line.begin
        if not 0 <= i <= len(text):
            return None
        a = i
        while a > 0 and _name_char(text[a - 1]):
            a -= 1
        b = i
        while b < len(text) and _name_char(text[b]):
            b += 1
        name = text[a:b].strip(".")
        if not name or name[0].isdigit():
            return None
        backend = self.shared_backend()
        params = {
            "connection": conn.to_backend(self.project_root()),
            "schema": tab.schema,
            "table": name,
        }
        region = api.Region(line.begin + a, line.begin + b)

        async def columns() -> api.Hover | None:
            cols = await backend.request("columns", params, timeout=1.5)
            if not cols:
                return None
            # names and types come from the server: escaped, never Markdown of their own
            rows = [
                f"- {md_code(str(c.get('name', '')))} {md_text(str(c.get('type', '')))}"
                + ("" if c.get("nullable", True) else " NOT NULL")
                for c in cols
                if isinstance(c, dict)
            ]
            return api.Hover(
                f"**{md_text(summary(name, 80))}** ({len(rows)} columns)\n\n" + "\n".join(rows),
                region,
            )

        return columns()

    # == completion: names from the schema cache ================================================
    def complete(self, view: api.View, pos: int) -> Any:
        """Tables, columns (aliases resolved), schemas, functions and keywords at ``pos`` —
        worked out by the backend from the statement and its schema cache. Never waits: a
        coroutine on the editor's loop; the editor drops it when the list closes."""
        tab = self.tabs.get(view.id)
        conn = self.find_connection(tab.connection) if tab is not None else None
        if tab is None or conn is None:
            return None
        start, end = 0, view.length()
        if end > 2 * COMPLETE_WINDOW:  # a big file: the part around the caret
            start = view.line_region(view.line_of(max(0, pos - COMPLETE_WINDOW))).begin
            end = view.line_region(view.line_of(min(end, pos + COMPLETE_WINDOW))).end
        params = {
            "connection": conn.to_backend(self.project_root()),
            "schema": tab.schema,
            "text": view.substr(api.Region(start, end)),
            "caret": pos - start,
        }
        backend = self.shared_backend()

        async def ask() -> list[api.CompletionItem]:
            out = await backend.request("complete", params, timeout=COMPLETE_TIMEOUT_S - 0.2)
            items = out.get("items", []) if isinstance(out, dict) else []
            return [completion_item(i) for i in items if isinstance(i, dict) and i.get("label")]

        return ask()


def password_prompt(conn: cx.Connection, error: str | None) -> tuple[str, str]:
    """The title and the text of the password dialog: a project connection says that it
    is one, and where the project file sends the password."""
    lines = [conn.describe()]
    if conn.from_project:
        lines.append(f"A connection of the project {conn.root} (its .untitled/project.json)")
    if error:
        lines.append(error)
    title = f"Password for {conn.name}" + (" (project connection)" if conn.from_project else "")
    return title, "\n".join(lines)


def md_text(text: str) -> str:
    """``text`` as plain Markdown text: its markup characters escaped, on one line."""
    flat = " ".join(str(text).split())
    return "".join("\\" + ch if ch in MD_SPECIAL else ch for ch in flat)


def md_code(text: str) -> str:
    """``text`` as a Markdown code span: a fence longer than any run of backticks in it,
    on one line."""
    flat = " ".join(str(text).split())
    longest = run = 0
    for ch in flat:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    fence = "`" * (longest + 1)
    pad = " " if flat.startswith("`") or flat.endswith("`") or not flat else ""
    return f"{fence}{pad}{flat}{pad}{fence}"


MD_SPECIAL = set("\\`*_{}[]()<>#+-.!|~&")


def completion_item(item: dict[str, Any]) -> api.CompletionItem:
    """The backend's ``{label, kind, sort, detail?, documentation?, insert?}`` as an
    editor completion item."""
    kind = str(item.get("kind") or "text")
    return api.CompletionItem(
        str(item["label"]),
        kind if kind in api.COMPLETION_KINDS else "text",  # type: ignore[arg-type]
        detail=item.get("detail") or None,
        documentation=item.get("documentation") or None,
        insert_text=item.get("insert") or None,
        sort_text=item.get("sort") or None,
    )


def _name_char(ch: str) -> bool:
    return ch.isalnum() or ch in '_$."`'


def file_stem(name: str) -> str:
    """``name`` as a safe part of a file name."""
    out = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name).strip("_")
    return out or "result"


CLIENT: SqlClient | None = None


def activate(ctx: api.PluginContext) -> None:
    global CLIENT
    CLIENT = SqlClient(ctx)
    CLIENT.activate()


def deactivate() -> None:
    global CLIENT
    CLIENT = None
