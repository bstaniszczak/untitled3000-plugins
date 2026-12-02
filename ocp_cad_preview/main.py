"""OCP CAD Preview: a live 3D preview for CadQuery and build123d scripts (plugin API 1.3).

This part runs inside the editor and imports only the standard library and
``untitled3000.api``. Every script run, tessellation, pick, measurement and export happens
in the plugin's **backend** (``backend/server.py``), a warm process in the *project's*
Python environment — so the project's own CadQuery / build123d and its jig modules are used,
and a script that hangs or crashes never touches the editor.

Surfaces (each one can be shown / hidden):

* the **3D preview** of a Python tab — a preview provider (``side``, ``toggle``: Edit /
  Preview or side by side, like Markdown) with three-cad-viewer (``web/viewer.html``,
  vendored, exact version pin, wrapped by ``web/tcv_adapter.js``);
* panes (web panes, dockable, in the *View* menu): **Objects**, **Inspector**,
  **Variables**, **Console**, **Log** (+ Problems);
* commands ``cad.*`` (run, the viewer's views and modes, export, screenshot, show / hide of
  each pane) and settings ``ocp_cad_preview.*``.

Picking follows three-cad-viewer's own model: a click in the viewer's tree (or the Objects
pane) selects an object (its ``show_object`` line), a double click in 3D identifies a face /
edge (info + verified selector hints), the Select tool collects several, the measure tools
show the mesh value at once and the backend's exact one when it arrives.

API 1.3: the preview applies only to Python files that import cadquery / build123d (a
content condition); run errors are diagnostics (``ctx.diagnostics("cad")``: squiggle,
Problems, F8) with the backend's paths mapped (``Backend.local_path``); the script runs
again when it or a project module it imported changes on disk (``ctx.watch``); *CAD: Debug
Script* runs it under the editor's debugger and shows, at every stop, what it showed so far
plus the stopped frame's CAD locals (``debugging.py``, ``backend/debughost.py``); exports and
screenshots use the system's save dialog, screenshots come as blobs; the panes get data only
while they are visible, and they follow the active tab: hidden while a tab that is not a CAD
script is the active one (``panes.py``).

The message protocol between this module and the pages is described in
``ocp_cad_preview/README.md`` (section *Development*).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import shutil
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from untitled3000 import api
from untitled3000.api.backend import (
    BACKEND_CRASHED,
    BACKEND_STOPPED,
    REQUEST_CANCELLED,
    START_FAILED,
)

from . import debugging
from . import params as cadparams
from .debugging import DebugCallError
from .exports import (
    FORMATS,
    PNG_FILTERS,
    check_png,
    default_path,
    export_filters,
    format_of,
    screenshot_id,
    screenshot_name,
    with_suffix,
    write_file,
)
from .model import RunState, log_line
from .panes import HEAD_CHARS, PaneMemory, is_cad_head
from .params import Param, apply_overrides, clean_overrides, coerce, find_parameters
from .scripts import (
    CAD_CONTENT,
    TEMPLATES,
    detect_library,
    error_summary,
    identifier_at,
    map_paths,
    problem_frames,
    same_file,
    summarize_names,
)
from .settings import PANES, Settings

NAME = "ocp_cad_preview"
SYNTAX = "python"
PROVIDER = "viewer"
RUNNING_KEY = f"{NAME}.running"
OBJECT_KEY = "cad_object"
DIAGNOSTICS = "cad"
AUTORELOAD_DEBOUNCE_MS = 300
# ctx.storage / ctx.project_storage keys
PANES_OPENED = "panes_opened"  # the panes of auto_open_panes were opened once (ever)
HIDDEN_BY_TAB = "hidden_by_tab"  # the panes hidden while another tab is active (per project)
EXPORT_FOLDER = "export_folder"
EXPORT_FORMAT = "export_format"
SCREENSHOT_FOLDER = "screenshot_folder"
PANE_TITLES = {
    "objects": "CAD Objects",
    "inspector": "CAD Inspector",
    "variables": "CAD Variables",
    "console": "CAD Console",
    "log": "CAD Log",
    "parameters": "CAD Parameters",
}
REQUEST_TIMEOUT_S = 60.0
CONSOLE_TIMEOUT_S = 120.0
NOT_RUN_UNTRUSTED = "Not run: the file is outside a trusted folder — use CAD: Run to run it once"
NOT_CAD = "CAD: not a CadQuery / build123d script (no import of either)"
# the panes follow the active tab (panes.py): activations in a burst (tabs closed one after
# another, a restored session) are acted on once, this long after the last one
FOLLOW_DELAY_S = 0.1
# after hiding the panes, panes that come on screen this soon were stacked behind them in a
# dock (WebSurface.visible means on screen): they are hidden too
SWEEP_S = 0.5

# the backend's own error codes (backend/server.py)
NO_RUN = 2001
BAD_REQUEST = 2002
NO_LIBRARY = 2003
EXPORT_FAILED = 2004

#: commands that become an action of the 3D page (``{"kind": "action", "action": …}``)
VIEW_ACTIONS: dict[str, str] = {
    "cad.view_fit": "fit",
    "cad.view_reset": "reset",
    "cad.view_iso": "iso",
    "cad.view_top": "top",
    "cad.view_bottom": "bottom",
    "cad.view_front": "front",
    "cad.view_back": "rear",
    "cad.view_left": "left",
    "cad.view_right": "right",
    "cad.toggle_projection": "toggle_ortho",
    "cad.toggle_grid": "toggle_grid",
    "cad.toggle_axes": "toggle_axes",
    "cad.toggle_sections": "toggle_clipping",
    "cad.tool_distance": "tool_distance",
    "cad.tool_properties": "tool_properties",
    "cad.tool_select": "tool_select",
}
#: commands that set the global display mode (None: every object its own)
MODE_COMMANDS: dict[str, str | None] = {
    "cad.mode_shaded": "shaded",
    "cad.mode_wireframe": "wireframe",
    "cad.mode_transparent": "transparent",
    "cad.mode_per_object": None,
}


@dataclass
class Tab:
    """What the plugin knows about one Python tab with a CAD preview."""

    view: api.View
    state: RunState = field(default_factory=RunState)
    page: ViewerPage | None = None
    backend: api.Backend | None = None
    running: bool = False
    rerun: bool = False
    rerun_force: bool = False  # the queued rerun was asked for (CAD: Run), not automatic
    token: int = 0
    run_text: str = ""
    run_file: str = ""
    run_started: float = 0.0
    not_cad: bool = False
    page_info: dict[str, Any] = field(default_factory=dict)  # the page's hello (WebGL …)
    rendered: dict[str, Any] = field(default_factory=dict)  # the page's last "rendered"
    probe: dict[str, Any] = field(default_factory=dict)  # the page's last "probe" (tests)
    imports: list[str] = field(default_factory=list)  # the project modules the last run used
    watch: api.Disposable | None = None  # ctx.watch of the script + imports (autoreload)
    watched: tuple[str, ...] = ()
    problems: list[api.View | str] = field(default_factory=list)  # where diagnostics are
    debug: DebugRun | None = None  # CAD: Debug Script, while its session lives
    params: list[Param] = field(default_factory=list)  # the script's (CAD Parameters)
    overrides: dict[str, Any] = field(default_factory=dict)  # their values for the runs

    @property
    def title(self) -> str:
        path = self.view.path if self.view.is_alive else None
        return path.name if path is not None else "untitled"


@dataclass
class DebugRun:
    """A debug session of a tab's script (*CAD: Debug Script*)."""

    session: api.DebugSession
    out: str | None  # the folder the debuggee writes its answers to
    seq: int = 0  # the stops so far
    place: str = ""  # where it stopped last ("part.py:12")
    cad: list[str] = field(default_factory=list)  # the last snapshot's CAD variables
    rows: list[dict[str, Any]] = field(default_factory=list)  # the last stop's variables


class ViewerPage(api.PreviewSession):
    """The 3D preview of one tab (the preview provider's session)."""

    def __init__(self, plugin: CadPreview, view: api.View, surface: api.WebSurface) -> None:
        self.plugin = plugin
        self.view = view
        self.surface = surface
        self.tab = plugin.tab(view)
        self.tab.page = self
        self.showing = False
        surface.on_message(self.from_page)
        surface.on_blob(plugin.blob_received)
        plugin.page_created(self.tab)

    def post(self, message: dict[str, Any]) -> bool:
        try:
            self.surface.post(message)
        except (TypeError, ValueError) as e:
            self.plugin.ctx.log.warning(f"CAD preview: message not sent ({e})")
            return False
        return True

    def from_page(self, msg: Any) -> None:
        if isinstance(msg, dict):
            self.plugin.viewer_message(self.tab, msg)

    def saved(self, view: api.View) -> None:
        self.plugin.on_saved(self.tab)

    def text_changed(self, view: api.View) -> None:
        self.plugin.on_text_changed(self.tab)

    def shown(self) -> None:
        self.showing = True
        self.plugin.focus_tab(self.tab)

    def hidden(self) -> None:
        self.showing = False

    def dispose(self) -> None:
        if self.tab.page is self:
            self.tab.page = None
        if not self.view.is_alive:
            self.plugin.forget(self.tab)
        else:
            self.plugin.update_watch(self.tab)  # no preview: no autoreload


class CadPreview:
    def __init__(self, ctx: api.PluginContext) -> None:
        self.ctx = ctx
        self.tabs: dict[int, Tab] = {}
        self.current: Tab | None = None
        self.panes: dict[str, api.WebSurface] = {}
        self.auto_opened = False
        self.screenshots: dict[int, tuple[Tab, Path]] = {}
        self.provider: api.PreviewProvider | None = None
        self.problems: api.DiagnosticCollection | None = None
        self.inspected: tuple[Tab, dict[str, Any]] | None = None  # the Inspector's last frames
        self.memory = PaneMemory()
        self.memory_root: Path | None = None  # the project whose memory it is
        self.following = True
        self._ids = itertools.count(1)
        self._watched: set[int] = set()
        self._follow_token = 0
        self._follow_task: api.Task | None = None
        self._sweep_until = 0.0
        self._memory_loaded = False

    # == setup ===================================================================================
    def activate(self) -> None:
        ctx = self.ctx
        commands: dict[str, Callable[..., None]] = {
            "cad.run": self.cmd_run,
            "cad.debug": self.cmd_debug,
            "cad.cancel": self.cmd_cancel,
            "cad.show_preview": self.cmd_show_preview,
            "cad.export": self.cmd_export,
            "cad.screenshot": self.cmd_screenshot,
            "cad.inspect_at_caret": self.cmd_inspect_at_caret,
            "cad.clear": self.cmd_clear,
            "cad.new_script": self.cmd_new_script,
            "cad.write_parameters": self.cmd_write_parameters,
            "cad.reset_parameters": self.cmd_reset_parameters,
        }
        for cid in VIEW_ACTIONS:
            commands[cid] = self._view_command(cid)
        for cid in MODE_COMMANDS:
            commands[cid] = self._mode_command(cid)
        for pane in PANES:
            commands[f"cad.toggle_{pane}"] = self._pane_command(pane)
        for cid, fn in commands.items():
            ctx.commands.register(cid, fn)
        self.provider = ctx.preview_provider(
            PROVIDER,
            title="3D",
            entry="web/viewer.html",
            syntaxes=[SYNTAX],
            placement="side",
            mode="toggle",
            factory=lambda view, surface: ViewerPage(self, view, surface),
            debounce_ms=500,
            content=CAD_CONTENT,  # only Python files that import cadquery / build123d
        )
        self.problems = ctx.diagnostics(DIAGNOSTICS)
        for pane, title in PANE_TITLES.items():
            surface = ctx.web_pane(pane, title=title, entry=f"web/{pane}.html")
            surface.on_message(lambda msg, pane=pane: self.pane_message(pane, msg))
            surface.on_visible(lambda visible, pane=pane: self.pane_visible(pane, visible))
            self.panes[pane] = surface
        ctx.events.on("view_activated", self.on_view_activated)
        ctx.events.on("settings_changed", self.on_settings_changed)
        self.load_memory()
        self.following = self.settings().panes_follow_tab
        window = ctx.window
        active = window.active_view() if window is not None else None
        if active is not None:  # the tab that started the plugin: no activation may follow
            self.follow_tab(active)

    # == settings ================================================================================
    def settings(self) -> Settings:
        return Settings.read(lambda key, default: self.ctx.settings.get_own(key, default))

    def on_settings_changed(self, event: api.Event) -> None:
        if any(k == NAME or k.startswith(f"{NAME}.") for k in event.keys):
            settings = self.settings()
            config = {"kind": "config", "config": settings.viewer_config()}
            for tab in list(self.tabs.values()):
                self.post_page(tab, config)
                self.update_watch(tab)
            if settings.panes_follow_tab != self.following:
                self.following = settings.panes_follow_tab
                self.follow_switched()

    # == tabs ====================================================================================
    def tab(self, view: api.View) -> Tab:
        tab = self.tabs.get(view.id)
        if tab is None:
            tab = self.tabs[view.id] = Tab(view)
        return tab

    def forget(self, tab: Tab) -> None:
        if self.tabs.get(tab.view.id) is tab:
            del self.tabs[tab.view.id]
        if self.current is tab:
            self.current = None
        if tab.watch is not None:
            tab.watch.dispose()
            tab.watch, tab.watched = None, ()
        self.clear_problems(tab)

    def gc(self) -> None:
        for tab in [t for t in self.tabs.values() if not t.view.is_alive]:
            self.forget(tab)

    def on_view_activated(self, event: api.Event) -> None:
        self.gc()
        view = event.view
        self.follow_tab(view)  # None: no editor tab is the active one
        if view is None or not view.is_alive:
            return
        tab = self.tabs.get(view.id)
        if tab is not None and tab is not self.current and (tab.page or tab.state.runs):
            self.focus_tab(tab)

    def focus_tab(self, tab: Tab) -> None:
        """``tab`` becomes the one the panes show."""
        if self.current is tab:
            return
        self.current = tab
        for pane in PANES:
            self.snapshot(pane)

    def page_created(self, tab: Tab) -> None:
        self.current = tab
        if self.is_cad(tab.view):
            self.follow_if_active(tab.view)
            self.auto_open_panes()
        for pane in PANES:
            self.snapshot(pane)
        self.update_watch(tab)

    def auto_open_panes(self) -> None:
        """The panes of ``auto_open_panes`` open the first time a CAD preview is ever shown
        (remembered in ``ctx.storage``: closed panes stay closed afterwards)."""
        if self.auto_opened:
            return
        self.auto_opened = True
        storage = self.ctx.storage
        if storage.get(PANES_OPENED, False):
            return
        self.load_memory()
        if self.following and self.memory.hidden:  # they come back as the user had them
            storage.set(PANES_OPENED, True)
            return
        panes = self.settings().auto_open_panes
        for pane in panes:
            surface = self.panes.get(pane)
            if surface is not None and not surface.visible:
                self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.{pane}"})
        if panes:
            storage.set(PANES_OPENED, True)

    def view_of(self, c: api.CommandContext, *, quiet: bool = False) -> api.View | None:
        view = c.view or (c.window.active_view() if c.window is not None else None)
        current = self.current
        if (
            (view is None or view.syntax != SYNTAX)
            and current is not None
            and current.view.is_alive
        ):
            view = current.view
        if view is None or view.syntax != SYNTAX:
            if not quiet:
                self.status("CAD: no Python tab")
            return None
        return view

    def tab_of(self, c: api.CommandContext, *, cad: bool = True) -> Tab | None:
        """The tab a command acts on; with ``cad`` only a CadQuery / build123d script (else
        the status bar says it is none)."""
        view = self.view_of(c)
        if view is None:
            return None
        if cad and detect_library(view.text()) is None:
            self.status(NOT_CAD)
            return None
        return self.tab(view)

    # == the panes follow the active tab =========================================================
    def is_cad(self, view: api.View) -> bool:
        """``view`` is a CadQuery / build123d script: Python whose start imports either (the
        preview provider's content condition)."""
        if view.syntax != SYNTAX:
            return False
        length = view.length()
        head = view.text() if length <= HEAD_CHARS else view.substr(api.Region(0, HEAD_CHARS))
        return is_cad_head(head)

    def follow_tab(self, view: api.View | None) -> None:
        """``view`` became the active tab (None: no editor tab): the panes follow it a moment
        later — the last of a burst of activations counts."""
        if not self.following:
            return
        self._follow_token += 1
        token = self._follow_token
        if self._follow_task is not None:
            self._follow_task.cancel()
        self._follow_task = self.ctx.run_async(
            asyncio.sleep(FOLLOW_DELAY_S), on_done=lambda _r: self.follow_now(token, view)
        )

    def follow_now(self, token: int, view: api.View | None) -> None:
        if token != self._follow_token or not self.following:
            return
        self._follow_task = None
        if view is not None and not view.is_alive:
            return  # closed meanwhile: the tab that took its place is activated too
        self.load_memory()
        hide, show = self.memory.switch(view is not None and self.is_cad(view), self.shown())
        self.toggle_panes(hide + show)
        if show:  # the panes as the user had them: no auto-open on top
            self.auto_opened = True
            self.ctx.storage.set(PANES_OPENED, True)
        if hide:
            self._sweep_until = time.monotonic() + SWEEP_S
            self.sweep()
        if hide or show:
            self.save_memory()

    def sweep(self) -> None:
        """Panes that came on screen when the ones in front of them were hidden (stacked in
        one dock): hidden too, while another tab is the active one."""
        for _ in PANES:
            more = self.memory.hide_too(self.shown())
            if not more:
                return
            self.toggle_panes(more)
            self.save_memory()

    def follow_switched(self) -> None:
        """``panes_follow_tab`` was switched on (the active tab counts from now on) or off
        (the panes it hid come back)."""
        if self.following:
            self.memory.cad = None
            window = self.ctx.window
            self.follow_tab(window.active_view() if window is not None else None)
            return
        self._follow_token += 1  # a pending follow does nothing
        self.toggle_panes(self.memory.forget(self.shown()))
        self.save_memory()

    def follow_if_active(self, view: api.View) -> None:
        """``view`` may have become a CAD script (its first run, its preview): the panes
        follow when it is the active tab."""
        window = self.ctx.window
        active = window.active_view() if window is not None else None
        if active is not None and active.id == view.id and self.memory.cad is not True:
            self.follow_tab(view)

    def shown(self) -> list[str]:
        return [p for p, s in self.panes.items() if s.visible]

    def toggle_panes(self, panes: list[str]) -> None:
        for pane in panes:
            self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.{pane}"})

    def memory_storage(self) -> tuple[api.Storage, Path | None]:
        """Where the memory is kept: with the active project (its layout is the project's),
        else globally."""
        window = self.ctx.window
        root = window.project_root if window is not None else None
        storage = self.ctx.project_storage if root is not None else None
        return (storage, root) if storage is not None else (self.ctx.storage, None)

    def load_memory(self) -> None:
        """The memory of the active project (once per project: the window may switch)."""
        storage, root = self.memory_storage()
        if self._memory_loaded and root == self.memory_root:
            return
        self._memory_loaded = True
        self.memory_root = root
        self.memory = PaneMemory.load(storage.get(HIDDEN_BY_TAB))

    def save_memory(self) -> None:
        storage, _root = self.memory_storage()
        try:
            storage.set(HIDDEN_BY_TAB, list(self.memory.hidden))
        except (TypeError, ValueError) as e:
            self.ctx.log.warning(f"CAD panes: not remembered ({e})")

    # == messages to the pages ==================================================================
    def status(self, text: str, timeout: float = 6.0) -> None:
        window = self.ctx.window
        if window is not None:
            window.status_message(text, timeout)

    def post_page(self, tab: Tab, msg: dict[str, Any]) -> bool:
        return tab.page.post(msg) if tab.page is not None else False

    def post_pane(self, pane: str, msg: dict[str, Any]) -> None:
        """A message to a pane — only while it is visible: a hidden pane gets a fresh
        snapshot when it is shown (``pane_visible``)."""
        surface = self.panes.get(pane)
        if surface is None or not surface.visible:
            return
        try:
            surface.post(msg)
        except (TypeError, ValueError) as e:
            self.ctx.log.warning(f"CAD {pane}: message not sent ({e})")

    def pane_visible(self, pane: str, visible: bool) -> None:
        if visible and self.following and time.monotonic() < self._sweep_until:
            self.sweep()  # stacked behind a pane that was just hidden
            if not self.panes[pane].visible:
                return
        if visible:
            self.snapshot(pane)

    def snapshot(self, pane: str) -> None:
        """Everything ``pane`` shows, for the current tab."""
        tab = self.current
        state = tab.state if tab is not None else RunState()
        title = tab.title if tab is not None else ""
        if tab is not None and tab.debug is not None:
            title = f"{title} — debugging" + (f" at {tab.debug.place}" if tab.debug.place else "")
        if pane == "objects":
            self.post_pane(pane, state.objects_message(title))
        elif pane == "variables":
            self.post_pane(
                pane,
                {**state.variables_message(title), "debug": tab is not None and bool(tab.debug)},
            )
        elif pane == "log":
            self.post_pane(
                pane, {"kind": "log", "title": title, "reset": True, "lines": list(state.log)}
            )
            self.post_pane(pane, {"kind": "problems", "problems": state.problems()})
        elif pane == "parameters":
            self.post_pane(pane, self.parameters_message(tab))
        elif pane in ("console", "inspector"):
            self.post_pane(
                pane,
                {
                    "kind": "context",
                    "title": title,
                    "run": state.run,
                    "ready": state.run is not None,
                },
            )
            last = self.inspected
            if pane == "inspector" and last is not None and last[0] is tab:
                self.post_pane(pane, last[1])  # what it showed before it was hidden

    def log(self, tab: Tab, level: str, message: str) -> None:
        line = log_line(level, message)
        tab.state.log.append(line)
        self.log_lines(tab, [line])

    def log_lines(self, tab: Tab, lines: list[dict[str, Any]]) -> None:
        if lines and tab is self.current:
            self.post_pane("log", {"kind": "log", "reset": False, "lines": lines})

    # == the backend =============================================================================
    def backend(self, tab: Tab) -> api.Backend:
        backend = self.ctx.backend("main", env="project")
        tab.backend = backend
        if id(backend) not in self._watched:
            self._watched.add(id(backend))
            backend.on_state(lambda state, b=backend: self.on_backend_state(b, state))
        return backend

    def on_backend_state(self, backend: api.Backend, state: str) -> None:
        if state == "crashed":
            for tab in self.tabs.values():
                if tab.backend is backend and tab.running:
                    self.log(tab, "error", "The CAD backend crashed; it restarts with the next run")

    @staticmethod
    def describe_error(e: BaseException) -> str:
        if isinstance(e, TimeoutError):
            return "no answer in time"
        if isinstance(e, api.BackendError):
            if e.code == START_FAILED:
                return f"the project's Python could not start the CAD backend: {e.message}"
            if e.code == NO_LIBRARY:
                return (
                    "neither CadQuery nor build123d can be imported in the project's Python "
                    f"environment ({e.message})"
                )
            if e.code == NO_RUN:
                return "run the script first (the last run is gone)"
            if e.code == BACKEND_STOPPED:
                return "stopped (the CAD backend was restarted)"
            if e.code == BACKEND_CRASHED:
                return f"the CAD backend crashed: {e.message}"
            if e.code == REQUEST_CANCELLED:
                return "cancelled"
            return e.message
        return str(e) or type(e).__name__

    def request(
        self,
        tab: Tab,
        method: str,
        params: dict[str, Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[BaseException], None] | None = None,
        *,
        timeout: float | None = REQUEST_TIMEOUT_S,
    ) -> None:
        backend = tab.backend or self.backend(tab)

        def failed(e: BaseException) -> None:
            if on_error is not None:
                on_error(e)
            else:
                self.log(tab, "error", f"{method}: {self.describe_error(e)}")
                self.status(f"CAD: {method} failed — {self.describe_error(e)}")

        self.ctx.run_async(
            backend.request(method, params, timeout=timeout), on_done=on_done, on_error=failed
        )

    # == running =================================================================================
    def cmd_run(self, c: api.CommandContext) -> None:
        """Run the script of this tab now (also unsaved changes) and show what it shows."""
        view = self.view_of(c)
        if view is None:
            return
        tab = self.tab(view)
        if tab.debug is not None:
            self.status("CAD: the script runs under the debugger (Debug: Stop first)")
            return
        self.run(tab, force=True)
        if (tab.page is None or not tab.page.showing) and not tab.not_cad:
            self.show_preview(view)

    def cmd_show_preview(self, c: api.CommandContext) -> None:
        """Show the 3D preview next to the editor of this Python tab."""
        view = self.view_of(c)
        if view is not None:
            tab = self.tab(view)
            if tab.page is None or not tab.page.showing:
                self.show_preview(view)

    def show_preview(self, view: api.View) -> None:
        # side by side, like View: Toggle Side-by-Side Preview
        if self.provider is not None and self.provider.show(view, layout="split"):
            return
        window = self.ctx.window
        active = window.active_view() if window is not None else None
        if active is not None and active.id == view.id:
            self.ctx.commands.execute("view.toggle_preview_layout")

    def on_saved(self, tab: Tab) -> None:
        if self.settings().run_on_save and tab.debug is None:
            self.run(tab)

    def on_text_changed(self, tab: Tab) -> None:
        if tab.not_cad and tab.view.is_alive and detect_library(tab.view.text()) is not None:
            tab.not_cad = False
            self.post_page(tab, {"kind": "not_cad", "on": False})
            self.follow_if_active(tab.view)

    def run(self, tab: Tab, *, force: bool = False, text: str | None = None) -> None:
        """Run the tab's script (``text``: instead of the tab's — the file as another program
        wrote it)."""
        view = tab.view
        if not view.is_alive or tab.debug is not None:
            return
        if not force and not self.auto_run_allowed(view):
            self.not_run_untrusted(tab)
            return
        text = view.text() if text is None else text
        library = detect_library(text)
        if library is None:
            tab.not_cad = True
            self.post_page(
                tab,
                {
                    "kind": "not_cad",
                    "on": True,
                    "message": "This is not a CadQuery / build123d script: it imports "
                    "neither cadquery nor build123d, so it is not run.",
                },
            )
            if force:
                self.status(NOT_CAD)
            return
        tab.not_cad = False
        self.follow_if_active(view)
        if tab.running:
            tab.rerun = True
            tab.rerun_force = tab.rerun_force or force
            return
        settings = self.settings()
        root = self.project_root(view)
        path = view.path
        file = str(path) if path is not None else str(root / "untitled.py")
        tab.token += 1
        token = tab.token
        tab.running, tab.rerun = True, False
        tab.run_text, tab.run_file, tab.run_started = text, file, time.monotonic()
        tab.state.begin()
        # the CAD Parameters pane's values: the literals replaced in the text that runs
        tab.params = find_parameters(text)
        tab.overrides = clean_overrides(tab.params, tab.overrides)
        changed = ""
        if tab.overrides:
            text = apply_overrides(text, tab.params, tab.overrides)
            values = ", ".join(f"{k}={cadparams.code(v)}" for k, v in tab.overrides.items())
            changed = f" with {values}"
        self.ctx.set_context(RUNNING_KEY, True, view=view)
        self.post_page(tab, tab.state.page_status(f"Running {tab.title}…"))
        self.log(tab, "info", f"Run {tab.title} ({library}){changed}")
        self.focus_tab(tab)
        if tab is self.current:
            self.snapshot("parameters")
        backend = self.backend(tab)

        def progress(value: Any) -> None:
            if token == tab.token:
                line = tab.state.progress(value)
                if line is not None:
                    self.log_lines(tab, [line])

        self.ctx.run_async(
            backend.request(
                "run",
                {
                    # the backend's own paths (WSL, a container: Backend.remote_path)
                    "file": backend.remote_path(file) or file,
                    "text": text,
                    "root": backend.remote_path(root) or str(root),
                    "settings": settings.run_settings(),
                },
                timeout=settings.run_timeout or None,
                on_progress=progress,
            ),
            on_done=lambda result: self.finished(tab, token, result),
            on_error=lambda e: self.run_failed(tab, token, e),
        )

    def auto_run_allowed(self, view: api.View) -> bool:
        """May the plugin run the file on its own (first preview, on save, autoreload)? Only
        when the editor trusts its folder (0.6.0, ``ctx.is_trusted``); an older editor has no
        trust, so only a file inside the project folder (or not yet saved) counts. A file
        opened from elsewhere runs only through *CAD: Run*, once."""
        path = view.path
        is_trusted = getattr(self.ctx, "is_trusted", None)
        if is_trusted is not None:
            try:
                return bool(is_trusted(path))
            except Exception:
                return False
        if path is None:
            return True
        window = self.ctx.window
        root = view.project_root or (window.project_root if window is not None else None)
        if root is None:
            return False
        try:
            Path(path).resolve().relative_to(Path(root).resolve())
        except (ValueError, OSError):
            return False
        return True

    def not_run_untrusted(self, tab: Tab) -> None:
        text = NOT_RUN_UNTRUSTED
        self.log(tab, "info", f"{tab.title}: {text}")
        self.post_page(tab, tab.state.page_status(text))
        self.status(f"CAD: {text}")

    def project_root(self, view: api.View) -> Path:
        """The folder a script runs in: its project's, else its own, else the home."""
        root = view.project_root
        if root is None:
            window = self.ctx.window
            root = window.project_root if window is not None else None
        if root is None:
            root = view.path.parent if view.path is not None else Path.home()
        return root

    def _end_run(self, tab: Tab) -> None:
        tab.running = False
        if tab.view.is_alive:
            self.ctx.set_context(RUNNING_KEY, None, view=tab.view)

    def local_path(self, tab: Tab, remote: str) -> str | None:
        """A backend path (a traceback's, an imported module's) as the editor's."""
        backend = tab.backend
        try:
            local = backend.local_path(remote) if backend is not None else None
        except (TypeError, ValueError):
            local = None
        return str(local) if local is not None else None

    def finished(self, tab: Tab, token: int, result: Any) -> None:
        if token != tab.token:
            return
        self._end_run(tab)
        settings = self.settings()
        first = tab.state.runs == 0
        map_paths(result, lambda remote: self.local_path(tab, remote))
        lines = tab.state.apply(
            result,
            preserve=settings.preserve_properties,
            clear_before=settings.clear_before_run,
        )
        self.log_lines(tab, lines)
        took = _duration(tab.state.duration_ms, tab.run_started)
        state = tab.state
        if state.status == "ok":
            names = [str(o.get("name", "")) for o in state.objects if not o.get("parent")]
            text = (
                f"{len(names)} object{'s' if len(names) != 1 else ''}: {summarize_names(names)}"
                if names
                else "nothing shown (call show_object)"
            )
            self.log(tab, "info", f"Done in {took}: {text}")
            self.status(f"CAD: {tab.title} — {text} ({took})")
            self.post_page(tab, state.page_status(text))
            if tab.page is not None and not self.post_page(
                tab,
                state.page_model(
                    fit=first or settings.fit_automatically, edge_color=settings.edge_color
                ),
            ):
                self.log(tab, "error", "The model is too large for the preview page")
        else:
            summary = error_summary(state.error)
            self.log(tab, "error", summary)
            self.status(f"CAD: {summary}")
            self.post_page(tab, state.page_status(summary))
        if isinstance(result, dict) and isinstance(result.get("imports"), list):
            tab.imports = [str(p) for p in result["imports"] if isinstance(p, str)]
        self.update_watch(tab)
        self.set_problems(tab)
        self.refresh_panes(tab)
        if tab.rerun:
            tab.rerun = False
            self.run(tab, force=tab.rerun_force)
            tab.rerun_force = False

    def run_failed(self, tab: Tab, token: int, e: BaseException) -> None:
        if token != tab.token:
            return
        self._end_run(tab)
        cancelled = isinstance(e, api.BackendError) and e.code in (
            REQUEST_CANCELLED,
            BACKEND_STOPPED,
        )
        if isinstance(e, TimeoutError):
            text = f"The script ran longer than {self.settings().run_timeout:g} s: stopped"
            self.restart_backend(tab)
            cancelled = True
        else:
            text = f"Run failed: {self.describe_error(e)}"
        tab.state.failed(text, cancelled=cancelled)
        self.log(tab, "warning" if cancelled else "error", text)
        self.status(f"CAD: {text}")
        self.post_page(tab, tab.state.page_status(text))
        self.clear_problems(tab)
        self.refresh_panes(tab)
        if tab.rerun and not cancelled:
            tab.rerun = False
            self.run(tab, force=tab.rerun_force)
            tab.rerun_force = False

    def restart_backend(self, tab: Tab) -> None:
        backend = tab.backend
        if backend is not None:
            backend.cancel_all()
            self.ctx.run_async(_quiet(backend.stop()))

    # -- diagnostics ------------------------------------------------------------------------------
    def clear_problems(self, tab: Tab) -> None:
        collection = self.problems
        for target in tab.problems:
            if collection is not None and (not isinstance(target, api.View) or target.is_alive):
                collection.clear(target)
        tab.problems = []

    def set_problems(self, tab: Tab) -> None:
        """The last run's error as diagnostics (``cad``): the innermost frame in the script
        (on its tab) and the innermost one of all when that is in another project file."""
        self.clear_problems(tab)
        state, collection, view = tab.state, self.problems, tab.view
        if collection is None or state.status != "error" or state.error is None:
            return
        summary = error_summary(state.error, 1000)
        code = str(state.error.get("type") or "") or None
        for frame, in_script in problem_frames(state.error, tab.run_file):
            line = int(frame["line"]) - 1
            target: api.View | str
            if in_script:
                if not view.is_alive:
                    continue
                line = min(line, max(view.line_count() - 1, 0))
                # the file (the tab shows them; they can be cleared after it closed), or the
                # untitled tab itself
                target = str(view.path) if view.path is not None else view
                message = summary
            else:
                file = str(frame.get("file") or "")
                if not Path(file).is_absolute():
                    continue
                target = file
                message = f"{summary} (running {tab.title})"
            try:
                collection.set(target, [api.Diagnostic(message, "error", line=line, code=code)])
            except (TypeError, ValueError) as e:
                self.ctx.log.warning(f"CAD: no diagnostic for {target}: {e}")
                continue
            tab.problems.append(target)

    def refresh_panes(self, tab: Tab) -> None:
        if tab is not self.current:
            return
        for pane in ("objects", "variables", "console", "inspector", "parameters"):
            self.snapshot(pane)
        self.post_pane("log", {"kind": "problems", "problems": tab.state.problems()})

    # -- autoreload -------------------------------------------------------------------------------
    def update_watch(self, tab: Tab) -> None:
        """Watch the tab's script and the project modules its last run imported (settings
        ``autoreload``, ``watch_imports``) while its preview is open."""
        settings = self.settings()
        view = tab.view
        want: list[str] = []
        if settings.autoreload and tab.page is not None and view.is_alive and view.path:
            want = [str(view.path), *(tab.imports if settings.watch_imports else [])]
        key = tuple(dict.fromkeys(want))
        if key == tab.watched:
            return
        if tab.watch is not None:
            tab.watch.dispose()
        tab.watch, tab.watched = None, key
        if not key:
            return
        try:
            tab.watch = self.ctx.watch(
                [Path(p) for p in key],
                lambda events, tab=tab: self.on_files_changed(tab, events),
                root=Path(key[0]).parent,
                debounce_ms=AUTORELOAD_DEBOUNCE_MS,
            )
        except (ValueError, OSError) as e:
            tab.watched = ()
            self.log(tab, "warning", f"Autoreload is off for {tab.title}: {e}")

    def on_files_changed(self, tab: Tab, events: Sequence[api.FileEvent]) -> None:
        """Another program changed the script or a module it imported: run it again (the
        editor's own saves come as ``saved``)."""
        view = tab.view
        if not self.settings().autoreload or tab.page is None or not view.is_alive:
            return
        if tab.debug is not None:
            return
        if not self.auto_run_allowed(view):
            self.not_run_untrusted(tab)
            return
        script = str(view.path) if view.path is not None else ""
        changed = [e for e in events if e.kind != "deleted"]
        if not changed:
            return
        mine = [e for e in changed if same_file(str(e.dest or e.path), script)]
        if not mine:
            names = summarize_names(sorted({Path(e.dest or e.path).name for e in changed}))
            self.log(tab, "info", f"{names} changed on disk: running {tab.title} again")
            self.run(tab)
            return
        if view.is_dirty:
            self.log(
                tab, "warning", f"{tab.title} changed on disk but has unsaved changes: not run"
            )
            return
        path = Path(script)

        def read() -> str:
            return path.read_text(encoding="utf-8")

        def got(text: str) -> None:
            self.log(tab, "info", f"{tab.title} changed on disk: running it again")
            self.run(tab, text=text)

        self.ctx.run_async(
            read,
            on_done=got,
            on_error=lambda e: self.log(tab, "warning", f"{tab.title} not read: {e}"),
        )

    # -- cancel -----------------------------------------------------------------------------------
    def cmd_cancel(self, c: api.CommandContext) -> None:
        """Stop the running script: its request is cancelled and the CAD backend restarted
        (the warm state of the project's runs is lost; the next run starts fresh) — or, under
        the debugger, the debug session ends."""
        tab = self.tab_of(c, cad=False)
        if tab is None:
            return
        if tab.debug is not None:
            tab.debug.session.stop()
            return
        if not tab.running:
            self.status("CAD: no script is running in this tab")
            return
        tab.token += 1
        tab.rerun = False
        self._end_run(tab)
        tab.state.failed("Cancelled: the CAD backend was restarted", cancelled=True)
        self.log(tab, "warning", "Cancelled: the CAD backend was restarted")
        self.post_page(tab, tab.state.page_status("Cancelled"))
        self.restart_backend(tab)
        self.refresh_panes(tab)

    # == the debugger (CAD: Debug Script) ========================================================
    def cmd_debug(self, c: api.CommandContext) -> None:
        """Run the script under the editor's debugger: at every stop the 3D preview shows
        what it showed so far and the stopped frame's CAD objects, the Variables pane the
        frame's locals; the editor's Debug UI does the stepping and the breakpoints."""
        view = self.view_of(c)
        if view is None:
            return
        tab = self.tab(view)
        if tab.debug is not None:
            self.status("CAD: this script is being debugged already")
            return
        if view.path is None:
            self.status("CAD: save the script first (the debugger runs the file)")
            return
        if detect_library(view.text()) is None:
            self.status(NOT_CAD)
            return
        script = view.path
        root = self.project_root(view)
        try:
            out: str | None = tempfile.mkdtemp(prefix="u3k-cad-debug-")
        except OSError:
            out = None
        config = debugging.launch_config(
            script,
            root,
            self.ctx.path,
            settings=self.settings().run_settings(),
            out=out,
        )
        try:
            pending = self.ctx.debug.start(
                config,
                name=config["name"],
                python_path=[debugging.runner_folder(self.ctx.path)],
            )
        except (TypeError, ValueError, RuntimeError) as e:
            self.debug_failed(tab, e, out)
            return
        self.log(tab, "info", f"Debug {tab.title}")
        self.status(f"CAD: debugging {tab.title}…")
        if tab.page is None or not tab.page.showing:
            self.show_preview(view)
        pending.then(
            lambda session: self.debug_started(tab, session, out),
            on_error=lambda e: self.debug_failed(tab, e, out),
        )

    def debug_failed(self, tab: Tab, e: BaseException, out: str | None) -> None:
        text = f"CAD: the debugger did not start — {e}"
        self.log(tab, "error", text.removeprefix("CAD: "))
        window = self.ctx.window
        if window is not None:
            window.show_error(text)
        _remove_folder(self.ctx, out)

    def debug_started(self, tab: Tab, session: api.DebugSession, out: str | None) -> None:
        run = DebugRun(session, out)
        tab.debug = run
        tab.token += 1  # a normal run still on its way is not shown
        tab.running, tab.rerun = False, False
        self.focus_tab(tab)
        if tab.view.is_alive:
            self.ctx.set_context(RUNNING_KEY, True, view=tab.view)
        tab.state.status = "running"
        self.post_page(tab, tab.state.page_status(f"Debugging {tab.title}…"))
        session.on_stopped(lambda stop: self.debug_stopped(tab, run, stop))
        session.on_continued(lambda: self.debug_continued(tab, run))
        session.on_ended(lambda: self.debug_ended(tab, run))

    def debug_continued(self, tab: Tab, run: DebugRun) -> None:
        if tab.debug is run:
            tab.state.status = "running"
            self.post_page(tab, tab.state.page_status(f"Debugging {tab.title}…"))

    def debug_stopped(self, tab: Tab, run: DebugRun, stop: api.StoppedEvent) -> None:
        """A stop: the frame's variables (the debugger's) at once, then the snapshot (the
        shown objects + the frame's CAD locals, tessellated in the debuggee)."""
        if tab.debug is not run:
            return
        run.seq += 1
        seq = run.seq
        run.place = debugging.stop_place(stop)
        where = f" at {run.place}" if run.place else ""
        tab.state.status = "paused"
        self.post_page(tab, tab.state.page_status(f"Paused{where} — reading the shapes…"))
        session = run.session

        def got_variables(variables: list[Any]) -> None:
            if tab.debug is run and run.seq == seq:
                run.rows = debugging.variable_rows(variables, run.cad)
                tab.state.variables = run.rows
                if tab is self.current:
                    self.snapshot("variables")

        self.ctx.run_async(
            debugging.frame_variables(session, stop.frame_id),
            on_done=got_variables,
            on_error=lambda e: self.log(tab, "warning", f"Debug: no variables ({e})"),
        )

        def got_snapshot(snap: Any) -> None:
            if tab.debug is not run or run.seq != seq:
                return
            first = tab.state.runs == 0
            settings = self.settings()
            tab.state.apply_snapshot(snap, preserve=settings.preserve_properties)
            run.cad = debugging.cad_names(snap)
            for row in run.rows:
                row["cad"] = row["name"] in run.cad
            tab.state.variables = run.rows
            local = list(snap.get("locals") or []) if isinstance(snap, dict) else []
            summary = f"Paused{where}: " + (
                f"{len(local)} local{'s' if len(local) != 1 else ''} shown"
                if local
                else "no CAD locals here"
            )
            skipped = snap.get("skipped") if isinstance(snap, dict) else None
            if skipped:
                self.log(tab, "warning", f"Debug: not shown (too many / too large): {skipped}")
            self.post_page(tab, tab.state.page_status(summary))
            self.post_page(
                tab,
                tab.state.page_model(
                    fit=first or settings.fit_automatically, edge_color=settings.edge_color
                ),
            )
            self.refresh_panes(tab)

        def no_snapshot(e: BaseException) -> None:
            if tab.debug is run and run.seq == seq:
                text = f"Paused{where}: no shapes ({self.describe_error(e)})"
                self.log(tab, "warning", text)
                self.post_page(tab, tab.state.page_status(text))

        self.ctx.run_async(
            debugging.evaluate_answer(
                session.evaluate(
                    debugging.snapshot_expression(seq),
                    frame_id=stop.frame_id,
                    context="clipboard",
                ),
                debugging.SNAPSHOT_TIMEOUT_S,
            ),
            on_done=got_snapshot,
            on_error=no_snapshot,
        )

    def debug_ended(self, tab: Tab, run: DebugRun) -> None:
        """The session ended: what the whole run showed (``final.json``) stays on screen."""
        if tab.debug is not run:
            return
        tab.debug = None
        if tab.view.is_alive:
            self.ctx.set_context(RUNNING_KEY, None, view=tab.view)
        code = run.session.exit_code
        text = f"Debug session ended (exit code {code})" if code is not None else "Debug ended"
        out = run.out

        def read() -> Any:
            final = Path(out) / debugging.FINAL if out else None
            if final is None or not final.is_file():
                return None
            return debugging.load_answer(str(final))

        def got(snap: Any) -> None:
            _remove_folder(self.ctx, out)
            if tab.debug is not None:
                return  # a new session started meanwhile
            if isinstance(snap, dict):
                settings = self.settings()
                tab.state.apply_snapshot(snap, preserve=settings.preserve_properties, final=True)
                tab.run_file = str(tab.view.path) if tab.view.path is not None else ""
                self.set_problems(tab)
                self.post_page(tab, tab.state.page_model(fit=False, edge_color=settings.edge_color))
            elif tab.state.status in ("running", "paused"):
                tab.state.status = "ok"
            summary = error_summary(tab.state.error) if tab.state.error else text
            self.log(tab, "info", text)
            self.status(f"CAD: {text}")
            self.post_page(tab, tab.state.page_status(summary))
            self.refresh_panes(tab)

        self.ctx.run_async(read, on_done=got, on_error=lambda _e: got(None))

    def query(
        self,
        tab: Tab,
        method: str,
        params: dict[str, Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[BaseException], None] | None = None,
        *,
        timeout: float | None = REQUEST_TIMEOUT_S,
    ) -> None:
        """A question about the shown objects (``pick``, ``measure``, ``inspect``,
        ``export``): to the backend — or, while the debugger is stopped on a snapshot, to the
        debugged program (the same handlers, ``backend/debughost.py``)."""
        run = tab.debug
        if run is None or not str(tab.state.run or "").startswith("debug:"):
            self.request(tab, method, params, on_done, on_error, timeout=timeout)
            return

        def failed(e: BaseException) -> None:
            if on_error is not None:
                on_error(e)
            else:
                self.log(tab, "error", f"{method}: {self.describe_error(e)}")

        if run.session.state != "stopped":
            failed(DebugCallError(0, "the program runs: wait for it to stop"))
            return
        expression = debugging.call_expression(method, params, scope=method == "inspect")
        self.ctx.run_async(
            debugging.evaluate_call(
                run.session.evaluate(expression, context="clipboard"),
                timeout or debugging.CALL_TIMEOUT_S,
            ),
            on_done=on_done,
            on_error=failed,
        )

    # == the 3D page ============================================================================
    def viewer_message(self, tab: Tab, msg: dict[str, Any]) -> None:
        kind = msg.get("kind")
        if kind == "hello":
            tab.page_info = dict(msg)
            if msg.get("webgl2") is False:
                self.log(tab, "error", "The 3D preview needs WebGL 2, which this web view lacks")
            self.replay(tab)
        elif kind == "rendered":
            tab.rendered = dict(msg)
            if msg.get("error"):
                self.log(tab, "error", f"The viewer could not show the model: {msg['error']}")
        elif kind == "pick":
            self.on_pick(tab, msg)
        elif kind == "selection":
            self.on_selection(tab, msg)
        elif kind == "measure":
            self.on_measure(tab, msg)
        elif kind == "insert":
            self.insert_code(tab, str(msg.get("code") or ""))
        elif kind == "copied":
            self.status(f"CAD: copied {msg.get('code', '')}")
        elif kind == "screenshot":  # the page could not take it (else: a blob)
            self.screenshot_failed(msg)
        elif kind == "run":
            self.run(tab, force=True)
        elif kind == "cancel":
            self.ctx.commands.execute("cad.cancel")
        elif kind == "probe":
            tab.probe = dict(msg)
        elif kind == "page_error":
            self.ctx.log.warning(f"CAD preview page: {msg.get('message')}")

    def replay(self, tab: Tab) -> None:
        """A (re)loaded page gets the configuration and the last result; the first page of
        a tab starts its first run."""
        settings = self.settings()
        self.post_page(tab, {"kind": "config", "config": settings.viewer_config()})
        if tab.state.model is not None:
            self.post_page(tab, tab.state.page_model(fit=False, edge_color=settings.edge_color))
        if tab.running:
            self.post_page(tab, tab.state.page_status(f"Running {tab.title}…"))
        elif tab.state.status != "idle":
            summary = error_summary(tab.state.error) if tab.state.error else tab.state.message
            self.post_page(tab, tab.state.page_status(summary))
        if tab.state.runs == 0 and not tab.running and tab.state.status == "idle":
            self.run(tab)

    def on_pick(self, tab: Tab, msg: dict[str, Any]) -> None:
        path = msg.get("path")
        if not isinstance(path, str):
            return
        self.select_object(tab, path, jump=True)
        component = msg.get("component")
        if msg.get("object") or not isinstance(component, str) or component == path:
            return
        self.pick(tab, [{"path": path, "component": component}], msg.get("point"))

    def on_selection(self, tab: Tab, msg: dict[str, Any]) -> None:
        picks = _picks(msg.get("picks"))
        if not picks:
            self.post_page(tab, {"kind": "pick_info", "picks": [], "info": None})
            return
        self.pick(tab, picks, None)

    def pick(self, tab: Tab, picks: list[dict[str, str]], point: Any) -> None:
        state = tab.state
        run = state.run
        self.post_page(tab, {"kind": "pick_info", "picks": picks, "pending": True})

        def done(info: Any) -> None:
            if state.run == run:
                self.post_page(
                    tab, {"kind": "pick_info", "picks": picks, "info": info, "point": point}
                )

        def failed(e: BaseException) -> None:
            self.post_page(
                tab, {"kind": "pick_info", "picks": picks, "error": self.describe_error(e)}
            )

        self.query(tab, "pick", {"run": run, "picks": picks}, done, failed)

    def on_measure(self, tab: Tab, msg: dict[str, Any]) -> None:
        picks = _picks(msg.get("picks"))
        if not picks or len(picks) > 2:
            return
        run = tab.state.run
        base = {
            "kind": "measure_result",
            "tool": msg.get("tool"),
            "seq": msg.get("seq"),
            "picks": picks,
            "center": bool(msg.get("center")),
        }

        def done(result: Any) -> None:
            self.post_page(tab, {**base, "result": result})

        def failed(e: BaseException) -> None:
            self.post_page(tab, {**base, "error": self.describe_error(e)})

        self.query(tab, "measure", {"run": run, "picks": picks}, done, failed)

    def insert_code(self, tab: Tab, code: str) -> None:
        view = tab.view
        if not code or not view.is_alive:
            return
        sels = view.selections()
        sel = sels[0] if sels else api.Region(0, 0)
        with view.edit():
            view.replace(sel, code)
        end = sel.begin + len(code)
        view.set_selections([api.Region(end, end)])
        self.status(f"CAD: inserted {code}")

    def select_object(self, tab: Tab, path: str, *, jump: bool) -> None:
        obj = tab.state.find(path)
        if obj is None:
            return
        tab.state.selected = path
        if tab is self.current:
            self.post_pane("objects", {"kind": "selected", "path": path})
        if jump:
            self.jump_to(tab, obj)

    def jump_to(self, tab: Tab, obj: dict[str, Any]) -> None:
        line = obj.get("line")
        file = obj.get("file")
        if not isinstance(line, int) or line < 1:
            return
        view = tab.view
        if view.is_alive and (not file or same_file(str(file), tab.run_file)):
            if line > view.line_count():
                return
            region = view.line_region(line - 1)
            view.set_selections([api.Region(region.begin, region.begin)])
            view.scroll_to_line(line - 1, at="center")
            view.mark_lines(OBJECT_KEY, [line - 1])
            return
        window = self.ctx.window
        if window is not None and file:
            window.open_file(str(file), line=line - 1)

    # -- screenshots ----------------------------------------------------------------------------
    def storage_get(self, key: str) -> Any:
        """A remembered value of the active project (``ctx.project_storage``)."""
        storage = self.ctx.project_storage
        return storage.get(key) if storage is not None else None

    def storage_set(self, key: str, value: Any) -> None:
        storage = self.ctx.project_storage
        if storage is not None:
            try:
                storage.set(key, value)
            except (TypeError, ValueError) as e:
                self.ctx.log.warning(f"CAD: {key} not remembered ({e})")

    def cmd_screenshot(self, c: api.CommandContext) -> None:
        """Save a PNG of the 3D preview (the save dialog opens next to the script, or in the
        folder used last)."""
        tab = self.tab_of(c)
        window = self.ctx.window
        if tab is None or window is None:
            return
        if tab.page is None or tab.state.model is None:
            self.status("CAD: nothing to take a picture of — show the 3D preview first")
            return
        start = default_path(
            tab.view.path, window.project_root, "png", folder=self.storage_get(SCREENSHOT_FOLDER)
        )

        def chosen(path: Path | None) -> None:
            if path is None:
                return
            path = with_suffix(Path(path), "png")
            self.storage_set(SCREENSHOT_FOLDER, str(path.parent))
            sid = next(self._ids)
            self.screenshots[sid] = (tab, path)
            if not self.post_page(
                tab, {"kind": "screenshot", "id": sid, "name": screenshot_name(sid)}
            ):
                self.screenshots.pop(sid, None)
                self.status("CAD: the 3D preview is gone")

        window.save_file_dialog(
            title="Save Screenshot", default_path=start, filters=PNG_FILTERS
        ).then(chosen)

    def blob_received(self, name: str, data: bytes) -> None:
        """The page's screenshot (``u3k.postBlob``): written to the chosen file."""
        sid = screenshot_id(name)
        entry = self.screenshots.pop(sid, None) if sid is not None else None
        if entry is None:
            return
        tab, path = entry
        try:
            png = check_png(data)
        except ValueError as e:
            self.log(tab, "error", f"Screenshot failed: {e}")
            return

        def done(p: Path) -> None:
            self.log(tab, "info", f"Screenshot saved to {p}")
            self.status(f"CAD: screenshot saved to {p.name}")

        self.ctx.run_async(
            lambda: write_file(path, png),
            on_done=done,
            on_error=lambda e: self.log(tab, "error", f"Screenshot not saved: {e}"),
        )

    def screenshot_failed(self, msg: dict[str, Any]) -> None:
        sid = msg.get("id")
        entry = self.screenshots.pop(sid, None) if isinstance(sid, int) else None
        if entry is not None:
            self.log(entry[0], "error", f"Screenshot failed: {msg.get('error') or 'no image'}")

    # -- export ------------------------------------------------------------------------------------
    def cmd_export(self, c: api.CommandContext, paths: list[str] | None = None) -> None:
        """Export the shown objects (or the ones selected in the Objects pane) to STEP, STL,
        3MF, BREP, glTF, SVG or DXF — the save dialog's file type chooses the format."""
        tab = self.tab_of(c)
        if tab is not None:
            self.export(tab, paths)

    def export(self, tab: Tab, paths: list[str] | None) -> None:
        window = self.ctx.window
        state = tab.state
        if window is None:
            return
        if state.run is None or not state.objects:
            self.status("CAD: nothing to export — run the script first")
            return
        known = {str(o.get("path")) for o in state.objects}
        chosen_paths = [p for p in paths or [] if p in known] or [
            str(o.get("path"))
            for o in state.objects
            if not o.get("parent") and str(o.get("path")) not in state.removed
        ]
        names = [str((state.find(p) or {}).get("name") or p) for p in chosen_paths]
        last = self.storage_get(EXPORT_FORMAT)
        first = last if isinstance(last, str) and last in FORMATS else "step"
        start = default_path(
            tab.view.path, window.project_root, first, names, self.storage_get(EXPORT_FOLDER)
        )
        run = state.run

        def chosen(picked: Path | None) -> None:
            if picked is None:
                return
            fmt = format_of(picked, first)
            file = with_suffix(Path(picked), fmt)
            self.storage_set(EXPORT_FOLDER, str(file.parent))
            self.storage_set(EXPORT_FORMAT, fmt)
            options = {"binary": self.settings().export_stl_binary} if fmt == "stl" else {}
            self.log(tab, "info", f"Exporting {summarize_names(names)} to {file}…")
            backend = tab.backend
            remote = (
                backend.remote_path(file) if backend is not None and tab.debug is None else None
            )

            def done(out: Any) -> None:
                self.log(tab, "info", f"Exported to {file}")
                self.status(f"CAD: exported to {file.name}")

            def failed(e: BaseException) -> None:
                self.log(tab, "error", f"Export failed: {self.describe_error(e)}")
                self.status(f"CAD: export failed — {self.describe_error(e)}")

            self.query(
                tab,
                "export",
                {
                    "run": run,
                    "paths": chosen_paths,
                    "format": fmt,
                    "file": remote or str(file),
                    "options": options,
                },
                done,
                failed,
                timeout=None,
            )

        window.save_file_dialog(
            title=f"Export {summarize_names(names)}",
            default_path=start,
            filters=export_filters(first),
        ).then(chosen)

    # == panes ==================================================================================
    def pane_message(self, pane: str, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        if msg.get("kind") == "hello":
            self.snapshot(pane)
            return
        tab = self.current
        if tab is None or not tab.view.is_alive:
            return
        handler = getattr(self, f"on_{pane}_message", None)
        if handler is not None:
            handler(tab, msg)

    # -- Objects -
    def on_objects_message(self, tab: Tab, msg: dict[str, Any]) -> None:
        kind = msg.get("kind")
        path = msg.get("path") if isinstance(msg.get("path"), str) else None
        state = tab.state
        if kind == "select" and path is not None:
            self.select_object(tab, path, jump=bool(msg.get("jump", True)))
            self.post_page(tab, {"kind": "highlight", "paths": [path]})
            return
        if kind == "style" and path is not None:
            if not state.set_style(path, msg.get("style")):
                return
        elif kind == "only" and path is not None:
            state.only(path)
        elif kind == "show_all":
            state.show_all()
        elif kind == "override":
            mode = msg.get("mode")
            state.override = mode if mode in ("shaded", "wireframe", "transparent") else None
        elif kind == "clear":
            state.clear(path)
        elif kind == "export":
            paths = msg.get("paths")
            self.export(
                tab, [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else None
            )
            return
        elif kind == "action" and msg.get("action") in (
            "toggle_axes",
            "toggle_axes0",
            "toggle_grid",
            "fit",
        ):
            self.post_page(tab, {"kind": "action", "action": msg["action"]})
            return
        else:
            return
        self.restyle(tab)

    def restyle(self, tab: Tab) -> None:
        state = tab.state
        self.post_page(
            tab,
            {
                "kind": "styles",
                "styles": dict(state.styles),
                "override": state.override,
                "removed": sorted(state.removed),
            },
        )
        if tab is self.current:
            self.snapshot("objects")

    # -- Variables ------------------------------------------------------------------------------
    def on_variables_message(self, tab: Tab, msg: dict[str, Any]) -> None:
        name = msg.get("name")
        if not isinstance(name, str) or not name.isidentifier():
            return
        if msg.get("kind") == "show" and tab.debug is not None:
            # stopped in the debugger: the frame's CAD locals are shown already
            found = next(
                (o for o in tab.state.objects if o.get("name") == name and not o.get("parent")),
                None,
            )
            if found is None:
                self.status(f"CAD: {name} is not shown at this stop")
                return
            self.select_object(tab, str(found["path"]), jump=False)
            self.post_page(tab, {"kind": "highlight", "paths": [str(found["path"])]})
        elif msg.get("kind") == "show":
            self.console(tab, f"show_object({name}, name={name!r})", echo=True)
        elif msg.get("kind") == "inspect":
            self.inspect(tab, name)

    # -- Console --------------------------------------------------------------------------------
    def on_console_message(self, tab: Tab, msg: dict[str, Any]) -> None:
        if msg.get("kind") == "exec":
            self.console(tab, str(msg.get("source", "")))
        elif msg.get("kind") == "complete":
            self.complete(tab, msg)

    def console(self, tab: Tab, source: str, *, echo: bool = False) -> None:
        if tab.debug is not None:
            self.debug_console(tab, tab.debug, source)
            return
        if tab.state.run is None:
            self.post_pane(
                "console",
                {
                    "kind": "output",
                    "source": source,
                    "error": True,
                    "output": "Run the script first (CAD: Run).",
                },
            )
            return
        if echo:
            self.post_pane("console", {"kind": "echo", "source": source})

        def done(out: Any) -> None:
            out = out if isinstance(out, dict) else {}
            self.post_pane(
                "console",
                {
                    "kind": "output",
                    "source": source,
                    "output": str(out.get("output") or ""),
                    "more": bool(out.get("more")),
                },
            )
            if out.get("changed"):
                self.reload_objects(tab)

        def failed(e: BaseException) -> None:
            self.post_pane(
                "console",
                {
                    "kind": "output",
                    "source": source,
                    "error": True,
                    "output": self.describe_error(e),
                },
            )

        self.request(tab, "console", {"source": source}, done, failed, timeout=CONSOLE_TIMEOUT_S)

    def debug_console(self, tab: Tab, run: DebugRun, source: str) -> None:
        """The console while debugging: evaluated in the stopped frame (like the Debug
        Console)."""

        def output(text: str, *, error: bool = False) -> None:
            self.post_pane(
                "console", {"kind": "output", "source": source, "output": text, "error": error}
            )

        if run.session.state != "stopped":
            output(
                "The program runs: wait for it to stop (a breakpoint, Debug: Pause).", error=True
            )
            return
        if not source.strip():
            output("")
            return

        def done(result: Any) -> None:
            value = str(getattr(result, "value", "") or "")
            output("" if value == "None" else value)

        self.ctx.run_async(
            debugging.evaluate_value(run.session.evaluate(source, context="repl")),
            on_done=done,
            on_error=lambda e: output(str(e) or type(e).__name__, error=True),
        )

    def complete(self, tab: Tab, msg: dict[str, Any]) -> None:
        source = str(msg.get("source", ""))
        cursor = msg.get("cursor")
        cursor = cursor if isinstance(cursor, int) else len(source)
        rid = msg.get("id")
        if tab.debug is not None:  # the backend's names are not the stopped frame's
            self.post_pane("console", {"kind": "completions", "id": rid, "items": []})
            return

        def done(out: Any) -> None:
            items = out.get("items") if isinstance(out, dict) else None
            self.post_pane(
                "console",
                {"kind": "completions", "id": rid, "items": [str(i) for i in items or []][:200]},
            )

        def failed(_e: BaseException) -> None:
            self.post_pane("console", {"kind": "completions", "id": rid, "items": []})

        self.request(
            tab, "complete", {"source": source, "cursor": cursor}, done, failed, timeout=10.0
        )

    def reload_objects(self, tab: Tab) -> None:
        def done(out: Any) -> None:
            tab.state.replace_objects(out)
            edge = self.settings().edge_color
            self.post_page(tab, tab.state.page_model(fit=False, edge_color=edge))
            if tab is self.current:
                self.snapshot("objects")

        self.request(tab, "objects", {"run": tab.state.run}, done)

    # -- Inspector ------------------------------------------------------------------------------
    def on_inspector_message(self, tab: Tab, msg: dict[str, Any]) -> None:
        kind = msg.get("kind")
        if kind == "inspect" and isinstance(msg.get("variable"), str):
            self.inspect(tab, msg["variable"].strip())
        elif kind == "inspect_caret":
            self.inspect_at_caret(tab)
        elif kind == "highlight":
            paths = [p for p in msg.get("paths") or [] if isinstance(p, str)]
            self.post_page(tab, {"kind": "highlight", "paths": paths})
        elif kind == "clear":
            self.post_page(tab, {"kind": "overlay", "model": None})
            self.post_page(tab, {"kind": "highlight", "paths": []})

    def cmd_inspect_at_caret(self, c: api.CommandContext) -> None:
        """Inspect the variable at the caret (a CadQuery Workplane's stack, a build123d
        ShapeList or builder) in the Inspector pane."""
        tab = self.tab_of(c)
        if tab is not None:
            self.inspect_at_caret(tab)

    def inspect_at_caret(self, tab: Tab) -> None:
        view = tab.view
        sels = view.selections()
        pos = sels[0].b if sels else 0
        name = identifier_at(view.text(), pos)
        if name is None:
            self.status("CAD: no variable at the caret")
            return
        self.inspect(tab, name)

    def inspect(self, tab: Tab, variable: str) -> None:
        if not variable:
            return
        surface = self.panes.get("inspector")
        if surface is not None and not surface.visible:
            self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.inspector"})

        def frames(**fields: Any) -> None:
            msg = {"kind": "frames", "variable": variable, **fields}
            self.inspected = (tab, msg)  # shown again when the pane is (shown) again
            self.post_pane("inspector", msg)

        if tab.state.run is None:
            frames(frames=[], error="Run the script first (CAD: Run).")
            return
        frames(pending=True)

        def done(out: Any) -> None:
            out = out if isinstance(out, dict) else {}
            frames(frames=out.get("frames") if isinstance(out.get("frames"), list) else [])
            self.post_page(tab, {"kind": "overlay", "model": out.get("model")})

        def failed(e: BaseException) -> None:
            frames(frames=[], error=self.describe_error(e))

        self.query(tab, "inspect", {"run": tab.state.run, "variable": variable}, done, failed)

    # -- Parameters -------------------------------------------------------------------------------
    def parameters_message(self, tab: Tab | None) -> dict[str, Any]:
        params = tab.params if tab is not None else []
        overrides = tab.overrides if tab is not None else {}
        return {
            "kind": "parameters",
            "title": tab.title if tab is not None else "",
            "params": [
                p.message(overrides.get(p.name), overridden=p.name in overrides) for p in params
            ],
            "changed": len(overrides),
            "debugging": tab is not None and tab.debug is not None,
        }

    def on_parameters_message(self, tab: Tab, msg: dict[str, Any]) -> None:
        kind = msg.get("kind")
        name = msg.get("name") if isinstance(msg.get("name"), str) else None
        if kind == "set" and name is not None:
            param = next((p for p in tab.params if p.name == name), None)
            if param is None:
                return
            value = coerce(param.kind, msg.get("value"))
            if value is None:
                need = {"int": "an integer", "float": "a number", "bool": "true or false"}
                self.status(f"CAD: {name} needs {need.get(param.kind, 'a string')}")
                self.snapshot("parameters")
                return
            if value == param.value and type(value) is type(param.value):
                tab.overrides.pop(name, None)
            else:
                tab.overrides[name] = value
            self.parameters_changed(tab)
        elif kind == "reset":
            if name is None:
                tab.overrides.clear()
            else:
                tab.overrides.pop(name, None)
            self.parameters_changed(tab)
        elif kind == "write":
            self.write_parameters(tab)

    def parameters_changed(self, tab: Tab) -> None:
        """Run with the pane's values (not while debugging: the debugger runs the file)."""
        self.snapshot("parameters")
        if tab.debug is not None:
            self.status("CAD: the debugger runs the file as saved; parameters apply to runs")
            return
        self.run(tab, force=True)

    def cmd_write_parameters(self, c: api.CommandContext) -> None:
        """Write the values set in the CAD Parameters pane into the script (one undo step)."""
        tab = self.tab_of(c)
        if tab is not None:
            self.write_parameters(tab)

    def cmd_reset_parameters(self, c: api.CommandContext) -> None:
        """Forget the values set in the CAD Parameters pane: run with the script's own."""
        tab = self.tab_of(c)
        if tab is not None and tab.overrides:
            tab.overrides.clear()
            self.parameters_changed(tab)

    def write_parameters(self, tab: Tab) -> None:
        """The pane's values replace the literals in the tab's text — as it is now (one undo
        step); written ones are no longer overrides."""
        view = tab.view
        if not view.is_alive or not tab.overrides:
            self.status("CAD: no parameter was changed in the CAD Parameters pane")
            return
        params = find_parameters(view.text())
        values = {n: v for n, v in tab.overrides.items() if any(p.name == n for p in params)}
        changes = cadparams.edits(params, clean_overrides(params, values))
        if changes:
            with view.edit():
                for begin, end, source in changes:
                    view.replace(api.Region(begin, end), source)
        for name in values:
            tab.overrides.pop(name, None)
        tab.params = find_parameters(view.text())
        missing = sorted(set(tab.overrides))
        text = f"wrote {len(values)} parameter{'s' if len(values) != 1 else ''} to the code"
        if missing:
            text += f" ({', '.join(missing)}: not in the script any more)"
        self.status(f"CAD: {text}")
        self.log(tab, "info", text[:1].upper() + text[1:])
        self.snapshot("parameters")

    # -- Log --------------------------------------------------------------------------------------
    def on_log_message(self, tab: Tab, msg: dict[str, Any]) -> None:
        kind = msg.get("kind")
        if kind == "clear":
            tab.state.log.clear()
            self.snapshot("log")
        elif kind == "open":
            file, line = msg.get("file"), msg.get("line")
            if not isinstance(file, str) or not file:
                return
            line0 = line - 1 if isinstance(line, int) and line >= 1 else None
            view = tab.view
            if same_file(file, tab.run_file) and view.is_alive and line0 is not None:
                region = view.line_region(min(line0, view.line_count() - 1))
                view.set_selections([api.Region(region.begin, region.begin)])
                view.scroll_to_line(line0, at="center")
                return
            window = self.ctx.window
            if window is not None:
                window.open_file(file, line=line0)

    # == other commands ===========================================================================
    def _view_command(self, cid: str) -> Callable[[api.CommandContext], None]:
        action = VIEW_ACTIONS[cid]

        def command(c: api.CommandContext) -> None:
            tab = self.tab_of(c)
            if tab is not None and not self.post_page(tab, {"kind": "action", "action": action}):
                self.status("CAD: show the 3D preview first (CAD: Show 3D Preview)")

        command.__doc__ = f"The 3D preview: {action.replace('_', ' ')}."
        return command

    def _mode_command(self, cid: str) -> Callable[[api.CommandContext], None]:
        mode = MODE_COMMANDS[cid]

        def command(c: api.CommandContext) -> None:
            tab = self.tab_of(c)
            if tab is not None:
                tab.state.override = mode
                self.restyle(tab)

        command.__doc__ = (
            f"Show every object {mode} in the 3D preview."
            if mode
            else "Show every object in its own display mode (Objects pane)."
        )
        return command

    def _pane_command(self, pane: str) -> Callable[[api.CommandContext], None]:
        def command(c: api.CommandContext) -> None:
            self.ctx.commands.execute("plugins.toggle_pane", {"pane": f"{NAME}.{pane}"})

        command.__doc__ = f"Show or hide the {PANE_TITLES[pane]} pane."
        return command

    def cmd_clear(self, c: api.CommandContext) -> None:
        """Clear the 3D preview of this tab (every object, until the next run)."""
        tab = self.tab_of(c)
        if tab is not None:
            tab.state.clear()
            self.restyle(tab)

    def cmd_new_script(self, c: api.CommandContext, library: str | None = None) -> None:
        """Open a new tab with a small CadQuery or build123d script to start from."""
        window = c.window or self.ctx.window
        if window is None:
            return

        def open_for(lib: str) -> None:
            view = window.new_file(TEMPLATES[lib], title=f"{lib}_part.py", syntax=SYNTAX)
            self.tab(view)

        if library in TEMPLATES:
            open_for(library)
            return
        window.quick_panel(
            [
                api.QuickItem("CadQuery", "import cadquery as cq", "cadquery"),
                api.QuickItem("build123d", "from build123d import *", "build123d"),
            ],
            lambda item: open_for(str(item.payload)),
            placeholder="New CAD script for…",
        )


def _picks(raw: Any) -> list[dict[str, str]]:
    out = []
    for p in raw if isinstance(raw, list) else []:
        if isinstance(p, dict) and isinstance(p.get("path"), str):
            component = p.get("component")
            out.append(
                {
                    "path": p["path"],
                    "component": component if isinstance(component, str) else p["path"],
                }
            )
    return out


def _duration(ms: Any, started: float) -> str:
    seconds = ms / 1000 if isinstance(ms, int | float) else time.monotonic() - started
    return f"{seconds * 1000:.0f} ms" if seconds < 1 else f"{seconds:.1f} s"


async def _quiet(coro: Any) -> None:
    with contextlib.suppress(Exception):
        await coro


def _remove_folder(ctx: api.PluginContext, folder: str | None) -> None:
    """Remove a debug session's answer folder (off the GUI thread)."""
    if folder:
        ctx.run_async(lambda: shutil.rmtree(folder, ignore_errors=True))


PLUGIN: CadPreview | None = None


def activate(ctx: api.PluginContext) -> None:
    global PLUGIN
    PLUGIN = CadPreview(ctx)
    PLUGIN.activate()


def deactivate() -> None:
    global PLUGIN
    PLUGIN = None
