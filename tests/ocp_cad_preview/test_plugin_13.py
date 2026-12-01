"""What plugin API 1.3 brought to the CAD preview's shim, against the fake editor: the
content condition, run errors as diagnostics with mapped paths, autoreload (``ctx.watch``),
panes that get data only while visible, and *CAD: Debug Script* (``ctx.debug``: stops,
snapshots, variables, picks and the console at a stop, the end)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from ocp_cad_preview import main as plugin
from ocp_cad_preview.scripts import CAD_CONTENT

from .cad_data import error_result
from .fakes_cad import CadContext, CadView, CadWindow, FakeSurface

SCRIPT = """import cadquery as cq
from jig import WIDTH

plate = cq.Workplane("XY").box(WIDTH, 10, 4)
pin = cq.Workplane("XY").cylinder(8, 1.5)
show_object(plate, name="plate")
show_object(pin, name="pin")
"""


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[CadContext]:
    c = CadContext(CadWindow(tmp_path))
    plugin.activate(c)
    for pane in c.panes.values():
        pane.shown = True
    yield c
    c.discard()


def cad(ctx: CadContext) -> plugin.CadPreview:
    assert plugin.PLUGIN is not None and plugin.PLUGIN.ctx is ctx
    return plugin.PLUGIN


def root_of(ctx: CadContext) -> Path:
    window = ctx.window
    assert isinstance(window, CadWindow) and window.project_root is not None
    return window.project_root


def shown(ctx: CadContext, text: str = SCRIPT) -> tuple[CadView, FakeSurface, plugin.Tab]:
    path = root_of(ctx) / "part.py"
    path.write_text(text, encoding="utf-8")
    view = CadView(text, path=path, syntax="python")
    window = ctx.window
    assert isinstance(window, CadWindow)
    window.add(view)
    surface = ctx.open_preview(view)
    ctx.run_all()
    return view, surface, cad(ctx).tabs[view.id]


def lines(tab: plugin.Tab) -> list[str]:
    return [line["message"] for line in tab.state.log]


# -- the content condition ---------------------------------------------------------------------
def test_the_preview_applies_to_cad_scripts_only(ctx: CadContext) -> None:
    assert ctx.providers["viewer"]["content"] == CAD_CONTENT


# -- paths and diagnostics ---------------------------------------------------------------------
def test_backend_paths_are_mapped_both_ways(ctx: CadContext, tmp_path: Path) -> None:
    """A project in a container: the backend gets its own paths, tracebacks come back."""
    fake = ctx.fake_backend
    remote_root = "/work"

    def to_remote(local: Any) -> str:
        rel = Path(local).relative_to(tmp_path).as_posix()
        return remote_root if rel == "." else f"{remote_root}/{rel}"

    def to_local(remote: str) -> Path | None:
        if not remote.startswith(remote_root + "/"):
            return None
        return tmp_path / remote.removeprefix(remote_root + "/")

    fake.remote_path = to_remote  # type: ignore[method-assign]
    fake.path_map = to_local
    jig = tmp_path / "jig.py"
    jig.write_text("WIDTH = 1\n", encoding="utf-8")

    def failing(params: dict[str, Any]) -> dict[str, Any]:
        result = error_result(params["file"], 4, "bad width")
        result["error"]["frames"].append(
            {"file": "/work/jig.py", "line": 1, "name": "<module>", "text": "WIDTH = 1"}
        )
        result["imports"] = ["/work/jig.py", "/usr/lib/python3/elsewhere.py"]
        return result

    fake.answer("run", failing)
    view, _surface, tab = shown(ctx)
    params = fake.params("run")
    assert params["file"] == "/work/part.py" and params["root"] == "/work"
    problems = ctx.collections["cad"]
    (in_script,) = problems.items[str(view.path)]
    assert in_script.line == 3 and in_script.message == "ValueError: bad width"
    (in_jig,) = problems.items[str(jig)]
    assert in_jig.line == 0 and in_jig.message == "ValueError: bad width (running part.py)"
    rows = tab.state.problems()  # the Log pane's Problems tab: innermost first, mapped
    assert [r["file"] for r in rows] == [
        str(jig),
        "/site-packages/cadquery/cq.py",
        str(view.path),
        "/elsewhere/lib.py",
    ]
    # the imports the editor can reach are watched (with the script)
    assert tab.imports == [str(jig), "/usr/lib/python3/elsewhere.py"]
    (watch,) = ctx.live_watches()
    assert [p.name for p in watch.paths] == ["part.py", "jig.py", "elsewhere.py"]
    # a run that works clears both
    fake.answer("run", fake.ok_run)
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert problems.items == {}


def test_a_failed_run_and_a_closed_tab_clear_the_diagnostics(ctx: CadContext) -> None:
    fake = ctx.fake_backend
    fake.answer("run", lambda p: error_result(p["file"], 4))
    view, _surface, tab = shown(ctx)
    problems = ctx.collections["cad"]
    assert str(view.path) in problems.items
    fake.answer("run", api.BackendError(plugin.NO_LIBRARY, "no cadquery"))
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert problems.items == {} and tab.problems == []
    fake.answer("run", lambda p: error_result(p["file"], 4))
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert str(view.path) in problems.items
    view.close()
    cad(ctx).forget(tab)
    assert problems.items == {}


# -- autoreload ------------------------------------------------------------------------------------
def with_imports(ctx: CadContext, *names: str) -> list[Path]:
    paths = []
    for name in names:
        path = root_of(ctx) / name
        path.write_text("WIDTH = 20\n", encoding="utf-8")
        paths.append(path)
    fake = ctx.fake_backend

    def ok(params: dict[str, Any]) -> dict[str, Any]:
        return {**fake.ok_run(params), "imports": [str(p) for p in paths]}

    fake.answer("run", *[ok] * 20)
    return paths


def test_an_outside_change_runs_the_script_again(ctx: CadContext) -> None:
    (jig,) = with_imports(ctx, "jig.py")
    view, _surface, tab = shown(ctx)
    (watch,) = ctx.live_watches()
    assert watch.paths == [view.path, jig]
    assert watch.kwargs["debounce_ms"] == plugin.AUTORELOAD_DEBOUNCE_MS
    fake = ctx.fake_backend
    watch.fire((jig, "modified"))
    ctx.run_all()
    assert fake.runs == 2 and "jig.py changed on disk: running part.py again" in lines(tab)
    assert ctx.live_watches() == [watch]  # the same files: the same watch
    # the script itself: run with the file's new text (the tab has no changes)
    assert view.path is not None
    view.path.write_text(SCRIPT + "# v2\n", encoding="utf-8")
    watch.fire((view.path, "modified"))
    ctx.run_all()
    assert fake.runs == 3 and fake.params("run")["text"].endswith("# v2\n")
    # ... but not over unsaved changes (the editor asks about the file)
    view.dirty = True
    watch.fire((view.path, "modified"))
    ctx.run_all()
    assert fake.runs == 3 and "has unsaved changes: not run" in lines(tab)[-1]
    # a deleted module alone runs nothing
    watch.fire((jig, "deleted"))
    ctx.run_all()
    assert fake.runs == 3


def test_autoreload_follows_the_settings_and_the_preview(ctx: CadContext) -> None:
    (jig,) = with_imports(ctx, "jig.py")
    view, _surface, tab = shown(ctx)
    (watch,) = ctx.live_watches()
    ctx.settings.own["watch_imports"] = False
    ctx.events.emit(
        api.Event("settings_changed", keys=frozenset({"ocp_cad_preview.watch_imports"}))
    )
    assert watch.disposed
    (only_script,) = ctx.live_watches()
    assert only_script.paths == [view.path]
    ctx.settings.own["autoreload"] = False
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"ocp_cad_preview.autoreload"})))
    assert ctx.live_watches() == []
    only_script.fire((jig, "modified"))  # a late batch of a stopped watch: nothing
    ctx.run_all()
    assert ctx.fake_backend.runs == 1
    ctx.settings.own["autoreload"] = True
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"ocp_cad_preview.autoreload"})))
    assert len(ctx.live_watches()) == 1
    # the preview goes: so does the watch
    assert tab.page is not None
    tab.page.dispose()
    assert ctx.live_watches() == []


def test_too_many_watches_is_a_warning(ctx: CadContext) -> None:
    def refuse(*_a: Any, **_k: Any) -> api.Disposable:
        raise ValueError("64 watches already")

    ctx.watch = refuse  # type: ignore[method-assign]
    _view, _surface, tab = shown(ctx)
    assert "Autoreload is off for part.py: 64 watches already" in lines(tab)
    assert tab.watch is None


# -- panes only while visible ------------------------------------------------------------------
def test_hidden_panes_get_nothing_and_a_snapshot_when_shown(tmp_path: Path) -> None:
    c = CadContext(CadWindow(tmp_path), {"auto_open_panes": []})
    plugin.activate(c)
    try:
        shown(c)
        variables = c.panes["variables"]
        assert variables.posted == []
        variables.set_visible(True)
        assert variables.last("variables")["variables"][0]["name"] == "plate"
        assert len(variables.posted) == 1
        variables.set_visible(False)
        cad(c).on_saved(next(iter(cad(c).tabs.values())))
        c.run_all()
        assert len(variables.posted) == 1
    finally:
        c.discard()


def test_the_inspector_shows_its_last_frames_again(tmp_path: Path) -> None:
    c = CadContext(CadWindow(tmp_path), {"auto_open_panes": []})
    plugin.activate(c)
    try:
        _view, _surface, tab = shown(c)
        c.fake_backend.answer("inspect", {"frames": [{"label": "box", "objects": []}]})
        cad(c).inspect(tab, "plate")  # opens the pane: it is shown after the answer
        c.run_all()
        inspector = c.panes["inspector"]
        assert inspector.visible
        inspector.posted.clear()
        inspector.set_visible(False)
        inspector.set_visible(True)
        kinds = [m["kind"] for m in inspector.posted]
        assert kinds == ["context", "frames"]
        assert inspector.last("frames")["frames"][0]["label"] == "box"
    finally:
        c.discard()
