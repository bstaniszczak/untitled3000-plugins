"""Django map: a map of a Django project inside the editor (plugin API 1.2).

This part runs inside the editor and imports only the standard library and
``untitled3000.api`` (and the stdlib helpers of its backend package). Everything that
reads the project runs in a **backend**:

* **live** (``django_map_backend/live.py``, ``ctx.backend("main", env="project")``): the
  project's own Python and Django — on this machine, in WSL or in the project's Docker
  container. ``django.setup()`` once; no database access (only *Django: Check Applied
  Migrations* reads the applied migrations). Reading the project again = a restart of that
  process (after a save of a project ``.py`` file, a change of a ``django_map.*`` setting or
  of ``.untitled/project.json``; debounced).
* **static** (``django_map_backend/static.py``, ``ctx.backend("static", env="plugin")``):
  the editor's own Python and ``ast`` only, when the live one cannot start (no project
  Python, the settings fail to import, ``django.setup()`` hangs) — the panes and hovers say
  "static mode" and why.

Features: go to definition / hover for URL names (``reverse``, ``redirect``, ``{% url %}``
…) and template names (``render``, ``template_name``, ``{% extends %}`` …); the URLs pane;
model and migration diagrams (Mermaid, in the diagram pane); views using a template, the
template of a view; the applied state of migrations on request.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from untitled3000 import api
from untitled3000.api.backend import BACKEND_CRASHED, BACKEND_STOPPED, START_FAILED

from . import diagrams, present
from .django_map_backend.common import find_manage_dir, find_url_name, template_name_for
from .paths import PathMap
from .refs import Ref, enclosing_view, ref_at

NAME = "django_map"
URLS_PANE = "urls"
DIAGRAM_PANE = "diagram"
SYNTAXES = ("python", "html")
CONTEXT_LINES = 6  # lines above the caret read for calls that span lines
CONFIG_DELAY = 0.3  # seconds: settings / project.json changes in a burst → one re-read
EXPLAIN_DELAY = 0.3  # seconds: why F12 found nothing (static mode) shows after the editor's
PROJECT_CONFIG = Path(".untitled", "project.json")

# the backends' own error codes (django_map_backend/live.py, static.py)
NO_SETTINGS = 1101
SETUP_FAILED = 1102
NOT_READY = 1103
NO_DJANGO = 1104
DATABASE_BLOCKED = 1105
LIVE_ONLY = 1109
RESTARTED = (BACKEND_CRASHED, BACKEND_STOPPED, NOT_READY)


class NotDjango(Exception):
    """The project is not a Django project (or nothing could read it)."""


class LiveOnly(Exception):
    """Something only the project's own Django can tell (static mode)."""


@dataclass(frozen=True)
class Config:
    """The settings, read on the GUI thread for work on the editor's loop."""

    settings_module: str = ""
    manage_dir: str = ""
    static_only: bool = False
    allow_database: bool = False
    setup_timeout: float = 30.0
    request_timeout: float = 20.0
    refresh_on_save: bool = True
    refresh_delay_ms: int = 1500
    database: str = "default"
    path_mappings: dict[str, str] = field(default_factory=dict)
    diagram_max_models: int = 60


@dataclass
class Project:
    """What the plugin knows about one project folder."""

    root: Path
    live: api.Backend | None
    static: api.Backend
    mode: str = "unknown"  # "unknown", "live", "static" or "none"
    reason: str = ""  # why static / none
    info: dict[str, Any] | None = None
    paths: PathMap | None = None
    urls: list[dict[str, Any]] | None = None
    templates: dict[str, dict[str, Any]] = field(default_factory=dict)
    models: list[dict[str, Any]] | None = None
    migrations: list[dict[str, Any]] | None = None
    applied: set[tuple[str, str]] | None = None
    generation: int = 0
    starting: bool = False
    save_token: int = 0
    announced: str = ""
    live_backend: api.Backend | None = None  # the live handle, kept while static_only is on
    live_blocked: str = ""  # why the project's Django must not be started ("": it may)

    @property
    def is_static(self) -> bool:
        return self.mode == "static"

    def local(self, remote: str | None) -> Path | None:
        if self.paths is None or not remote:
            return None
        return self.paths.to_local(remote)

    def shown(self, remote: str | None) -> str:
        """A backend path as shown: relative to the project when inside it."""
        if not remote:
            return ""
        local = self.local(remote)
        if local is None:
            return remote
        rel = self.paths.relative(local) if self.paths is not None else None
        return rel if rel is not None else str(local)

    def forget(self) -> None:
        self.generation += 1
        self.urls = None
        self.templates.clear()
        self.models = None
        self.migrations = None


class DjangoMap:
    def __init__(self, ctx: api.PluginContext) -> None:
        self.ctx = ctx
        self.projects: dict[str, Project] = {}
        self.urls_pane: api.WebSurface | None = None
        self.diagram_pane: api.WebSurface | None = None
        self.shown_urls: tuple[Project, list[dict[str, Any]]] | None = None
        self.diagram: tuple[Project, diagrams.Diagram] | None = None
        self.rendered: dict[str, Any] | None = None  # the diagram page's last report
        self.config_token = 0

    # == setup ===================================================================================
    def activate(self) -> None:
        ctx = self.ctx
        commands: dict[str, Callable[..., None]] = {
            "django.show_model_diagram": self.cmd_show_model_diagram,
            "django.show_migration_graph": self.cmd_show_migration_graph,
            "django.views_using_template": self.cmd_views_using_template,
            "django.template_of_view": self.cmd_template_of_view,
            "django.check_applied_migrations": self.cmd_check_applied_migrations,
            "django.go_to_url": self.cmd_go_to_url,
            "django.refresh": self.cmd_refresh,
            "django.toggle_urls_pane": self.cmd_toggle_urls_pane,
            "django.toggle_diagram_pane": self.cmd_toggle_diagram_pane,
        }
        for cid, fn in commands.items():
            ctx.commands.register(cid, fn)
        ctx.definition_provider(self.definition, syntaxes=list(SYNTAXES), timeout=8.0)
        ctx.hover_provider(self.hover, syntaxes=list(SYNTAXES), timeout=4.0)
        self.urls_pane = ctx.web_pane(URLS_PANE)
        self.urls_pane.on_message(self.from_urls_page)
        self.diagram_pane = ctx.web_pane(DIAGRAM_PANE)
        self.diagram_pane.on_message(self.from_diagram_page)
        ctx.events.on("file_saved", self.on_saved)
        ctx.events.on("view_activated", self.on_view_activated)
        ctx.events.on("settings_changed", self.on_settings_changed)
        with contextlib.suppress(Exception):  # an editor that does not know the event
            ctx.events.on("trust_changed", self.on_trust_changed)
        window = ctx.window
        view = window.active_view() if window is not None else None
        if view is not None and view.syntax in SYNTAXES:
            self.warm_up()

    # == settings ================================================================================
    def config(self) -> Config:
        s = self.ctx.settings

        def get(key: str, default: Any) -> Any:
            value = s.get_own(key, default)
            return default if value is None else value

        def number(key: str, default: float, lo: float, hi: float) -> float:
            try:
                return min(max(float(get(key, default)), lo), hi)
            except (TypeError, ValueError):
                return default

        mappings = get("path_mappings", {})
        return Config(
            settings_module=str(get("settings_module", "") or ""),
            manage_dir=str(get("manage_dir", "") or ""),
            static_only=bool(get("static_only", False)),
            allow_database=bool(get("allow_database", False)),
            setup_timeout=number("setup_timeout", 30.0, 2.0, 600.0),
            request_timeout=number("request_timeout", 20.0, 1.0, 600.0),
            refresh_on_save=bool(get("refresh_on_save", True)),
            refresh_delay_ms=int(number("refresh_delay_ms", 1500, 0, 60_000)),
            database=str(get("database", "default") or "default"),
            path_mappings={str(k): str(v) for k, v in mappings.items() if isinstance(v, str)}
            if isinstance(mappings, dict)
            else {},
            diagram_max_models=int(number("diagram_max_models", 60, 1, 10_000)),
        )

    # == projects and backends ===================================================================
    def project(self) -> Project | None:
        """The active window's project (GUI thread); None without a project folder."""
        window = self.ctx.window
        root = window.project_root if window is not None else None
        if root is None:
            return None
        key = str(root)
        p = self.projects.get(key)
        static_only = self.config().static_only
        blocked = self.live_blocked(Path(root))
        want_live = not static_only and not blocked
        if p is None:
            static = self.ctx.backend("static", env="plugin")
            p = self.projects[key] = Project(Path(root), None, static)
            p.live = self.live_backend(p) if want_live else None
        elif want_live != (p.live is not None):  # django_map.static_only or the trust changed
            old = p.live
            p.live = self.live_backend(p) if want_live else None
            if old is not None and old.state != "stopped":
                self.ctx.run_async(_quiet(old.stop()))
            self.refresh(p, quiet=True)
        p.live_blocked = blocked
        return p

    def live_blocked(self, root: Path) -> str:
        """Why live mode must not start for ``root`` ("": it may). Live mode imports the
        project's settings and apps (``django.setup()``) — that runs the project's code, so
        only in a trusted folder; an editor before 0.6.0 has no trust: static mode only."""
        ask = getattr(self.ctx, "is_trusted", None)
        if not callable(ask):
            return "this editor cannot tell whether the folder is trusted (needs 0.6.0)"
        try:
            trusted = ask(root) is True
        except Exception:
            trusted = False
        return "" if trusted else "the folder is not trusted (Project: Trust This Folder)"

    def on_trust_changed(self, _event: api.Event) -> None:
        """Apply the new trust to the active project: live mode starts (or stops)."""
        self.project()

    def live_backend(self, p: Project) -> api.Backend:
        """The project's live backend (the active window's project), watched once."""
        if p.live_backend is None:
            live = p.live_backend = self.ctx.backend("main", env="project")
            live.on_state(lambda state: self.on_live_state(p, state))
        return p.live_backend

    def on_live_state(self, p: Project, state: str) -> None:
        if state in ("stopped", "crashed") and p.mode == "live":
            p.mode, p.info = "unknown", None  # init again with the next request

    async def ensure(self, p: Project, cfg: Config) -> None:
        """Make sure the project is read by a backend (the editor's loop)."""
        for _ in range(5):
            while p.starting:
                await asyncio.sleep(0.05)
            if p.mode in ("live", "static", "none"):
                return
            generation = p.generation
            p.starting = True
            try:
                await self._start(p, cfg, generation)
            finally:
                p.starting = False
        if p.mode == "unknown":
            raise NotDjango("the project changed while it was being read; try again")

    async def _start(self, p: Project, cfg: Config, generation: int) -> None:
        def settle(mode: str, reason: str, info: dict[str, Any] | None, remote: str | None) -> None:
            if p.generation != generation:
                return  # refreshed meanwhile: start again
            p.mode, p.reason, p.info = mode, reason, info
            p.paths = PathMap(p.root, remote, cfg.path_mappings)

        manage = await asyncio.to_thread(find_manage_dir, str(p.root), cfg.manage_dir)
        if manage is None and not cfg.settings_module:
            where = f" in {cfg.manage_dir}" if cfg.manage_dir else ""
            settle("none", f"no manage.py{where} (django_map.manage_dir)", None, None)
            return
        live = p.live  # django_map.static_only may change meanwhile
        reason = ""
        if live is None:
            reason = (
                "django_map.static_only is on"
                if cfg.static_only
                else f"live mode needs a trusted folder: {p.live_blocked}"
            )
        if live is not None:
            params = {
                "manage_dir": cfg.manage_dir,
                "settings_module": cfg.settings_module,
                "allow_database": cfg.allow_database,
            }
            try:
                info = await live.request("init", params, timeout=cfg.setup_timeout)
            except TimeoutError:
                reason = f"Django did not start within {cfg.setup_timeout:g} s"
                with contextlib.suppress(Exception):
                    await live.stop()  # a hung django.setup(): the process goes
            except api.BackendError as e:
                if p.generation != generation:
                    return
                reason = describe_start(e)
            else:
                if isinstance(info, dict):
                    settle("live", "", info, str(info.get("root") or "") or None)
                    return
                reason = "the live backend answered nonsense"
        try:
            info = await p.static.request(
                "init",
                {
                    "root": str(p.root),
                    "manage_dir": cfg.manage_dir,
                    "settings_module": cfg.settings_module,
                },
                timeout=cfg.request_timeout,
            )
        except api.BackendError as e:
            settle("none", e.message, None, None)
            return
        settle("static", reason, info if isinstance(info, dict) else None, None)

    async def call(
        self,
        p: Project,
        cfg: Config,
        method: str,
        params: dict[str, Any],
        timeout: float | None = None,
    ) -> Any:
        """A request to the backend that reads the project (started when needed)."""
        for attempt in range(2):
            await self.ensure(p, cfg)
            if p.mode == "none":
                raise NotDjango(p.reason or "not a Django project")
            backend = p.live if p.mode == "live" else p.static
            if backend is None:  # the trust was revoked meanwhile: read it statically
                p.mode, p.info = "unknown", None
                continue
            try:
                return await backend.request(method, params, timeout=timeout or cfg.request_timeout)
            except api.BackendError as e:
                if attempt == 0 and p.mode == "live" and e.code in RESTARTED:
                    p.mode, p.info = "unknown", None  # restarted meanwhile: init again
                    continue
                if e.code == LIVE_ONLY:
                    raise LiveOnly(e.message) from None
                raise
        raise NotDjango("the backend keeps restarting")

    async def get_urls(self, p: Project, cfg: Config) -> list[dict[str, Any]]:
        if p.urls is not None:
            return p.urls
        generation = p.generation
        result = await self.call(p, cfg, "urls", {})
        urls = list(result.get("urls", [])) if isinstance(result, dict) else []
        if generation == p.generation:
            p.urls = urls
        return urls

    async def get_template(self, p: Project, cfg: Config, name: str) -> dict[str, Any]:
        cached = p.templates.get(name)
        if cached is not None:
            return cached
        generation = p.generation
        result = await self.call(p, cfg, "template", {"name": name})
        result = result if isinstance(result, dict) else {"name": name, "path": None}
        if generation == p.generation:
            p.templates[name] = result
        return result

    async def get_models(self, p: Project, cfg: Config) -> list[dict[str, Any]]:
        if p.models is not None:
            return p.models
        generation = p.generation
        result = await self.call(p, cfg, "models", {})
        apps = list(result.get("apps", [])) if isinstance(result, dict) else []
        if generation == p.generation:
            p.models = apps
        return apps

    async def get_migrations(self, p: Project, cfg: Config) -> list[dict[str, Any]]:
        if p.migrations is not None:
            return p.migrations
        generation = p.generation
        result = await self.call(p, cfg, "migrations", {})
        apps = list(result.get("apps", [])) if isinstance(result, dict) else []
        if generation == p.generation:
            p.migrations = apps
        return apps

    def run(
        self,
        work: Coroutine[Any, Any, Any],
        on_done: Callable[[Any], None],
        *,
        what: str,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> None:
        """``ctx.run_async`` with errors shown in the status bar."""

        def failed(e: BaseException) -> None:
            if on_error is not None:
                on_error(e)
                return
            window = self.ctx.window
            if window is not None:
                window.status_message(f"Django: {what}: {describe_error(e)}", 8.0)

        self.ctx.run_async(work, on_done=on_done, on_error=failed)

    def warm_up(self) -> None:
        """Start reading the project (a Python / HTML tab became active)."""
        p = self.project()
        if p is None or p.mode != "unknown" or p.starting:
            if p is not None:
                self.announce(p)
            return
        cfg = self.config()
        self.ctx.run_async(
            self.ensure(p, cfg),
            on_done=lambda _r: self.announce(p),
            on_error=lambda e: self.ctx.log.warning(f"reading the project: {describe_error(e)}"),
        )

    def announce(self, p: Project) -> None:
        """Say once (per reason) that the project is read in static mode."""
        if p.mode != "static" or p.announced == p.reason:
            return
        p.announced = p.reason
        window = self.ctx.window
        if window is not None:
            window.status_message(f"Django: static mode — {p.reason or 'see the URLs pane'}", 10.0)

    # == events ==================================================================================
    def on_view_activated(self, event: api.Event) -> None:
        view = event.view
        if view is not None and view.syntax in SYNTAXES:
            self.warm_up()

    def on_saved(self, event: api.Event) -> None:
        path = event.path
        p = self.project()
        if p is None or path is None:
            return
        try:
            rel = Path(path).relative_to(p.root)
        except ValueError:
            return
        if rel == PROJECT_CONFIG:
            self.config_changed()  # "python", "settings": the project is read again
            return
        if path.suffix != ".py":
            p.templates.clear()  # a new or moved template
            return
        if any(part in (".venv", "venv", "node_modules") for part in rel.parts):
            return
        cfg = self.config()
        if not cfg.refresh_on_save:
            return
        p.save_token += 1
        token = p.save_token

        def due(_r: Any) -> None:
            if token == p.save_token:
                self.refresh(p, quiet=True)

        self.ctx.run_async(asyncio.sleep(cfg.refresh_delay_ms / 1000), on_done=due)

    def on_settings_changed(self, event: api.Event) -> None:
        if any(k == NAME or k.startswith(f"{NAME}.") for k in event.keys):
            self.config_changed()

    def config_changed(self) -> None:
        """The plugin's settings or a project's ``.untitled/project.json`` changed: read the
        projects read so far again (debounced; quiet — the status bar speaks only when the
        project is then read in static mode for a new reason)."""
        self.config_token += 1
        token = self.config_token

        def due(_r: Any) -> None:
            if token != self.config_token:
                return
            read = [p for p in self.projects.values() if p.mode != "unknown" or p.starting]
            active = self.project()  # also applies a changed django_map.static_only
            for p in read:
                self.refresh(p, quiet=p is not active)

        self.ctx.run_async(asyncio.sleep(CONFIG_DELAY), on_done=due)

    def refresh(self, p: Project, *, quiet: bool = False) -> None:
        """Read the project again: forget what is known, restart the live backend (also one
        left running by a failed ``init``: Django cannot be set up twice)."""
        p.forget()
        p.mode, p.info, p.reason = "unknown", None, ""
        p.applied = None
        if p.live is not None and p.live.state != "stopped":
            self.ctx.run_async(_quiet(p.live.stop()))
        if self.urls_pane is not None and self.urls_pane.visible:
            self.load_urls()
        elif not quiet:
            self.warm_up()

    # == definitions and hovers ==================================================================
    def ref_at(self, view: api.View, pos: int) -> Ref | None:
        line_no = view.line_of(pos)
        line = view.line_region(line_no)
        text = view.substr(line)
        before = ""
        if line_no > 0 and view.syntax == "python":
            start = view.line_region(max(0, line_no - CONTEXT_LINES)).begin
            before = view.substr(api.Region(start, line.begin)).rstrip("\r\n")
        syntax = "python" if view.syntax == "python" else "html"
        return ref_at(text, line.begin, pos, syntax=syntax, before=before)

    def definition(self, view: api.View, pos: int) -> Any:
        ref = self.ref_at(view, pos)
        p = self.project() if ref is not None else None
        if ref is None or p is None or p.mode == "none":
            return None
        cfg = self.config()
        if p.mode in ("unknown", "static"):
            self.ctx.run_async(
                self._explain(p, cfg, ref),
                on_done=lambda text: self.explain(p, text),
                on_error=lambda e: self.ctx.log.debug(f"explaining F12: {describe_error(e)}"),
            )
        return self._definition(p, cfg, ref)

    async def _explain(self, p: Project, cfg: Config, ref: Ref) -> str | None:
        """Why F12 found nothing in static mode (None: it found something, or live mode).
        Waits a little before and after, so the answer is cached and the text comes after
        the editor's own "No definition found"."""
        await asyncio.sleep(EXPLAIN_DELAY)
        await self.ensure(p, cfg)
        if not p.is_static:
            return None
        if ref.kind == "url":
            matches = find_url_name(await self.get_urls(p, cfg), ref.name)
            if any(p.local(m.get("file")) is not None for m in matches):
                return None
            text = (
                f"the view of {ref.name!r} is not in the project's source"
                if matches
                else f"no URL pattern named {ref.name!r}"
            )
        else:
            result = await self.get_template(p, cfg, ref.name)
            if p.local(result.get("path")) is not None:
                return None
            text = f"template {ref.name!r} not found"
        await asyncio.sleep(EXPLAIN_DELAY)
        return f"Django: {text} — static mode: {p.reason or 'read from the source'}"

    def explain(self, p: Project, text: str | None) -> None:
        window = self.ctx.window
        if text is not None and window is not None:
            p.announced = p.reason  # said now: warm-ups need not say it again
            window.status_message(text, 10.0)

    async def _definition(self, p: Project, cfg: Config, ref: Ref) -> list[api.Location]:
        try:
            await self.ensure(p, cfg)
        except NotDjango:
            return []
        if p.mode == "none":
            return []
        if ref.kind == "url":
            out: list[api.Location] = []
            for m in find_url_name(await self.get_urls(p, cfg), ref.name):
                path = p.local(m.get("file"))
                if path is not None:
                    line = int(m.get("line") or 1) - 1
                    title = f"{m.get('full_name') or ref.name} → {m.get('view')}"
                    out.append(api.Location(path, max(0, line), title=title))
            return out
        result = await self.get_template(p, cfg, ref.name)
        path = p.local(result.get("path"))
        return [api.Location(path, 0, title=f"template {ref.name}")] if path is not None else []

    def hover(self, view: api.View, pos: int) -> Any:
        ref = self.ref_at(view, pos)
        p = self.project() if ref is not None else None
        if ref is None or p is None or p.mode == "none":
            return None
        return self._hover(p, self.config(), ref)

    async def _hover(self, p: Project, cfg: Config, ref: Ref) -> api.Hover | None:
        try:
            await self.ensure(p, cfg)
        except NotDjango:
            return None
        if p.mode == "none":
            return None
        region = api.Region(ref.begin, ref.end)
        if ref.kind == "url":
            matches = find_url_name(await self.get_urls(p, cfg), ref.name)
            text = present.url_hover(ref.name, matches, static=p.is_static, shown=p.shown)
        else:
            result = await self.get_template(p, cfg, ref.name)
            text = present.template_hover(result, static=p.is_static, shown=p.shown)
        return api.Hover(text, region)

    # == opening things ==========================================================================
    def open_at(self, p: Project, remote: str | None, line: int | None) -> None:
        window = self.ctx.window
        if window is None:
            return
        path = p.local(remote)
        if path is None:
            if remote:
                window.status_message(
                    f"Django: {remote} is not reachable from here (django_map.path_mappings)", 8.0
                )
            return
        window.open_file(path, line=max(0, int(line or 1) - 1))

    def pick(
        self,
        items: list[api.QuickItem],
        on_pick: Callable[[Any], None],
        *,
        placeholder: str,
        empty: str,
    ) -> None:
        """One item: at once; several: a quick panel; none: ``empty`` in the status bar."""
        window = self.ctx.window
        if window is None:
            return
        if not items:
            window.status_message(f"Django: {empty}", 6.0)
        elif len(items) == 1:
            on_pick(items[0].payload)
        else:
            window.quick_panel(items, lambda item: on_pick(item.payload), placeholder=placeholder)

    # == the URLs pane ===========================================================================
    def from_urls_page(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        if kind == "ready":
            self.load_urls()
        elif kind == "refresh":
            p = self.project()
            if p is not None:
                self.refresh(p)
            else:
                self.load_urls()
        elif kind == "open" and self.shown_urls is not None:
            p, urls = self.shown_urls
            i = msg.get("index")
            if isinstance(i, int) and 0 <= i < len(urls):
                self.open_at(p, urls[i].get("file"), urls[i].get("line"))

    def load_urls(self) -> None:
        pane = self.urls_pane
        if pane is None:
            return
        p = self.project()
        if p is None:
            pane.post({"kind": "urls", "mode": "none", "status": "No project folder", "rows": []})
            return
        pane.post({"kind": "loading"})
        cfg = self.config()

        async def work() -> list[dict[str, Any]]:
            await self.ensure(p, cfg)
            if p.mode == "none":
                return []
            return await self.get_urls(p, cfg)

        def done(urls: list[dict[str, Any]]) -> None:
            self.shown_urls = (p, urls)
            pane.post(
                {
                    "kind": "urls",
                    "mode": p.mode,
                    "status": present.mode_text(p.mode, p.info, p.reason),
                    "project": p.root.name,
                    "rows": present.url_rows(urls, p.shown),
                }
            )
            self.announce(p)

        def failed(e: BaseException) -> None:
            pane.post(
                {
                    "kind": "urls",
                    "mode": p.mode,
                    "status": describe_error(e),
                    "rows": [],
                    "error": True,
                }
            )

        self.run(work(), done, what="URLs", on_error=failed)

    def cmd_toggle_urls_pane(self, c: api.CommandContext) -> None:
        """Show or hide the Django URLs pane."""
        self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.{URLS_PANE}"})

    def cmd_toggle_diagram_pane(self, c: api.CommandContext) -> None:
        """Show or hide the Django diagram pane (model diagrams, migration graphs)."""
        self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.{DIAGRAM_PANE}"})

    def cmd_refresh(self, c: api.CommandContext) -> None:
        """Read the project again: restart the live backend (the project's Django), forget
        URLs, templates, models and migrations known so far."""
        p = self.project()
        if p is None:
            if c.window is not None:
                c.window.status_message("Django: no project folder")
            return
        self.refresh(p)
        if c.window is not None:
            c.window.status_message("Django: reading the project again…")

    def cmd_go_to_url(self, c: api.CommandContext) -> None:
        """Pick a URL pattern by name or route and open its view."""
        p = self.project()
        if p is None:
            return
        cfg = self.config()

        def done(urls: list[dict[str, Any]]) -> None:
            items = [
                api.QuickItem(
                    u.get("full_name") or u.get("route", ""),
                    f"{u.get('route', '')}  {u.get('view', '')}",
                    i,
                )
                for i, u in enumerate(urls)
                if u.get("file")
            ]

            def chosen(i: Any) -> None:
                self.open_at(p, urls[int(i)].get("file"), urls[int(i)].get("line"))

            self.pick(items, chosen, placeholder="Django URL…", empty="no URL patterns")

        self.run(self.get_urls(p, cfg), done, what="URLs")

    # == the diagram pane ========================================================================
    def from_diagram_page(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        if kind == "ready":
            if self.diagram is not None:
                self.post_diagram()
        elif kind == "rendered":
            self.rendered = msg
            if not msg.get("ok"):
                self.ctx.log.warning(f"diagram: {msg.get('error')}")
        elif kind == "open" and self.diagram is not None:
            p, d = self.diagram
            node = d.nodes.get(str(msg.get("id")))
            if node is not None and node.get("file"):
                self.open_at(p, node.get("file"), node.get("line"))

    def show_diagram(self, p: Project, diagram: diagrams.Diagram) -> None:
        self.diagram = (p, diagram)
        self.rendered = None
        self.post_diagram()
        if self.diagram_pane is not None:
            self.diagram_pane.focus()  # shows the pane

    def post_diagram(self) -> None:
        if self.diagram is None or self.diagram_pane is None:
            return
        p, d = self.diagram
        self.diagram_pane.post(
            {
                "kind": "diagram",
                "title": d.title,
                "text": d.text,
                "nodes": sorted(k for k, v in d.nodes.items() if v.get("file")),
                "status": present.mode_text(p.mode, p.info, p.reason),
                "static": p.is_static,
            }
        )

    def local_apps(self, p: Project) -> set[str]:
        """The labels of the project's own apps (their folder is inside the project)."""
        out: set[str] = set()
        for a in (p.info or {}).get("apps", []):
            local = p.local(a.get("path"))
            if local is not None and p.paths is not None and p.paths.relative(local) is not None:
                out.add(str(a.get("label")))
        return out

    def own_apps(self, p: Project, apps: list[dict[str, Any]]) -> set[str]:
        """The project's own app labels: from ``init`` and the migrations' ``local`` flag."""
        return self.local_apps(p) | {str(a.get("label")) for a in apps if a.get("local")}

    def cmd_show_model_diagram(self, c: api.CommandContext, app: str | None = None) -> None:
        """Draw the models of an app (fields, foreign keys, one-to-one and many-to-many
        relations, through models) as a Mermaid ER diagram in the diagram pane."""
        p = self.project()
        if p is None:
            return
        cfg = self.config()

        def done(apps: list[dict[str, Any]]) -> None:
            if app is not None:
                if not any(a.get("label") == app for a in apps):
                    if c.window is not None:
                        c.window.status_message(f"Django: no models in app {app!r}")
                    return
                self.show_diagram(p, diagrams.er_diagram(apps, app))
                return
            mine = self.local_apps(p)
            ordered = sorted(apps, key=lambda a: (a.get("label") not in mine, a.get("label")))
            total = sum(len(a.get("models", [])) for a in apps)
            items = [
                api.QuickItem(
                    str(a.get("label")),
                    f"{len(a.get('models', []))} models"
                    + ("" if a.get("label") in mine else " · third-party"),
                    str(a.get("label")),
                )
                for a in ordered
            ]
            if total <= cfg.diagram_max_models and len(apps) > 1:
                items.insert(0, api.QuickItem("All apps", f"{total} models", None))

            def chosen(label: Any) -> None:
                self.show_diagram(p, diagrams.er_diagram(apps, label))

            window = self.ctx.window
            if window is not None and items:
                window.quick_panel(
                    items, lambda item: chosen(item.payload), placeholder="Models of app…"
                )
            elif window is not None:
                window.status_message("Django: no models")

        self.run(self.get_models(p, cfg), done, what="models")

    def cmd_show_migration_graph(self, c: api.CommandContext, app: str | None = None) -> None:
        """Draw the migrations of an app as a Mermaid graph in the diagram pane:
        dependencies, squashed migrations, and — after Django: Check Applied Migrations —
        which are applied."""
        p = self.project()
        if p is None:
            return
        cfg = self.config()

        def done(apps: list[dict[str, Any]]) -> None:
            self.choose_migration_app(p, apps, app)

        self.run(self.get_migrations(p, cfg), done, what="migrations")

    def choose_migration_app(
        self, p: Project, apps: list[dict[str, Any]], app: str | None, *, first: str | None = None
    ) -> None:
        window = self.ctx.window
        if app is not None:
            if not any(a.get("label") == app for a in apps):
                if window is not None:
                    window.status_message(f"Django: no migrations in app {app!r}")
                return
            self.show_diagram(p, diagrams.migration_graph(apps, app, p.applied))
            return
        mine = self.own_apps(p, apps)
        pending = diagrams.pending(apps, p.applied) if p.applied is not None else {}
        ordered = sorted(
            apps,
            key=lambda a: (
                a.get("label") != first,
                a.get("label") not in mine,
                a.get("label") not in pending,
                a.get("label"),
            ),
        )
        items = []
        for a in ordered:
            label = str(a.get("label"))
            hint = f"{len(a.get('migrations', []))} migrations"
            if label in pending:
                hint += f" · {len(pending[label])} not applied"
            if label not in mine:
                hint += " · third-party"
            items.append(api.QuickItem(label, hint, label))
        if window is None:
            return
        if not items:
            window.status_message("Django: no migrations")
            return
        window.quick_panel(
            items,
            lambda item: self.show_diagram(
                p, diagrams.migration_graph(apps, str(item.payload), p.applied)
            ),
            placeholder="Migrations of app…",
        )

    def cmd_check_applied_migrations(self, c: api.CommandContext) -> None:
        """Read which migrations are applied — the only time the plugin connects to the
        database (django_map.database; read only) — and show the migration graph with
        applied / not applied ones marked."""
        p = self.project()
        if p is None:
            return
        cfg = self.config()

        async def work() -> tuple[Any, list[dict[str, Any]]]:
            await self.ensure(p, cfg)
            if p.mode != "live":
                raise LiveOnly(
                    "the applied migrations need the project's Django"
                    + (f" (static mode: {p.reason})" if p.reason else " (static mode)")
                )
            applied = await self.call(p, cfg, "applied_migrations", {"database": cfg.database})
            return applied, await self.get_migrations(p, cfg)

        def done(result: tuple[Any, list[dict[str, Any]]]) -> None:
            answer, apps = result
            window = self.ctx.window
            answer = answer if isinstance(answer, dict) else {}
            p.applied = {(str(a), str(n)) for a, n in answer.get("applied", [])}
            pending = diagrams.pending(apps, p.applied)
            mine = self.own_apps(p, apps)
            pending = dict(sorted(pending.items(), key=lambda kv: (kv[0] not in mine, kv[0])))
            n = sum(len(v) for v in pending.values())
            db = answer.get("database", cfg.database)
            if answer.get("missing"):
                text = (
                    f"database {db}: the file {answer['missing']} does not exist — nothing applied"
                )
            elif not answer.get("table_exists", True):
                text = f"database {db}: no django_migrations table — nothing applied"
            elif n:
                text = (
                    f"database {db}: {n} migrations not applied ("
                    + ", ".join(f"{k}: {len(v)}" for k, v in pending.items())
                    + ")"
                )
            else:
                text = f"database {db}: every migration is applied"
            if window is not None:
                window.status_message(f"Django: {text}", 10.0)
            first = next((a for a in pending if a in mine), None)
            self.choose_migration_app(p, apps, None, first=first)

        def failed(e: BaseException) -> None:
            if c.window is not None:
                c.window.show_error(f"Django: Check Applied Migrations: {describe_error(e)}")

        self.run(work(), done, what="applied migrations", on_error=failed)

    # == templates and views =====================================================================
    def cmd_views_using_template(self, c: api.CommandContext, name: str | None = None) -> None:
        """List the views that render this template (the template file of this tab, or the
        template name at the caret) and open the one you pick."""
        p = self.project()
        view = c.view or (c.window.active_view() if c.window is not None else None)
        if p is None:
            return
        cfg = self.config()
        if name is None and view is not None:
            sel = view.selections()
            ref = self.ref_at(view, sel[0].b) if sel else None
            if ref is not None and ref.kind == "template":
                name = ref.name
        path = view.path if view is not None else None

        async def work() -> tuple[str | None, list[dict[str, Any]]]:
            await self.ensure(p, cfg)
            wanted = name
            if wanted is None and path is not None and p.info is not None:
                dirs = [p.local(d.get("dir")) for d in p.info.get("template_dirs", [])]
                wanted = template_name_for(str(path), [str(d) for d in dirs if d is not None])
            if wanted is None:
                return None, []
            result = await self.call(p, cfg, "views_using_template", {"name": wanted})
            return wanted, list(result.get("views", [])) if isinstance(result, dict) else []

        def done(result: tuple[str | None, list[dict[str, Any]]]) -> None:
            wanted, views = result
            window = self.ctx.window
            if wanted is None:
                if window is not None:
                    window.status_message(
                        "Django: not a template of the project (no template name at the caret)"
                    )
                return
            items = [
                api.QuickItem(
                    str(v.get("view")),
                    f"{v.get('via')} · {p.shown(v.get('file'))}:{v.get('line')}",
                    v,
                )
                for v in views
            ]

            def chosen(v: Any) -> None:
                self.open_at(p, v.get("file"), v.get("line"))

            self.pick(
                items, chosen, placeholder=f"Views using {wanted}…", empty=f"no view uses {wanted}"
            )

        self.run(work(), done, what="views using the template")

    def cmd_template_of_view(self, c: api.CommandContext) -> None:
        """Open the template of the view at the caret (render(…), template_name, the
        default name of a class-based view)."""
        p = self.project()
        view = c.view or (c.window.active_view() if c.window is not None else None)
        if p is None or view is None or view.syntax != "python":
            if c.window is not None:
                c.window.status_message("Django: put the caret in a view (a Python file)")
            return
        cfg = self.config()
        text = view.text()
        sel = view.selections()
        line = view.line_of(sel[0].b if sel else 0) + 1
        path = view.path

        async def work() -> tuple[str | None, list[dict[str, Any]]]:
            found = await asyncio.to_thread(enclosing_view, text, line)
            if found is None:
                return None, []
            names = list(found.templates)
            await self.ensure(p, cfg)
            if not names and found.kind == "class" and p.mode == "live" and path is not None:
                rel = p.paths.relative(path) if p.paths is not None else None
                if rel is not None:
                    r = await self.call(
                        p, cfg, "view_templates", {"rel": rel, "qualname": found.qualname}
                    )
                    names = [str(n) for n in (r.get("names", []) if isinstance(r, dict) else [])]
            return found.qualname, [await self.get_template(p, cfg, n) for n in names]

        def done(result: tuple[str | None, list[dict[str, Any]]]) -> None:
            qualname, templates = result
            window = self.ctx.window
            if qualname is None:
                if window is not None:
                    window.status_message("Django: no view (class or function) at the caret")
                return
            found = [t for t in templates if t.get("path")]
            missing = [str(t.get("name")) for t in templates if not t.get("path")]
            if not found and window is not None:
                window.status_message(
                    f"Django: {qualname}: "
                    + (
                        f"template {', '.join(missing)} not found"
                        if missing
                        else "no template found"
                    )
                    + (" (static mode)" if p.is_static else ""),
                    8.0,
                )
                return
            items = [api.QuickItem(str(t.get("name")), p.shown(t.get("path")), t) for t in found]
            self.pick(
                items,
                lambda t: self.open_at(p, t.get("path"), 1),
                placeholder=f"Templates of {qualname}…",
                empty="no template",
            )

        self.run(work(), done, what="the template of the view")


def describe_start(e: api.BackendError) -> str:
    """Why the live backend could not read the project (shown as the static-mode reason)."""
    if e.code == START_FAILED:
        return e.message  # no project Python …
    if e.code == SETUP_FAILED:
        return e.message
    if e.code == NO_DJANGO:
        return "Django is not installed in the project's Python"
    if e.code == DATABASE_BLOCKED:
        return e.message
    if e.code == NO_SETTINGS:
        return e.message
    if e.code == BACKEND_CRASHED:
        return f"the project's Python crashed: {e.message}"
    return e.message


def describe_error(e: BaseException) -> str:
    if isinstance(e, TimeoutError):
        return "no answer in time (django_map.request_timeout)"
    if isinstance(e, api.BackendError):
        return e.message
    return str(e) or type(e).__name__


async def _quiet(coro: Coroutine[Any, Any, Any]) -> None:
    with contextlib.suppress(Exception):
        await coro


PLUGIN: DjangoMap | None = None


def activate(ctx: api.PluginContext) -> None:
    global PLUGIN
    PLUGIN = DjangoMap(ctx)
    PLUGIN.activate()


def deactivate() -> None:
    global PLUGIN
    PLUGIN = None
