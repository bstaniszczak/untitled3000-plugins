"""What plugin API 1.3 brought to the CAD preview's shim, against the fake editor: the
content condition, run errors as diagnostics with mapped paths, autoreload (``ctx.watch``),
panes that get data only while visible, and *CAD: Debug Script* (``ctx.debug``: stops,
snapshots, variables, picks and the console at a stop, the end)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api

from ocp_cad_preview import main as plugin
from ocp_cad_preview.scripts import CAD_CONTENT

from .cad_data import error_result, obj, sample_model
from .fakes_cad import PLUGIN_DIR, CadContext, CadView, CadWindow, FakeDebugSession, FakeSurface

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


# -- the debugger --------------------------------------------------------------------------------
def snapshot(seq: int, *, local: tuple[str, ...] = ("moved",)) -> dict[str, Any]:
    objects = [obj("/Group/plate", None, 6, "#e8b024")]
    objects += [
        {**obj(f"/Group/{n}", None, 0, "#e8b024"), "local": True, "debug": True} for n in local
    ]
    return {
        "run": f"debug:{seq}",
        "status": "ok",
        "model": sample_model(),
        "objects": objects,
        "variables": [
            {"name": "height", "type": "int", "value": "8", "cad": False},
            *({"name": n, "type": "cadquery.Workplane", "value": "<>", "cad": True} for n in local),
        ],
        "locals": list(local),
        "skipped": [],
    }


def answer_file(tmp_path: Path, name: str, data: Any) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def debugging(ctx: CadContext) -> tuple[CadView, FakeSurface, plugin.Tab, FakeDebugSession]:
    view, surface, tab = shown(ctx)
    ctx.run_cmd("cad.debug", view)
    session = ctx.debug.session
    assert session is not None and tab.debug is not None
    return view, surface, tab, session


def test_debug_starts_the_runner_module(ctx: CadContext) -> None:
    view, surface, tab, session = debugging(ctx)
    ((config, extra),) = ctx.debug.started
    assert config["module"] == "u3k_cad_debug" and config["args"] == [str(view.path)]
    assert config["cwd"] == str(root_of(ctx)) and config["justMyCode"] is True
    assert extra["name"] == "CAD: part.py"
    assert extra["python_path"] == [plugin.debugging.runner_folder(PLUGIN_DIR)]
    env = json.loads(config["env"]["U3K_CAD_DEBUG"])
    assert env["settings"]["deviation"] == 0.3 and Path(env["out"]).is_dir()
    assert surface.last("status")["summary"] == "Debugging part.py…"
    assert ctx.context[(plugin.RUNNING_KEY, view.id)] is True
    # while it runs, saves and CAD: Run do not run the script in the backend
    runs = ctx.fake_backend.runs
    cad(ctx).on_saved(tab)
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert ctx.fake_backend.runs == runs
    window = ctx.window
    assert isinstance(window, CadWindow) and "runs under the debugger" in window.statuses[-1]
    ctx.run_cmd("cad.debug", view)
    assert "being debugged already" in window.statuses[-1]
    # CAD: Cancel ends the session
    ctx.run_cmd("cad.cancel", view)
    assert session.stop_calls == 1 and session.state == "ended"
    ctx.run_all()
    assert tab.debug is None and not Path(env["out"]).exists()
    assert ctx.context[(plugin.RUNNING_KEY, view.id)] is None


def test_a_stop_shows_the_shapes_and_the_frames_locals(ctx: CadContext, tmp_path: Path) -> None:
    view, surface, tab, session = debugging(ctx)
    session.answers["__u3k_cad__.snapshot"] = lambda e: answer_file(
        tmp_path, "snap.json", snapshot(int(e.rsplit(",", 1)[1].strip(" )")))
    )
    session.locals = [
        api.Variable("special variables", "", None, 3),
        api.Variable("height", "8", "int"),
        api.Variable("moved", "<cadquery.Workplane>", "Workplane", 11),
    ]
    assert view.path is not None
    session.stop_at(view.path, 8)
    ctx.run_all()
    expression, frame_id, context = session.evaluated[0]
    assert expression == "__u3k_cad__.snapshot(locals(), 1)"
    assert (frame_id, context) == (7, "clipboard")
    status = surface.last("status")
    assert status["state"] == "paused"
    assert status["summary"] == "Paused at part.py:9: 1 local shown"
    model = surface.last("model")
    assert model["run"] == "debug:1" and model["model"]["id"] == "/Group"
    objects = ctx.panes["objects"].last("objects")
    assert [(o["name"], o["debug"]) for o in objects["objects"]] == [
        ("plate", False),
        ("moved", True),
    ]
    assert objects["title"] == "part.py — debugging at part.py:9"
    variables = ctx.panes["variables"].last("variables")
    assert variables["debug"] is True
    assert [(v["name"], v["cad"]) for v in variables["variables"]] == [
        ("height", False),
        ("moved", True),
    ]
    # "select" in the Variables pane: the local is shown already, it gets selected
    ctx.panes["variables"].send({"kind": "show", "name": "moved"})
    assert surface.last("highlight")["paths"] == ["/Group/moved"]
    assert tab.state.selected == "/Group/moved"
    # it goes on, and stops again: the next snapshot
    session.go_on()
    assert surface.last("status")["summary"] == "Debugging part.py…"
    session.stop_at(view.path, 9, "step")
    ctx.run_all()
    assert surface.last("model")["run"] == "debug:2"


def test_questions_at_a_stop_go_to_the_debugged_program(ctx: CadContext, tmp_path: Path) -> None:
    view, surface, _tab, session = debugging(ctx)
    session.answers["__u3k_cad__.snapshot"] = answer_file(tmp_path, "s.json", snapshot(1))
    pick = {"items": [{"path": "/Group/moved", "kind": "face"}], "hints": [], "index_form": ""}
    session.answers["__u3k_cad__.call('pick'"] = json.dumps({"result": pick})
    session.answers["__u3k_cad__.call('inspect'"] = answer_file(
        tmp_path, "i.json", {"result": {"frames": [{"label": "box"}], "model": None}}
    )
    session.answers["__u3k_cad__.call('measure'"] = json.dumps(
        {"error": {"code": 2002, "message": "picks must be a list"}}
    )
    session.answers["height * 2"] = 16
    assert view.path is not None
    session.stop_at(view.path, 8)
    ctx.run_all()
    surface.send(
        {"kind": "pick", "path": "/Group/moved", "component": "/Group/moved/faces/faces_0"}
    )
    ctx.run_all()
    expression = session.evaluated[-1][0]
    assert expression.startswith("__u3k_cad__.call('pick', ")
    assert '"run": "debug:1"' in expression
    assert surface.last("pick_info")["info"] == pick
    assert "pick" not in ctx.fake_backend.methods()
    ctx.panes["inspector"].send({"kind": "inspect", "variable": "moved"})
    ctx.run_all()
    assert session.evaluated[-1][0].endswith(", {**globals(), **locals()})")
    assert ctx.panes["inspector"].last("frames")["frames"] == [{"label": "box"}]
    surface.send({"kind": "measure", "tool": "distance", "seq": 1, "picks": [{"path": "/a"}]})
    ctx.run_all()
    assert surface.last("measure_result")["error"] == "picks must be a list"
    # the console evaluates in the stopped frame (like the Debug Console)
    console = ctx.panes["console"]
    console.send({"kind": "exec", "source": "height * 2"})
    ctx.run_all()
    assert console.last("output")["output"] == "16"
    assert session.evaluated[-1] == ("height * 2", None, "repl")
    console.send({"kind": "exec", "source": "nope"})
    ctx.run_all()
    assert console.last("output")["error"] is True
    console.send({"kind": "complete", "id": 5, "source": "he"})
    assert console.last("completions") == {"kind": "completions", "id": 5, "items": []}
    # while it runs: no answers
    session.go_on()
    surface.send(
        {"kind": "pick", "path": "/Group/moved", "component": "/Group/moved/faces/faces_0"}
    )
    ctx.run_all()
    assert "the program runs" in surface.last("pick_info")["error"]
    console.send({"kind": "exec", "source": "height"})
    assert "wait for it to stop" in console.last("output")["output"]


def test_the_end_of_a_session_shows_the_whole_run(ctx: CadContext) -> None:
    view, surface, tab, session = debugging(ctx)
    ((config, _extra),) = ctx.debug.started
    out = Path(json.loads(config["env"]["U3K_CAD_DEBUG"])["out"])
    final = {
        **snapshot(0, local=()),
        "run": "debug:final",
        "status": "error",
        "error": {
            "type": "ValueError",
            "message": "boom",
            "frames": [{"file": str(view.path), "line": 5, "name": "<module>", "text": "x"}],
        },
    }
    (out / "final.json").write_text(json.dumps(final), encoding="utf-8")
    session.end(1)
    ctx.run_all()
    assert tab.debug is None and not out.exists()
    assert tab.state.status == "error" and surface.last("model")["run"] == "debug:final"
    status = surface.last("status")
    assert status["state"] == "error" and status["summary"] == "ValueError: boom"
    (diag,) = ctx.collections["cad"].items[str(view.path)]
    assert diag.line == 4
    assert "Debug session ended (exit code 1)" in lines(tab)
    # normal runs again
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert tab.state.status == "ok" and ctx.collections["cad"].items == {}


def test_a_snapshot_that_fails_still_shows_the_variables(ctx: CadContext) -> None:
    view, surface, _tab, session = debugging(ctx)
    session.answers["__u3k_cad__.snapshot"] = api.DebugError("name '__u3k_cad__' is not defined")
    session.locals = [api.Variable("n", "3", "int")]
    assert view.path is not None
    session.stop_at(view.path, 2)
    ctx.run_all()
    assert "no shapes (name '__u3k_cad__' is not defined)" in surface.last("status")["summary"]
    assert [v["name"] for v in ctx.panes["variables"].last("variables")["variables"]] == ["n"]


def test_debug_needs_a_saved_cad_script_and_reports_start_failures(ctx: CadContext) -> None:
    window = ctx.window
    assert isinstance(window, CadWindow)
    untitled = CadView(SCRIPT, syntax="python")
    window.add(untitled)
    ctx.run_cmd("cad.debug", untitled)
    assert "save the script first" in window.statuses[-1]
    plain = root_of(ctx) / "plain.py"
    plain.write_text("print(1)\n", encoding="utf-8")
    ctx.run_cmd("cad.debug", window.add(CadView("print(1)\n", path=plain, syntax="python")))
    assert "not a CadQuery" in window.statuses[-1]
    assert ctx.debug.started == []
    view, _surface, tab = shown(ctx)
    ctx.debug.fail = api.DebugError("a session is running in this window: stop it first")
    ctx.run_cmd("cad.debug", view)
    ctx.run_all()
    assert tab.debug is None
    assert window.errors[-1] == (
        "CAD: the debugger did not start — a session is running in this window: stop it first"
    )


# -- the Parameters pane -------------------------------------------------------------------------
PARAMS = """import cadquery as cq

width = 20.0
holes, label = 4, "A"
plate = cq.Workplane("XY").box(width, 10, 4)
show_object(plate, name="plate")
"""


def test_parameters_run_with_other_values_and_go_into_the_code(ctx: CadContext) -> None:
    view, _surface, tab = shown(ctx, PARAMS)
    pane = ctx.panes["parameters"]
    rows = pane.last("parameters")["params"]
    assert [(r["name"], r["kind"], r["value"], r["overridden"]) for r in rows] == [
        ("width", "float", 20.0, False),
        ("holes", "int", 4, False),
        ("label", "str", "A", False),
    ]
    fake = ctx.fake_backend
    pane.send({"kind": "set", "name": "width", "value": 35})
    ctx.run_all()
    assert fake.runs == 2
    ran = fake.params("run")["text"]
    assert "width = 35.0\n" in ran and ran.count("\n") == PARAMS.count("\n")
    assert view.text() == PARAMS  # the file stays as it is
    assert "Run part.py (cadquery) with width=35.0" in lines(tab)
    message = pane.last("parameters")
    assert message["changed"] == 1 and message["params"][0]["override"] == 35.0
    # a save runs with them too; a bad value is refused
    cad(ctx).on_saved(tab)
    ctx.run_all()
    assert "width = 35.0" in fake.params("run")["text"]
    pane.send({"kind": "set", "name": "holes", "value": "many"})
    window = ctx.window
    assert isinstance(window, CadWindow) and "holes needs an integer" in window.statuses[-1]
    pane.send({"kind": "set", "name": "label", "value": "B"})
    ctx.run_all()
    assert "holes, label = 4, 'B'" in fake.params("run")["text"]
    # one back to the code's value
    pane.send({"kind": "reset", "name": "label"})
    ctx.run_all()
    assert tab.overrides == {"width": 35.0}
    # write to the code: one undo step, no override left
    groups = view.edit_groups
    pane.send({"kind": "write"})
    assert view.text() == PARAMS.replace("width = 20.0", "width = 35.0")
    assert view.edit_groups == groups + 1 and tab.overrides == {}
    assert pane.last("parameters")["changed"] == 0
    assert "Wrote 1 parameter to the code" in lines(tab)
    pane.send({"kind": "write"})
    assert "no parameter was changed" in window.statuses[-1]


def test_parameters_gone_from_the_script_are_dropped(ctx: CadContext) -> None:
    view, _surface, tab = shown(ctx, PARAMS)
    pane = ctx.panes["parameters"]
    pane.send({"kind": "set", "name": "holes", "value": 6})
    pane.send({"kind": "set", "name": "width", "value": 1.5})
    ctx.run_all()
    assert tab.overrides == {"holes": 6, "width": 1.5}
    view.set_text(PARAMS.replace('holes, label = 4, "A"', 'holes = "four"'))
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert tab.overrides == {"width": 1.5}  # holes is a str now
    ctx.run_cmd("cad.reset_parameters", view)
    ctx.run_all()
    assert tab.overrides == {} and "width = 20.0" in ctx.fake_backend.params("run")["text"]
    # written while the parameter moved: the literal where it is now
    pane.send({"kind": "set", "name": "width", "value": 7})
    ctx.run_all()
    view.set_text("# moved\n" + view.text())
    ctx.run_cmd("cad.write_parameters", view)
    assert "# moved\nimport cadquery as cq\n\nwidth = 7.0\n" in view.text()
