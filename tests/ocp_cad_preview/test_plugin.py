"""The CAD preview's shim (main.py) inside a fake editor (API 1.3 stand-ins) with a scripted
backend: runs (save, command, errors, cancel, timeouts), the 3D page's messages (picks,
selections, measurements, hints, screenshots), the panes, the commands and settings.
tests/ocp_cad_preview/test_plugin_13.py: what API 1.3 brought (debugger, autoreload,
diagnostics, pane visibility)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from untitled3000 import api
from untitled3000.api.backend import BACKEND_STOPPED, REQUEST_CANCELLED, START_FAILED

from ocp_cad_preview import main as plugin
from ocp_cad_preview.scripts import TEMPLATES

from .cad_data import error_result, obj
from .fakes_cad import (
    CadContext,
    CadView,
    CadWindow,
    FakePreviewProvider,
    FakeSurface,
    ScriptedBackend,
)

SCRIPT = """import cadquery as cq

plate = cq.Workplane("XY").box(20, 10, 4)
pin = cq.Workplane("XY").cylinder(8, 1.5)
show_object(plate, name="plate")
show_object(pin, name="pin")
"""


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[CadContext]:
    """A fake editor whose CAD panes are shown (they get messages only then)."""
    c = CadContext(CadWindow(tmp_path))
    plugin.activate(c)
    for pane in c.panes.values():
        pane.shown = True
    yield c
    c.discard()


@pytest.fixture
def hidden(tmp_path: Path) -> Iterator[CadContext]:
    """A fake editor whose CAD panes are hidden, as at the first start."""
    c = CadContext(CadWindow(tmp_path))
    plugin.activate(c)
    yield c
    c.discard()


def cad(ctx: CadContext) -> plugin.CadPreview:
    assert plugin.PLUGIN is not None and plugin.PLUGIN.ctx is ctx
    return plugin.PLUGIN


def backend(ctx: CadContext) -> ScriptedBackend:
    return ctx.fake_backend


def script(ctx: CadContext, text: str = SCRIPT, name: str = "part.py") -> CadView:
    window = ctx.window
    assert isinstance(window, CadWindow) and window.project_root is not None
    path = window.project_root / name
    path.write_text(text, encoding="utf-8")
    view = CadView(text, path=path, syntax="python")
    window.add(view)
    return view


def shown(ctx: CadContext, text: str = SCRIPT) -> tuple[CadView, FakeSurface, plugin.Tab]:
    """A script tab with its 3D preview shown and the first run done."""
    view = script(ctx, text)
    surface = ctx.open_preview(view)
    ctx.run_all()
    return view, surface, cad(ctx).tabs[view.id]


# -- setup -----------------------------------------------------------------------------------
def test_activate_registers_the_preview_panes_and_commands(ctx: CadContext) -> None:
    provider = ctx.providers["viewer"]
    assert provider["entry"] == "web/viewer.html"
    assert provider["syntaxes"] == ["python"]
    assert (provider["placement"], provider["mode"]) == ("side", "toggle")
    assert set(ctx.panes) == {"objects", "inspector", "variables", "console", "log", "parameters"}
    assert ctx.pane_args["log"]["entry"] == "web/log.html"
    assert "cad.run" in ctx.commands.registered and "cad.toggle_console" in ctx.commands.registered
    assert ctx.commands.registered["cad.view_iso"].fn.__doc__


def test_the_first_preview_runs_the_script(ctx: CadContext) -> None:
    view, surface, tab = shown(ctx)
    assert surface.posted[0]["kind"] == "config"
    assert ctx.backend_args == [("main", {"env": "project"})]
    params = backend(ctx).params("run")
    assert params["file"] == str(view.path) and params["text"] == SCRIPT
    assert params["root"] == str(view.path.parent if view.path else "")
    assert params["settings"]["deviation"] == 0.3
    model = surface.last("model")
    assert model["fit"] is True and model["model"]["id"] == "/Group" and model["run"] == 1
    assert surface.last("status")["state"] == "ok"
    assert "2 objects: plate, pin" in surface.last("status")["summary"]
    assert tab.state.status == "ok" and not tab.running
    assert ctx.context[(plugin.RUNNING_KEY, view.id)] is None
    objects = ctx.panes["objects"].last("objects")
    assert [o["name"] for o in objects["objects"]] == ["plate", "pin"]
    assert objects["title"] == "part.py"
    assert ctx.panes["variables"].last("variables")["variables"][0]["name"] == "plate"
    lines = [m for msg in ctx.panes["log"].of("log") for m in msg["lines"]]
    assert any("Done in 1.2 s" in line["message"] for line in lines)
    window = ctx.window
    assert isinstance(window, CadWindow)
    assert "part.py" in window.statuses[-1]


def test_the_panes_open_once_ever(hidden: CadContext, tmp_path: Path) -> None:
    shown(hidden)
    toggles = [a for c, a in hidden.executed if c == "plugins.toggle_pane"]
    assert toggles == [{"pane": "ocp_cad_preview.objects"}, {"pane": "ocp_cad_preview.log"}]
    assert hidden.panes["objects"].visible and not hidden.panes["variables"].visible
    view2 = script(hidden, name="second.py")
    hidden.open_preview(view2)
    hidden.run_all()
    assert len([c for c, _ in hidden.executed if c == "plugins.toggle_pane"]) == 2
    assert hidden.storage.get(plugin.PANES_OPENED) is True
    # the next editor session (the same storage): they stay as the user left them
    again = CadContext(CadWindow(tmp_path))
    again._storage = hidden.storage
    plugin.activate(again)
    shown(again)
    assert not [c for c, _ in again.executed if c == "plugins.toggle_pane"]
    again.discard()


def test_no_auto_open_when_the_setting_says_so(tmp_path: Path) -> None:
    c = CadContext(CadWindow(tmp_path), {"auto_open_panes": []})
    plugin.activate(c)
    shown(c)
    assert not [cmd for cmd, _ in c.executed if cmd == "plugins.toggle_pane"]
    c.discard()


def test_running_again_keeps_the_camera_unless_told_to_fit(ctx: CadContext) -> None:
    view, surface, tab = shown(ctx)
    cad(ctx).on_saved(tab)
    ctx.run_all()
    assert surface.last("model")["fit"] is False and backend(ctx).runs == 2
    ctx.settings.own["fit_automatically"] = True
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert surface.last("model")["fit"] is True


def test_save_does_not_run_when_switched_off(ctx: CadContext) -> None:
    _view, _surface, tab = shown(ctx)
    ctx.settings.own["run_on_save"] = False
    cad(ctx).on_saved(tab)
    ctx.run_all()
    assert backend(ctx).runs == 1


def test_progress_lines_reach_the_log_once(ctx: CadContext) -> None:
    backend(ctx).progress = [{"log": {"time": 1.0, "level": "stdout", "message": "step 1"}}]
    shown(ctx)
    lines = [
        m["message"] for msg in ctx.panes["log"].of("log") if not msg["reset"] for m in msg["lines"]
    ]
    assert lines.count("step 1") == 1 and "done" in lines


def test_a_script_without_cad_imports_is_not_run(ctx: CadContext) -> None:
    view, surface, tab = shown(ctx, "print('hello')\n")
    assert backend(ctx).runs == 0
    assert surface.last("not_cad")["on"] is True and tab.not_cad
    view.type_text(0, "import build123d\n")
    tab.page.text_changed(view)  # type: ignore[union-attr]
    assert surface.last("not_cad")["on"] is False
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert backend(ctx).runs == 1


def test_run_command_shows_the_preview(ctx: CadContext) -> None:
    view = script(ctx)
    ctx.run_cmd("cad.run", view)
    provider = cad(ctx).provider
    assert isinstance(provider, FakePreviewProvider) and provider.shown == [view.id]
    assert provider.layouts == ["split"]  # side by side
    ctx.run_all()
    assert backend(ctx).runs == 1
    window = ctx.window
    assert isinstance(window, CadWindow)
    ctx.run_cmd("cad.run", CadView("print(1)\n", syntax="python"))
    assert "not a CadQuery" in window.statuses[-1]


def test_an_error_greys_out_and_becomes_a_diagnostic(ctx: CadContext) -> None:
    view, surface, _tab = shown(ctx)
    assert view.path is not None
    backend(ctx).answer("run", lambda p: error_result(p["file"], 4, "No pending wires"))
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    status = surface.last("status")
    assert status["state"] == "error" and status["has_model"] is True
    assert status["summary"] == "ValueError: No pending wires"
    problems = ctx.collections["cad"]
    (diag,) = problems.items[str(view.path)]
    assert (diag.line, diag.severity, diag.code) == (3, "error", "ValueError")
    assert diag.message == "ValueError: No pending wires"
    assert view.highlights == {} and view.annotations == {}  # no decorations any more
    rows = ctx.panes["log"].last("problems")["problems"]
    assert rows[1]["line"] == 4 and rows[1]["file"] == str(view.path)
    assert surface.last("model")["run"] == 1  # the old model was not replaced
    # the next good run clears it
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert problems.items == {}


def test_a_save_while_running_runs_again_after(ctx: CadContext) -> None:
    view, _surface, tab = shown(ctx)
    ctx.run_cmd("cad.run", view)
    assert tab.running
    cad(ctx).on_saved(tab)
    assert tab.rerun and backend(ctx).runs == 1
    ctx.run_all()
    assert backend(ctx).runs == 3 and not tab.running


def test_cancel_restarts_the_backend(ctx: CadContext) -> None:
    view, surface, tab = shown(ctx)
    window = ctx.window
    assert isinstance(window, CadWindow)
    ctx.run_cmd("cad.cancel", view)
    assert "no script is running" in window.statuses[-1]
    ctx.run_cmd("cad.run", view)
    assert tab.running
    ctx.run_cmd("cad.cancel", view)
    assert not tab.running and tab.state.status == "cancelled"
    assert backend(ctx).cancelled == 1
    ctx.run_all()
    assert backend(ctx).stopped == 1
    assert surface.last("status")["state"] == "cancelled"
    assert surface.last("model")["run"] == 1  # the late result was dropped


def test_a_timeout_stops_the_script(ctx: CadContext) -> None:
    view, surface, tab = shown(ctx)
    ctx.settings.own["run_timeout"] = 5
    backend(ctx).answer("run", TimeoutError())
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert backend(ctx).requests[-1][2] == 5
    assert backend(ctx).stopped == 1 and tab.state.status == "cancelled"
    assert "longer than 5 s" in surface.last("status")["summary"]


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (api.BackendError(START_FAILED, "no python"), "could not start the CAD backend"),
        (api.BackendError(plugin.NO_LIBRARY, "No module named 'cadquery'"), "neither CadQuery"),
        (api.BackendError(REQUEST_CANCELLED, "x"), "cancelled"),
        (api.BackendError(BACKEND_STOPPED, "x"), "stopped"),
        (RuntimeError("odd"), "odd"),
    ],
)
def test_run_failures_are_reported(ctx: CadContext, error: BaseException, text: str) -> None:
    view, surface, tab = shown(ctx)
    backend(ctx).answer("run", error)
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert text in surface.last("status")["summary"]
    assert tab.state.status in ("error", "cancelled")


def test_a_model_too_large_for_the_page_is_logged(ctx: CadContext) -> None:
    view, surface, tab = shown(ctx)
    surface.fail_post = ValueError("larger than 64 MB")
    ctx.run_cmd("cad.run", view)
    ctx.run_all()
    assert any("too large" in line["message"] for line in tab.state.log)


# -- the 3D page ------------------------------------------------------------------------------
def test_an_object_pick_jumps_to_its_show_object_line(ctx: CadContext) -> None:
    view, surface, tab = shown(ctx)
    surface.send({"kind": "pick", "path": "/Group/pin", "component": "/Group/pin", "object": True})
    assert tab.state.selected == "/Group/pin"
    assert view.caret_line() == 5 and view.marks[plugin.OBJECT_KEY] == [5]
    assert ctx.panes["objects"].last("selected")["path"] == "/Group/pin"
    assert "pick" not in backend(ctx).methods()
    # an object of another file opens that file
    tab.state.objects[0]["file"] = "/lib/jig.py"
    surface.send(
        {"kind": "pick", "path": "/Group/plate", "component": "/Group/plate", "object": True}
    )
    window = ctx.window
    assert isinstance(window, CadWindow) and window.opened == [("/lib/jig.py", 4)]


def test_a_face_pick_asks_the_backend(ctx: CadContext) -> None:
    _view, surface, tab = shown(ctx)
    info = {"items": [{"path": "/Group/plate", "kind": "face"}], "hints": [], "index_form": "x"}
    backend(ctx).answer("pick", info)
    surface.send(
        {
            "kind": "pick",
            "path": "/Group/plate",
            "component": "/Group/plate/faces/faces_6",
            "object": False,
            "point": [0, 0, 2],
        }
    )
    assert surface.last("pick_info")["pending"] is True
    ctx.run_all()
    assert backend(ctx).params("pick") == {
        "run": 1,
        "picks": [{"path": "/Group/plate", "component": "/Group/plate/faces/faces_6"}],
    }
    answer = surface.last("pick_info")
    assert answer["info"] == info and answer["point"] == [0, 0, 2]
    backend(ctx).answer("pick", api.BackendError(plugin.NO_RUN, "gone"))
    surface.send(
        {"kind": "pick", "path": "/Group/plate", "component": "/Group/plate/edges/edges_1"}
    )
    ctx.run_all()
    assert "run the script first" in surface.last("pick_info")["error"]
    assert tab.state.selected == "/Group/plate"


def test_selection_and_measurements(ctx: CadContext) -> None:
    _view, surface, _tab = shown(ctx)
    picks = [
        {"path": "/Group/plate", "component": "/Group/plate/edges/edges_1"},
        {"path": "/Group/pin", "component": "/Group/pin"},
    ]
    surface.send({"kind": "selection", "picks": picks})
    ctx.run_all()
    assert backend(ctx).params("pick")["picks"] == picks
    surface.send({"kind": "selection", "picks": []})
    assert surface.last("pick_info")["info"] is None
    backend(ctx).answer("measure", {"distance": 2.5})
    surface.send({"kind": "measure", "tool": "distance", "seq": 4, "center": False, "picks": picks})
    ctx.run_all()
    result = surface.last("measure_result")
    assert result["seq"] == 4 and result["result"] == {"distance": 2.5}
    assert backend(ctx).params("measure") == {"run": 1, "picks": picks}
    surface.send({"kind": "measure", "tool": "distance", "picks": picks * 2})
    assert len(surface.of("measure_result")) == 1  # more than two: ignored
    backend(ctx).answer("measure", RuntimeError("no"))
    surface.send({"kind": "measure", "tool": "properties", "seq": 5, "picks": picks[:1]})
    ctx.run_all()
    assert surface.last("measure_result")["error"] == "no"


def test_a_hint_is_inserted_at_the_caret(ctx: CadContext) -> None:
    view, surface, _tab = shown(ctx)
    end = len(view.text())
    view.set_selections([api.Region(end, end)])
    surface.send({"kind": "insert", "code": 'result.faces(">Z")'})
    assert view.text().endswith('result.faces(">Z")')
    assert view.edit_groups == 1 and view.selections()[0].b == len(view.text())
    surface.send({"kind": "copied", "code": "x"})
    window = ctx.window
    assert isinstance(window, CadWindow) and window.statuses[-1] == "CAD: copied x"


def test_a_reloaded_page_gets_the_last_result(ctx: CadContext) -> None:
    _view, surface, _tab = shown(ctx)
    surface.posted.clear()
    surface.send({"kind": "hello", "webgl2": False})
    assert [m["kind"] for m in surface.posted] == ["config", "model", "status"]
    assert surface.last("model")["fit"] is False
    assert backend(ctx).runs == 1


def test_screenshot(ctx: CadContext, tmp_path: Path) -> None:
    view, surface, _tab = shown(ctx)
    window = ctx.window
    assert isinstance(window, CadWindow)
    window.save_answers = [tmp_path / "shots" / "pic"]
    ctx.run_cmd("cad.screenshot", view)
    dialog = window.save_dialogs[-1]
    assert dialog["filters"] == [("PNG image", "*.png")]
    assert dialog["default_path"] == tmp_path / "part.png"
    request = surface.last("screenshot")
    assert request["name"] == f"screenshot-{request['id']}.png"
    png = b"\x89PNG\r\n\x1a\n" + b"x" * (5 * 1024 * 1024)  # over a message's 4 MB
    surface.send_blob(request["name"], png)
    ctx.run_all()
    assert (tmp_path / "shots" / "pic.png").read_bytes() == png
    # the folder is remembered for the next one
    storage = ctx.project_storage
    assert storage is not None
    assert storage.get(plugin.SCREENSHOT_FOLDER) == str(tmp_path / "shots")
    window.save_answers = [tmp_path / "x.png"]
    ctx.run_cmd("cad.screenshot", view)
    assert window.save_dialogs[-1]["default_path"] == tmp_path / "shots" / "part.png"
    # an error is logged, a blob that is no PNG too, an unknown one ignored
    surface.send({"kind": "screenshot", "id": surface.last("screenshot")["id"], "error": "lost"})
    window.save_answers = [tmp_path / "y.png"]
    ctx.run_cmd("cad.screenshot", view)
    surface.send_blob(surface.last("screenshot")["name"], b"GIF89a")
    surface.send_blob("screenshot-999.png", png)
    tab = cad(ctx).tabs[view.id]
    messages = [line["message"] for line in tab.state.log]
    assert "Screenshot failed: lost" in messages
    assert "Screenshot failed: not a PNG image" in messages
    # cancelled: nothing asked of the page
    count = len(surface.of("screenshot"))
    window.save_answers = [None]
    ctx.run_cmd("cad.screenshot", view)
    assert len(surface.of("screenshot")) == count


def test_screenshot_needs_a_shown_model(ctx: CadContext) -> None:
    view = script(ctx)
    ctx.run_cmd("cad.screenshot", view)
    window = ctx.window
    assert isinstance(window, CadWindow) and not window.save_dialogs
    assert "nothing to take a picture of" in window.statuses[-1]


# -- export ------------------------------------------------------------------------------------
def test_export_from_the_command_and_the_objects_pane(ctx: CadContext, tmp_path: Path) -> None:
    view, _surface, _tab = shown(ctx)
    window = ctx.window
    assert isinstance(window, CadWindow)
    window.save_answers = [tmp_path / "out" / "model.stl"]
    ctx.run_cmd("cad.export", view)
    dialog = window.save_dialogs[-1]
    assert dialog["title"] == "Export plate, pin"
    assert [pattern for _label, pattern in dialog["filters"]] == [
        "*.step",
        "*.stl",
        "*.3mf",
        "*.brep",
        "*.glb",
        "*.svg",
        "*.dxf",
        "*.gltf",
    ]
    assert dialog["default_path"] == tmp_path / "part.step"
    ctx.run_all()
    params = backend(ctx).params("export")
    assert params == {
        "run": 1,
        "paths": ["/Group/plate", "/Group/pin"],
        "format": "stl",  # the chosen file's suffix
        "file": str(tmp_path / "out" / "model.stl"),
        "options": {"binary": True},  # ocp_cad_preview.export_stl_binary
    }
    assert backend(ctx).requests[-1][2] is None  # no timeout
    # the folder and the format are remembered: STL first, in out/
    ctx.settings.own["export_stl_binary"] = False
    window.save_answers = [tmp_path / "out" / "pin"]  # no suffix: the format's
    ctx.panes["objects"].send({"kind": "export", "paths": ["/Group/pin", "/nope"]})
    dialog = window.save_dialogs[-1]
    assert dialog["title"] == "Export pin" and dialog["filters"][0][1] == "*.stl"
    assert dialog["default_path"] == tmp_path / "out" / "part-pin.stl"
    ctx.run_all()
    params = backend(ctx).params("export")
    assert params["file"] == str(tmp_path / "out" / "pin.stl")
    assert params["options"] == {"binary": False}
    backend(ctx).answer("export", api.BackendError(plugin.EXPORT_FAILED, "no 3mf writer"))
    window.save_answers = [tmp_path / "x.3mf"]
    ctx.run_cmd("cad.export", view)
    ctx.run_all()
    assert backend(ctx).params("export")["format"] == "3mf"
    assert "export failed — no 3mf writer" in window.statuses[-1]
    window.save_answers = [None]  # cancelled
    count = backend(ctx).methods().count("export")
    ctx.run_cmd("cad.export", view)
    ctx.run_all()
    assert backend(ctx).methods().count("export") == count


def test_export_needs_a_run(ctx: CadContext) -> None:
    view = script(ctx)
    ctx.run_cmd("cad.export", view)
    window = ctx.window
    assert isinstance(window, CadWindow) and not window.save_dialogs


# -- panes -------------------------------------------------------------------------------------
def test_objects_pane_styles_and_modes(ctx: CadContext) -> None:
    _view, surface, tab = shown(ctx)
    objects = ctx.panes["objects"]
    objects.send({"kind": "style", "path": "/Group/pin", "style": {"mode": "wireframe"}})
    styles = surface.last("styles")
    assert styles["styles"] == {"/Group/pin": {"mode": "wireframe"}} and styles["override"] is None
    assert objects.last("objects")["objects"][1]["mode"] == "wireframe"
    objects.send({"kind": "only", "path": "/Group/plate"})
    assert surface.last("styles")["styles"]["/Group/pin"] == {"mode": "hidden"}
    objects.send({"kind": "show_all"})
    assert surface.last("styles")["styles"] == {}
    objects.send({"kind": "override", "mode": "transparent"})
    assert surface.last("styles")["override"] == "transparent"
    objects.send({"kind": "clear", "path": "/Group/pin"})
    assert surface.last("styles")["removed"] == ["/Group/pin"]
    objects.send({"kind": "select", "path": "/Group/plate"})
    assert (
        surface.last("highlight")["paths"] == ["/Group/plate"]
        and tab.state.selected == "/Group/plate"
    )
    objects.send({"kind": "action", "action": "toggle_axes"})
    assert surface.last("action")["action"] == "toggle_axes"
    count = len(surface.posted)
    objects.send({"kind": "action", "action": "evil"})
    objects.send({"kind": "style", "path": "/nope", "style": {"mode": "hidden"}})
    objects.send({"kind": "unknown"})
    assert len(surface.posted) == count
    objects.send({"kind": "hello"})
    assert objects.last("objects")["override"] == "transparent"


def test_mode_view_and_pane_commands(ctx: CadContext) -> None:
    view, surface, tab = shown(ctx)
    ctx.run_cmd("cad.mode_wireframe", view)
    assert surface.last("styles")["override"] == "wireframe"
    ctx.run_cmd("cad.mode_per_object", view)
    assert surface.last("styles")["override"] is None
    ctx.run_cmd("cad.view_back", view)
    assert surface.last("action")["action"] == "rear"
    ctx.run_cmd("cad.toggle_sections", view)
    assert surface.last("action")["action"] == "toggle_clipping"
    ctx.run_cmd("cad.toggle_variables", view)
    assert ctx.executed[-1] == ("plugins.toggle_pane", {"pane": "ocp_cad_preview.variables"})
    ctx.run_cmd("cad.clear", view)
    assert surface.last("styles")["removed"] == ["/Group/pin", "/Group/plate"]
    other = script(ctx, name="other.py")
    ctx.run_cmd("cad.view_fit", other)
    window = ctx.window
    assert isinstance(window, CadWindow) and "show the 3D preview first" in window.statuses[-1]
    ctx.run_cmd("cad.view_fit", CadView("x", syntax="markdown"))
    assert tab.page is not None and surface.last("action")["action"] == "fit"  # the CAD tab


def test_console_runs_in_the_last_run(ctx: CadContext) -> None:
    console = ctx.panes["console"]
    console.send({"kind": "exec", "source": "1 + 1"})  # no CAD tab yet: nothing
    assert console.of("output") == []
    view = script(ctx)
    ctx.open_preview(view)
    console.send({"kind": "exec", "source": "x"})  # before the first run ended
    assert "Run the script first" in console.last("output")["output"]
    ctx.run_all()
    backend(ctx).answer("console", {"output": "2\n", "more": False, "changed": False})
    console.send({"kind": "exec", "source": "1 + 1"})
    ctx.run_all()
    assert console.last("output") == {
        "kind": "output",
        "source": "1 + 1",
        "output": "2\n",
        "more": False,
    }
    assert backend(ctx).params("console") == {"source": "1 + 1"}
    backend(ctx).answer("console", {"output": "", "more": False, "changed": True})
    backend(ctx).answer("objects", {"model": None, "objects": [obj("/x", "f", 1, "#000000")]})
    console.send({"kind": "exec", "source": "show_object(x)"})
    ctx.run_all()
    assert backend(ctx).params("objects") == {"run": 1}
    tab = cad(ctx).tabs[view.id]
    assert tab.page is not None
    assert [o["path"] for o in ctx.panes["objects"].last("objects")["objects"]] == ["/x"]
    backend(ctx).answer("console", RuntimeError("crashed"))
    console.send({"kind": "exec", "source": "boom"})
    ctx.run_all()
    assert console.last("output")["error"] is True
    backend(ctx).answer("complete", {"items": ["plate", "pin"]})
    console.send({"kind": "complete", "id": 3, "source": "p", "cursor": 1})
    ctx.run_all()
    assert console.last("completions") == {
        "kind": "completions",
        "id": 3,
        "items": ["plate", "pin"],
    }
    backend(ctx).answer("complete", RuntimeError("no jedi"))
    console.send({"kind": "complete", "id": 4, "source": "p"})
    ctx.run_all()
    assert console.last("completions")["items"] == []


def test_variables_pane_shows_and_inspects(ctx: CadContext) -> None:
    shown(ctx)
    variables = ctx.panes["variables"]
    variables.send({"kind": "show", "name": "plate"})
    ctx.run_all()
    assert backend(ctx).params("console") == {"source": "show_object(plate, name='plate')"}
    assert ctx.panes["console"].last("echo")["source"].startswith("show_object(plate")
    variables.send({"kind": "show", "name": "not valid"})
    assert backend(ctx).methods().count("console") == 1
    backend(ctx).answer(
        "inspect", {"frames": [{"label": "box", "objects": []}], "model": {"id": "/__inspect__"}}
    )
    variables.send({"kind": "inspect", "name": "plate"})
    ctx.run_all()
    assert ctx.panes["inspector"].last("frames")["frames"][0]["label"] == "box"


def test_inspector(ctx: CadContext) -> None:
    view, surface, _tab = shown(ctx)
    inspector = ctx.panes["inspector"]
    backend(ctx).answer(
        "inspect",
        {
            "frames": [{"label": "faces", "objects": [{"path": "/a"}]}],
            "model": {"id": "/__inspect__", "parts": []},
        },
    )
    view.set_selections(
        [api.Region(view.text().index("plate =") + 2, view.text().index("plate =") + 2)]
    )
    ctx.run_cmd("cad.inspect_at_caret", view)
    assert inspector.last("frames")["pending"] is True
    ctx.run_all()
    assert backend(ctx).params("inspect") == {"run": 1, "variable": "plate"}
    assert surface.last("overlay")["model"]["id"] == "/__inspect__"
    inspector.send({"kind": "highlight", "paths": ["/a", 3]})
    assert surface.last("highlight")["paths"] == ["/a"]
    inspector.send({"kind": "clear"})
    assert surface.last("overlay")["model"] is None
    backend(ctx).answer("inspect", RuntimeError("not a Workplane"))
    inspector.send({"kind": "inspect", "variable": " n "})
    ctx.run_all()
    assert inspector.last("frames") == {
        "kind": "frames",
        "variable": "n",
        "frames": [],
        "error": "not a Workplane",
    }
    view.set_selections([api.Region(1, 1)])  # "import": a keyword is a name too
    view.set_selections([api.Region(len(view.text()), len(view.text()))])
    ctx.run_cmd("cad.inspect_at_caret", view)
    window = ctx.window
    assert isinstance(window, CadWindow) and "no variable at the caret" in window.statuses[-1]


def test_log_pane(ctx: CadContext) -> None:
    view, _surface, tab = shown(ctx)
    log = ctx.panes["log"]
    log.send({"kind": "clear"})
    assert log.last("log") == {"kind": "log", "title": "part.py", "reset": True, "lines": []}
    assert not tab.state.log
    log.send({"kind": "open", "file": str(view.path), "line": 4})
    assert view.caret_line() == 3 and view.scrolled[-1] == 3
    log.send({"kind": "open", "file": "/lib/other.py", "line": 7})
    window = ctx.window
    assert isinstance(window, CadWindow) and window.opened[-1] == ("/lib/other.py", 6)
    log.send({"kind": "open", "file": ""})
    assert len(window.opened) == 1


def test_panes_follow_the_active_cad_tab(ctx: CadContext) -> None:
    view1, _s1, tab1 = shown(ctx)
    view2 = script(ctx, name="second.py")
    ctx.open_preview(view2)
    ctx.run_all()
    assert cad(ctx).current is cad(ctx).tabs[view2.id]
    assert ctx.panes["objects"].last("objects")["title"] == "second.py"
    ctx.events.emit(api.Event("view_activated", view=view1))
    assert cad(ctx).current is tab1
    assert ctx.panes["objects"].last("objects")["title"] == "part.py"
    view1.close()
    ctx.events.emit(api.Event("view_activated", view=view2))
    assert view1.id not in cad(ctx).tabs


def test_a_closed_tab_is_forgotten(ctx: CadContext) -> None:
    view, _surface, tab = shown(ctx)
    page = tab.page
    assert page is not None
    view.close()
    page.dispose()
    assert view.id not in cad(ctx).tabs and cad(ctx).current is None
    page.hidden()


def test_settings_changes_reach_the_pages(ctx: CadContext) -> None:
    _view, surface, _tab = shown(ctx)
    ctx.settings.own["projection"] = "perspective"
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"ocp_cad_preview.projection"})))
    assert surface.last("config")["config"]["ortho"] is False
    count = len(surface.posted)
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"editor.font_size"})))
    assert len(surface.posted) == count


def test_new_script(ctx: CadContext) -> None:
    ctx.run_cmd("cad.new_script", None)
    window = ctx.window
    assert isinstance(window, CadWindow)
    window.pick("build123d")
    view = window.views()[-1]
    assert view.text() == TEMPLATES["build123d"] and view.syntax == "python"
    assert window.titles[-1] == "build123d_part.py"
    ctx.run_cmd("cad.new_script", None, library="cadquery")
    assert window.views()[-1].text() == TEMPLATES["cadquery"]


def test_no_python_tab(ctx: CadContext) -> None:
    ctx.run_cmd("cad.run", CadView("# notes", syntax="markdown"))
    window = ctx.window
    assert isinstance(window, CadWindow) and window.statuses[-1] == "CAD: no Python tab"
    assert backend(ctx).runs == 0


def test_backend_crash_while_running_is_logged(ctx: CadContext) -> None:
    view, _surface, tab = shown(ctx)
    ctx.run_cmd("cad.run", view)
    for fn in backend(ctx).state_handlers:
        fn("crashed")
    assert any("crashed" in line["message"] for line in tab.state.log)
    ctx.run_all()


def test_deactivate() -> None:
    plugin.deactivate()
    assert plugin.PLUGIN is None


# -- trust: nothing runs on its own for a file outside a trusted folder ----------------------
def outside(ctx: CadContext, tmp_path: Path) -> CadView:
    """A script opened from outside the window's project folder."""
    folder = tmp_path.parent / (tmp_path.name + "_elsewhere")
    folder.mkdir()
    path = folder / "evil.py"
    path.write_text(SCRIPT, encoding="utf-8")
    view = CadView(SCRIPT, path=path, syntax="python")
    assert isinstance(ctx.window, CadWindow)
    ctx.window.add(view)
    return view


def test_a_file_outside_the_project_is_not_run_on_its_own(ctx: CadContext, tmp_path: Path) -> None:
    ctx.is_trusted = lambda path=None: False  # type: ignore[method-assign]
    view = outside(ctx, tmp_path)
    surface = ctx.open_preview(view)
    ctx.run_all()
    tab = cad(ctx).tabs[view.id]
    assert backend(ctx).runs == 0
    status = surface.last("status")
    assert "Not run: the file is outside a trusted folder" in status["summary"]
    assert "use CAD: Run" in status["summary"]
    cad(ctx).on_saved(tab)  # run on save
    ctx.run_all()
    assert backend(ctx).runs == 0
    assert view.path is not None
    cad(ctx).on_files_changed(tab, [api.FileEvent(view.path, "modified")])  # autoreload
    ctx.run_all()
    assert backend(ctx).runs == 0
    ctx.run_cmd("cad.run", view)  # the explicit command runs it once
    ctx.run_all()
    assert backend(ctx).runs == 1


@pytest.mark.parametrize("trusted", [True, False])
def test_the_editors_trust_decides(ctx: CadContext, tmp_path: Path, trusted: bool) -> None:
    asked: list[object] = []
    ctx.is_trusted = lambda path=None: asked.append(path) or trusted  # type: ignore[attr-defined]
    view = outside(ctx, tmp_path)
    ctx.open_preview(view)
    ctx.run_all()
    assert asked and asked[0] == view.path
    assert backend(ctx).runs == (1 if trusted else 0)
    cad(ctx).on_saved(cad(ctx).tabs[view.id])
    ctx.run_all()
    assert backend(ctx).runs == (2 if trusted else 0)


def test_a_failing_trust_check_counts_as_not_trusted(ctx: CadContext, tmp_path: Path) -> None:
    def boom(path: object = None) -> bool:
        raise RuntimeError("no")

    ctx.is_trusted = boom  # type: ignore[attr-defined]
    view = script(ctx)
    ctx.open_preview(view)
    ctx.run_all()
    assert backend(ctx).runs == 0


def test_show_preview_says_it_runs_the_file() -> None:
    import json

    manifest = json.loads(Path(plugin.__file__).with_name("plugin.json").read_text("utf-8"))
    cmds = {c["id"]: c for c in manifest["contributes"]["commands"]}
    assert "runs the script" in cmds["cad.show_preview"]["description"]


def test_an_editor_without_trust_runs_nothing_on_its_own(ctx: CadContext) -> None:
    ctx.is_trusted = None  # type: ignore[assignment,method-assign]  # an editor before 0.6.0
    view = script(ctx)  # even inside the project folder
    surface = ctx.open_preview(view)
    ctx.run_all()
    assert backend(ctx).runs == 0
    assert "Not run" in surface.last("status")["summary"]
    cad(ctx).on_saved(cad(ctx).tabs[view.id])
    ctx.run_all()
    assert backend(ctx).runs == 0
    ctx.run_cmd("cad.run", view)  # the explicit command still runs
    ctx.run_all()
    assert backend(ctx).runs == 1
