"""The pure modules of the CAD preview: the script helpers, the settings, export paths and
the per-tab run state (no editor API)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ocp_cad_preview import debugging, exports, scripts
from ocp_cad_preview.model import RunState, clean_style, merge
from ocp_cad_preview.settings import Settings

from .cad_data import error_result, obj, sample_model


# -- scripts ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "library"),
    [
        ("import cadquery as cq\n", "cadquery"),
        ("import cadquery\r\nx = 1\r\n", "cadquery"),
        ("from cadquery import Workplane\n", "cadquery"),
        ("from cadquery.occ_impl.shapes import Solid\n", "cadquery"),
        ("from build123d import *\n", "build123d"),
        ("import numpy as np, build123d as bd  # both\n", "build123d"),
        ("try:\n    import cadquery as cq\nexcept ImportError:\n    pass\n", "cadquery"),
        ("import cadquery as cq\nfrom build123d import Box\n", "mixed"),
        ("import os\nprint('cadquery')\n", None),
        ("# import cadquery\nx = 'from build123d import *'\n", None),
        ("import cadquery_ocp\n", None),
        ("", None),
    ],
)
def test_detect_library(text: str, library: str | None) -> None:
    assert scripts.detect_library(text) == library
    # the preview provider's content condition agrees (API 1.3: re.MULTILINE, first 64 KB)
    content = re.compile(scripts.CAD_CONTENT, re.MULTILINE)
    assert bool(content.search(text)) == (library is not None)


def test_the_content_condition_is_short_enough_for_the_editor() -> None:
    assert len(scripts.CAD_CONTENT) <= 1000
    content = re.compile(scripts.CAD_CONTENT, re.MULTILINE)
    assert content.search("import os, cadquery.vis\n")
    assert not content.search("from build123dx import a\n")


def test_error_frame_is_the_innermost_in_the_script(tmp_path: Path) -> None:
    script = str(tmp_path / "part.py")
    err = error_result(script, 7)["error"]
    frame = scripts.error_frame(err, script)
    assert frame is not None and frame["line"] == 7
    # spelled differently by the backend (a container): not the script — map_paths first
    assert scripts.error_frame(err, "/work/part.py") is None
    assert scripts.error_frame(err, str(tmp_path / "other.py")) is None
    assert scripts.error_frame(None, script) is None
    assert scripts.error_frame({"frames": [{"file": script, "line": 0}]}, script) is None


def test_problem_frames_and_mapped_paths(tmp_path: Path) -> None:
    script = str(tmp_path / "part.py")
    result = error_result("/work/part.py", 7)
    result["objects"] = [{"path": "/Group/a", "file": "/work/part.py"}, {"path": "/b"}]
    result["imports"] = ["/work/jig.py", 3, ""]
    local = {"/work/part.py": script, "/work/jig.py": str(tmp_path / "jig.py")}
    scripts.map_paths(result, local.get)
    frames = result["error"]["frames"]
    assert [f["file"] for f in frames] == [
        "/elsewhere/lib.py",
        script,
        "/site-packages/cadquery/cq.py",
    ]
    assert result["objects"][0]["file"] == script and "file" not in result["objects"][1]
    assert result["imports"] == [str(tmp_path / "jig.py")]
    # the script's innermost frame, and the innermost of all (in another file)
    rows = scripts.problem_frames(result["error"], script)
    assert [(f["line"], mine) for f, mine in rows] == [(7, True), (99, False)]
    assert scripts.problem_frames(result["error"], "/nowhere.py")[0][0]["line"] == 99
    assert scripts.problem_frames(None, script) == []
    only = {"frames": [{"file": script, "line": 3}]}
    assert [(f["line"], mine) for f, mine in scripts.problem_frames(only, script)] == [(3, True)]
    scripts.map_paths(None, local.get)  # nothing to do


def test_error_summary() -> None:
    assert scripts.error_summary({"type": "ValueError", "message": "No  pending\nwires"}) == (
        "ValueError: No pending wires"
    )
    assert scripts.error_summary({"type": "KeyError"}) == "KeyError"
    assert scripts.error_summary(None) == "error"
    assert len(scripts.error_summary({"type": "E", "message": "x" * 999}, 50)) == 50


@pytest.mark.parametrize(
    ("text", "pos", "name"),
    [
        ('result.faces(">Z")', 3, "result"),
        ('result.faces(">Z")', 6, "result"),
        ('result.faces(">Z")', 8, "result.faces"),
        ("a.b", 3, "a.b"),
        ("x = plate", 9, "plate"),
        ("x = 12", 6, None),
        ("x = ", 3, None),
        ("", 0, None),
        ("_private", 2, "_private"),
    ],
)
def test_identifier_at(text: str, pos: int, name: str | None) -> None:
    assert scripts.identifier_at(text, pos) == name


def test_line_offsets() -> None:
    text = "a = 1\r\n    b = 2\n\nlast"
    assert scripts.line_offsets(text, 1) == (0, 5)
    assert scripts.line_offsets(text, 2) == (11, 16)
    assert text[11:16] == "b = 2"
    assert scripts.line_offsets(text, 3) == (17, 17)
    assert scripts.line_offsets(text, 4) == (18, 22)
    assert scripts.line_offsets(text, 5) is None
    assert scripts.line_offsets(text, 0) is None


def test_templates_are_cad_scripts() -> None:
    for library, text in scripts.TEMPLATES.items():
        assert scripts.detect_library(text) == library
        compile(text, "template.py", "exec")
        assert "show_object(" in text


def test_summarize_names() -> None:
    assert scripts.summarize_names(["a", "b"]) == "a, b"
    assert scripts.summarize_names(["a", "b", "c", "d", "e"]) == "a, b, c and 2 more"


# -- settings --------------------------------------------------------------------------------
def test_settings_defaults_and_bad_values() -> None:
    assert Settings.read(lambda k, d: d) == Settings()
    bad = {
        "run_timeout": -5,
        "transparency": 7,
        "deviation": "fine",
        "projection": "fisheye",
        "edge_color": "red",
        "default_mode": "x",
        "grid": "yes",
        "auto_open_panes": ["log", "nope", "objects"],
        "autoreload": "on",
        "export_stl_binary": 0,
    }
    s = Settings.read(lambda k, d: bad.get(k, d))
    assert s.run_timeout == 0.0
    assert s.transparency == 1.0
    assert s.deviation == Settings().deviation
    assert s.projection == "ortho" and s.edge_color == "#707070" and s.default_mode == "shaded"
    assert s.grid is False
    assert s.auto_open_panes == ("objects", "log")
    assert s.autoreload is True and s.watch_imports is True and s.export_stl_binary is True
    assert Settings.read(lambda k, d: False if k == "auto_open_panes" else d).auto_open_panes == ()


def test_settings_for_the_backend_and_the_page() -> None:
    s = Settings(
        deviation=0.05, edge_color="#112233", projection="perspective", control="trackball"
    )
    assert s.run_settings() == {
        "deviation": 0.05,
        "angular_tolerance": 0.3,
        "edge_color": "#112233",
        "default_color": "#e8b024",
        "default_alpha": 1.0,
        "transparency": 0.5,
    }
    page = s.viewer_config()
    assert page["ortho"] is False and page["control"] == "trackball"
    assert page["edge_color"] == "#112233" and page["fit"] is False


# -- exports ---------------------------------------------------------------------------------
def test_default_paths(tmp_path: Path) -> None:
    script = tmp_path / "parts" / "bracket.py"
    assert exports.default_path(script, tmp_path, "step") == script.with_suffix(".step")
    assert exports.default_path(script, tmp_path, "stl", ["lid"]) == (
        tmp_path / "parts" / "bracket-lid.stl"
    )
    assert exports.default_path(script, None, "gltf", ["a", "b"]).name == "bracket.glb"
    assert exports.default_path(None, tmp_path, "png") == tmp_path / "model.png"
    assert exports.default_path(None, None, "3mf").parent == Path.home()
    # the folder used last (absolute only)
    last = str(tmp_path / "out")
    assert (
        exports.default_path(script, tmp_path, "stl", folder=last)
        == tmp_path / "out" / "bracket.stl"
    )
    assert exports.default_path(script, tmp_path, "stl", folder="rel").parent == script.parent


def test_save_dialog_filters_and_formats(tmp_path: Path) -> None:
    filters = exports.export_filters("stl")
    assert filters[0] == ("STL (mesh)", "*.stl") and len(filters) == 8
    assert all(";" not in pattern for _label, pattern in filters)  # one suffix each
    assert exports.export_filters("nope")[0][1] == "*.step"
    assert exports.format_of("a.STP") == "step" and exports.format_of("a.glb") == "gltf"
    assert exports.format_of(tmp_path / "a.gltf") == "gltf"
    assert exports.format_of("a.txt", "stl") == "stl"
    assert exports.with_suffix(tmp_path / "out", "stl") == tmp_path / "out.stl"
    assert exports.with_suffix(tmp_path / "out.v2", "step") == tmp_path / "out.v2.step"
    assert exports.with_suffix(tmp_path / "a.stp", "step") == tmp_path / "a.stp"
    assert exports.with_suffix(tmp_path / "pic", "png") == tmp_path / "pic.png"
    assert exports.safe_stem("my part/v2") == "my_part_v2"


def test_screenshot_blobs_and_write(tmp_path: Path) -> None:
    assert exports.screenshot_name(12) == "screenshot-12.png"
    assert exports.screenshot_id("screenshot-12.png") == 12
    assert exports.screenshot_id("other.png") is None
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 8
    assert exports.check_png(png) == png
    with pytest.raises(ValueError):
        exports.check_png(b"GIF89a")
    out = exports.write_file(tmp_path / "a" / "b.png", png)
    assert out.read_bytes() == png


# -- debugging -------------------------------------------------------------------------------
def test_the_debug_configuration(tmp_path: Path) -> None:
    script = tmp_path / "part.py"
    plugin_dir = tmp_path / "plugins" / "ocp_cad_preview"
    config = debugging.launch_config(
        script, tmp_path, plugin_dir, settings={"deviation": 0.1}, out="C:/tmp/x"
    )
    assert config["module"] == "u3k_cad_debug" and config["args"] == [str(script)]
    assert config["cwd"] == str(tmp_path) and config["name"] == "CAD: part.py"
    assert config["rules"] == [{"path": str(plugin_dir / "backend"), "include": False}]
    env = json.loads(config["env"]["U3K_CAD_DEBUG"])
    assert env == {"settings": {"deviation": 0.1}, "out": "C:/tmp/x", "root": str(tmp_path)}
    assert debugging.runner_folder(plugin_dir) == plugin_dir / "backend" / "_debug"
    assert (debugging.runner_folder(Path(exports.__file__).parent) / "u3k_cad_debug.py").is_file()


def test_debug_expressions_and_answers(tmp_path: Path) -> None:
    assert debugging.snapshot_expression(3) == "__u3k_cad__.snapshot(locals(), 3)"
    expr = debugging.call_expression("pick", {"run": "debug:3", "x": "it's"})
    assert expr == """__u3k_cad__.call('pick', '{"run": "debug:3", "x": "it\\'s"}')"""
    assert eval(expr.removeprefix("__u3k_cad__.call"))[1] == '{"run": "debug:3", "x": "it\'s"}'
    assert debugging.call_expression("inspect", {}, scope=True).endswith(
        ", {**globals(), **locals()})"
    )
    # debugpy shows a str as its repr
    path = tmp_path / "snapshot-1.json"
    path.write_text('{"run": "debug:1"}', encoding="utf-8")
    assert debugging.answer_text(repr(str(path))) == str(path)
    assert debugging.load_answer(debugging.answer_text(repr(str(path)))) == {"run": "debug:1"}
    assert debugging.load_answer(' {"inline": true}') == {"inline": True}
    assert debugging.answer_text("not a literal(") == "not a literal("
    assert debugging.answer_text("42") == "42"


def test_debug_variable_rows_and_places(tmp_path: Path) -> None:
    api = pytest.importorskip("untitled3000.api")  # not in the CAD backend jobs' Python
    variables = [
        api.Variable("special variables", "", None, 5),
        api.Variable("__name__", "'__main__'", "str"),
        api.Variable("plate", "<cadquery.Workplane>", "Workplane", 9),
        api.Variable("n", "3", "int"),
    ]
    rows = debugging.variable_rows(variables, ["plate"])
    assert rows == [
        {"name": "plate", "type": "Workplane", "value": "<cadquery.Workplane>", "cad": True},
        {"name": "n", "type": "int", "value": "3", "cad": False},
    ]
    snap = {"variables": [{"name": "plate", "cad": True}, {"name": "n", "cad": False}, 3]}
    assert debugging.cad_names(snap) == ["plate"] and debugging.cad_names(None) == []
    frame = api.StackFrame(7, "<module>", tmp_path / "part.py", 11)
    assert debugging.stop_place(api.StoppedEvent("breakpoint", 1, 7, [frame])) == "part.py:12"
    assert debugging.stop_place(api.StoppedEvent("pause", 1, None, [])) == ""


# -- the run state ---------------------------------------------------------------------------
def ok(objects: list[dict], *, run: int = 1, model: dict | None = None, log: list | None = None):
    return {
        "run": run,
        "status": "ok",
        "library": "cadquery",
        "model": model if model is not None else sample_model(),
        "objects": objects,
        "variables": [{"name": "a", "type": "int", "value": "1", "cad": False}],
        "error": None,
        "log": log or [],
        "duration_ms": 5,
    }


def test_a_run_and_its_messages() -> None:
    state = RunState()
    state.begin()
    assert state.status == "running"
    assert state.progress({"log": {"level": "stdout", "message": "one", "time": 1.0}})
    lines = state.apply(
        ok(
            [obj("/plate", "f.py", 5, "#e8b024")],
            log=[
                {"level": "stdout", "message": "one", "time": 1.0},
                {"level": "weird", "message": "two"},
            ],
        )
    )
    assert [line["message"] for line in lines] == ["two"]  # "one" was streamed already
    assert lines[0]["level"] == "info"
    assert [line["message"] for line in state.log] == ["one", "two"]
    assert state.status == "ok" and state.runs == 1 and state.run == 1
    page = state.page_model(fit=True)
    assert page["kind"] == "model" and page["fit"] is True and page["model"]["id"] == "/Group"
    objects = state.objects_message("f.py")["objects"]
    assert objects[0]["name"] == "plate" and objects[0]["mode"] == "default"
    assert state.variables_message()["variables"][0]["name"] == "a"
    assert state.problems() == []


def test_an_error_keeps_the_model_and_lists_problems() -> None:
    state = RunState()
    state.apply(ok([obj("/plate", "f.py", 5, "#e8b024")]))
    state.apply(error_result("f.py", 3))
    assert state.status == "error" and state.model is not None and state.objects
    problems = state.problems()
    assert problems[0]["message"] == "ValueError: boom"
    assert problems[0]["line"] == 99  # innermost first
    assert [p["line"] for p in problems] == [99, 3, 40]
    assert state.page_status("x") == {
        "kind": "status",
        "state": "error",
        "summary": "x",
        "duration_ms": 10,
        "has_model": True,
    }
    state.failed("could not start")
    assert state.problems()[0]["message"] == "ValueError: boom"
    fresh = RunState()
    fresh.failed("could not start")
    assert fresh.problems() == [{"message": "could not start", "file": None, "line": None}]
    assert fresh.apply(None) == [] and fresh.status == "error"


def test_styles_survive_runs_unless_told_otherwise() -> None:
    state = RunState()
    state.apply(ok([obj("/plate", "f", 1, "#fff000"), obj("/pin", "f", 2, "#000fff")]))
    assert state.set_style("/plate", {"mode": "wireframe", "color": "#FF0000", "alpha": 3})
    assert state.styles["/plate"] == {"mode": "wireframe", "color": "#ff0000", "alpha": 1.0}
    assert not state.set_style("/nope", {"mode": "hidden"})
    state.set_style("/pin", {"mode": "nonsense", "color": "#xyzxyz"})
    assert "/pin" not in state.styles
    state.apply(ok([obj("/plate", "f", 1, "#fff000")], run=2))
    assert state.styles == {"/plate": {"mode": "wireframe", "color": "#ff0000", "alpha": 1.0}}
    state.set_style("/plate", {"reset": True})
    assert state.styles == {}
    state.set_style("/plate", {"mode": "hidden"})
    state.override = "transparent"
    state.apply(ok([obj("/plate", "f", 1, "#fff000")], run=3), preserve=False)
    assert state.styles == {} and state.override is None


def test_only_show_all_and_clear() -> None:
    state = RunState()
    asm = obj("/asm", "f", 1, "#111111", children=["/asm/lid", "/asm/box"])
    lid = obj("/asm/lid", "f", 2, "#222222", parent="/asm")
    box = obj("/asm/box", "f", 3, "#333333", parent="/asm")
    other = obj("/other", "f", 4, "#444444")
    state.apply(ok([asm, lid, box, other]))
    state.set_style("/other", {"color": "#abcdef"})
    state.only("/asm/lid")
    assert state.styles == {
        "/asm/box": {"mode": "hidden"},
        "/other": {"color": "#abcdef", "mode": "hidden"},
    }
    state.only("/asm")
    assert state.styles == {"/other": {"color": "#abcdef", "mode": "hidden"}}
    state.show_all()
    assert state.styles == {"/other": {"color": "#abcdef"}}
    state.selected = "/asm/lid"
    state.clear("/asm")
    assert state.removed == {"/asm", "/asm/lid", "/asm/box"} and state.selected is None
    assert [o["path"] for o in state.objects_message()["objects"]] == ["/other"]
    state.clear()
    assert state.objects_message()["objects"] == []
    assert state.page_model(fit=False)["removed"] == ["/asm", "/asm/box", "/asm/lid", "/other"]
    state.apply(ok([other], run=2))
    assert state.removed == set()


def test_clear_before_run_off_keeps_earlier_objects() -> None:
    state = RunState()
    state.apply(ok([obj("/plate", "f", 1, "#e8b024"), obj("/pin", "f", 2, "#5b9bd5")]))
    model = sample_model()
    model["parts"] = [p for p in model["parts"] if p["id"] == "/Group/plate"]
    state.apply(ok([obj("/plate", "f", 1, "#e8b024")], run=2, model=model), clear_before=False)
    assert [o["path"] for o in state.objects] == ["/plate", "/pin"]
    assert state.objects[1]["stale"] is True
    assert state.model is not None
    assert [p["id"] for p in state.model["parts"]] == ["/Group/plate", "/Group/pin"]
    out, objects = merge(sample_model(), [], sample_model(), [])
    assert objects == [] and out["id"] == "/Group"


def test_clean_style_and_replace_objects() -> None:
    assert clean_style({"mode": "hidden", "color": "#ABCDEF", "alpha": -1}) == {
        "mode": "hidden",
        "color": "#abcdef",
        "alpha": 0.0,
    }
    assert clean_style({"alpha": True, "color": "#12345"}) == {}
    assert clean_style("x") == {}
    state = RunState()
    state.apply(ok([obj("/plate", "f", 1, "#e8b024")]))
    state.clear()
    state.replace_objects({"model": None, "objects": [obj("/x", "f", 9, "#000000")]})
    assert state.model is None and [o["path"] for o in state.objects] == ["/x"]
    assert state.removed == set()
    state.replace_objects("bad")
    assert [o["path"] for o in state.objects] == ["/x"]


def test_edge_colours_other_than_the_default_go_to_the_page() -> None:
    state = RunState()
    state.apply(
        ok(
            [
                obj("/Group/plate", "f", 1, "#e8b024"),
                obj("/Group/pin", "f", 2, "#5b9bd5", edge_color="#FF0000"),
                obj("/Group/odd", "f", 3, "#5b9bd5", edge_color="red"),
            ]
        )
    )
    assert state.page_model(fit=False, edge_color="#707070")["edge_colors"] == {
        "/Group/pin": "#ff0000"
    }
    assert len(state.page_model(fit=False)["edge_colors"]) == 2
