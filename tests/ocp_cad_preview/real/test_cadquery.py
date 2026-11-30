"""The backend with a real CadQuery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ocp_cad_preview.backend import server as srv
from ocp_cad_preview.backend.server import Handlers

from ..fakes import FakeServer, RpcError
from .conftest import needs, objects_by_name, run, write


@pytest.fixture(autouse=True)
def _cadquery() -> None:
    needs("cadquery")


PLATE = """\
    import cadquery as cq
    from jig import HOLE

    plate = cq.Workplane("XY").box(40, 20, 5).faces(">Z").workplane().hole(HOLE)
    print("built", plate.val().isValid())
    show_object(plate, options={"color": (255, 0, 0), "alpha": 0.25})
    pin = cq.Workplane("XY").cylinder(10, 2).translate((30, 0, 0))
    show_object(pin, name="pin", options={"rgba": (0, 0, 255, 0.5)})
    log("done", 1)
    """


def make_project(project: Path, hole: float = 4.0) -> Path:
    write(project / "jig.py", f"HOLE = {hole}\n")
    return write(project / "part.py", PLATE)


def face_index(handlers: Handlers, path: str, selector: str) -> int:
    """The viewer's face number of ``selector``'s face of the shown object (IsSame)."""
    wp = handlers.runner.namespace[path.rsplit("/", 1)[-1]]
    target = wp.faces(selector).val().wrapped
    leaf = handlers.model.leaves[path]
    (index,) = [i for i, f in enumerate(leaf.subs("face")) if f.IsSame(target)]
    return index


def test_run_shows_objects_with_options(
    handlers: Handlers, project: Path, server: FakeServer
) -> None:
    result = run(handlers, make_project(project))
    assert result["status"] == "ok", result["error"]
    assert result["library"] == "cadquery"
    objs = objects_by_name(result)
    assert list(objs) == ["plate", "pin"]
    plate, pin = objs["plate"], objs["pin"]
    assert plate["path"] == "/Group/plate" and plate["kind"] == "cadquery.Workplane"
    assert plate["color"] == "#ff0000" and plate["alpha"] == pytest.approx(0.75)
    assert pin["color"] == "#0000ff" and pin["alpha"] == pytest.approx(0.5)
    assert plate["line"] == 6 and pin["line"] == 8 and plate["file"].endswith("part.py")
    model = result["model"]
    assert {"instances", "shapes"} <= set(model)
    assert model["shapes"]["id"] == "/Group"
    assert [p["id"] for p in model["shapes"]["parts"]] == ["/Group/plate", "/Group/pin"]
    assert model["instances"][0]["vertices"]["codec"] == "b64"
    json.dumps(result)  # JSON-ready as a whole
    levels = [(entry["level"], entry["message"]) for entry in result["log"]]
    assert ("stdout", "built True") in levels and ("info", "done 1") in levels
    assert [p["log"]["message"] for p in server.progressed if "log" in p][:1] == ["built True"]
    names = {v["name"]: v for v in result["variables"]}
    assert names["plate"]["cad"] is True and names["plate"]["type"] == "cadquery.Workplane"
    assert "cq" not in names and "show_object" not in names and "HOLE" in names


def test_error_keeps_the_previous_objects(handlers: Handlers, project: Path) -> None:
    script = make_project(project)
    first = run(handlers, script)
    broken = run(
        handlers,
        script,
        """\
        import cadquery as cq
        x = cq.Workplane().box(1, 1, 1)
        show_object(x)
        x.faces(">Z").fillet(5)
        """,
    )
    assert broken["status"] == "error" and broken["model"] is None
    assert broken["run"] == first["run"] + 1
    assert [o["name"] for o in broken["objects"]] == ["plate", "pin"]
    frames = broken["error"]["frames"]
    assert frames and frames[-1]["line"] == 4 and frames[-1]["file"].endswith("part.py")
    assert all("site-packages" not in f["file"] for f in frames)
    # the kept objects still answer picks with the new run number
    out = handlers.pick(
        {"run": broken["run"], "picks": [{"component": "/Group/plate/faces/faces_0"}]}
    )
    assert out["items"][0]["kind"] == "face"
    with pytest.raises(RpcError) as e:
        handlers.pick({"run": first["run"], "picks": [{"component": "/Group/plate"}]})
    assert e.value.code == srv.NO_RUN


def test_jig_modules_are_reimported(handlers: Handlers, project: Path) -> None:
    script = make_project(project, hole=4.0)
    run(handlers, script)
    area1 = handlers.runner.namespace["plate"].faces(">Z").val().Area()
    write(project / "jig.py", "HOLE = 8.0\n")
    run(handlers, script)
    area2 = handlers.runner.namespace["plate"].faces(">Z").val().Area()
    assert area2 < area1


def test_pick_maps_to_the_brep_face(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    top = face_index(handlers, "/Group/plate", ">Z")
    out = handlers.pick(
        {
            "run": result["run"],
            "picks": [{"path": "/Group/plate", "component": f"/Group/plate/faces/faces_{top}"}],
        }
    )
    (item,) = out["items"]
    assert item["kind"] == "face" and item["index"] == top and item["geom_type"] == "PLANE"
    assert item["normal"] == pytest.approx([0, 0, 1])
    assert item["center"][2] == pytest.approx(2.5)
    assert item["size"] == pytest.approx(40 * 20 - 3.141592653589793 * 2**2, rel=1e-6)
    assert item["bbox"]["zmin"] == pytest.approx(2.5)
    # verified selector hints (backend/hints.py), the index form in .faces() positions
    codes = [h["code"] for h in out["hints"]]
    assert '.faces(">Z")' in codes and all(h["count"] == 1 for h in out["hints"])
    wp = handlers.runner.namespace["plate"]
    picked_face = eval("wp" + out["index_form"], {"wp": wp})
    assert (
        picked_face.val().isSame(wp.faces(">Z").val())
        if hasattr(picked_face, "val")
        else (picked_face.isSame(wp.faces(">Z").val()))
    )
    # the translated pin: placed where the viewer draws it
    pin = handlers.pick(
        {"run": result["run"], "picks": [{"component": "/Group/pin/faces/faces_0"}]}
    )
    assert pin["items"][0]["bbox"]["xmin"] == pytest.approx(28, abs=1e-6)
    hole = [
        i
        for i in range(len(handlers.model.leaves["/Group/plate"].subs("face")))
        if handlers.pick(
            {"run": result["run"], "picks": [{"component": f"/Group/plate/faces/faces_{i}"}]}
        )["items"][0]["geom_type"]
        == "CYLINDER"
    ]
    cyl = handlers.pick(
        {"run": result["run"], "picks": [{"component": f"/Group/plate/faces/faces_{hole[0]}"}]}
    )
    assert cyl["items"][0]["radius"] == pytest.approx(2.0)
    assert cyl["items"][0]["axis"]["direction"] == pytest.approx([0, 0, 1]) or cyl["items"][0][
        "axis"
    ]["direction"] == pytest.approx([0, 0, -1])


def test_pick_edges_vertices_and_objects(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    r = result["run"]
    edge = handlers.pick({"run": r, "picks": [{"component": "/Group/plate/edges/edges_0"}]})[
        "items"
    ][0]
    assert edge["kind"] == "edge" and edge["size"] > 0
    vertex = handlers.pick(
        {"run": r, "picks": [{"component": "/Group/plate/vertices/vertices_0"}]}
    )["items"][0]
    assert vertex["kind"] == "vertex" and len(vertex["center"]) == 3
    whole = handlers.pick({"run": r, "picks": [{"component": "/Group/plate"}]})["items"][0]
    assert whole["kind"] == "solid" and whole["size"] == pytest.approx(
        40 * 20 * 5 - 3.141592653589793 * 4 * 5
    )
    with pytest.raises(RpcError) as e:
        handlers.pick({"run": r, "picks": [{"component": "/Group/plate/faces/faces_999"}]})
    assert e.value.code == srv.BAD_REQUEST


def test_measure(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    r = result["run"]
    top = face_index(handlers, "/Group/plate", ">Z")
    bottom = face_index(handlers, "/Group/plate", "<Z")
    side = face_index(handlers, "/Group/plate", ">X")
    m = handlers.measure(
        {
            "run": r,
            "picks": [
                {"component": f"/Group/plate/faces/faces_{top}"},
                {"component": f"/Group/plate/faces/faces_{bottom}"},
            ],
        }
    )
    assert m["distance"] == pytest.approx(5.0)
    assert m["angle_deg"] == pytest.approx(180.0)
    assert m["center_distance"] == pytest.approx(5.0)
    m = handlers.measure(
        {
            "run": r,
            "picks": [
                {"component": f"/Group/plate/faces/faces_{top}"},
                {"component": f"/Group/plate/faces/faces_{side}"},
            ],
        }
    )
    assert m["angle_deg"] == pytest.approx(90.0)
    one = handlers.measure({"run": r, "picks": [{"component": "/Group/plate"}]})
    assert one["volume"] == pytest.approx(40 * 20 * 5 - 3.141592653589793 * 4 * 5)
    assert one["area"] > 0 and one["distance"] is None
    m = handlers.measure(
        {"run": r, "picks": [{"component": "/Group/plate"}, {"component": "/Group/pin"}]}
    )
    assert m["distance"] == pytest.approx(30 - 2 - 20)


def test_inspect_workplane_stack(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    out = handlers.inspect({"run": result["run"], "variable": "plate"})
    frames = out["frames"]
    assert len(frames) >= 3
    assert frames[0]["plane"]["z_dir"] == pytest.approx([0, 0, 1])
    solid = [o for f in frames for o in f["objects"] if o["type"] == "Solid"]
    assert solid and solid[0]["path"].startswith("/__inspect__/")
    assert out["model"]["shapes"]["id"] == "/__inspect__"
    face_frame = [f for f in frames if any(o["type"] == "Face" for o in f["objects"])]
    assert face_frame
    path = next(o["path"] for o in face_frame[0]["objects"] if o["type"] == "Face")
    picked = handlers.pick({"run": result["run"], "picks": [{"component": path}]})
    assert picked["items"][0]["kind"] == "face"
    with pytest.raises(RpcError):
        handlers.inspect({"run": result["run"], "variable": "nope"})


@pytest.mark.parametrize("fmt", srv.FORMATS)
def test_export_every_format(handlers: Handlers, project: Path, tmp_path: Path, fmt: str) -> None:
    result = run(handlers, make_project(project))
    target = tmp_path / f"out.{'glb' if fmt == 'gltf' else fmt}"
    out = handlers.export(
        {"run": result["run"], "paths": None, "format": fmt, "file": str(target), "options": {}}
    )
    assert out == {"file": str(target)}
    assert target.stat().st_size > 0
    one = tmp_path / f"one.{fmt}"
    handlers.export(
        {
            "run": result["run"],
            "paths": ["/Group/pin"],
            "format": fmt,
            "file": str(one),
            "options": {},
        }
    )
    assert one.stat().st_size > 0


def test_export_errors(handlers: Handlers, project: Path, tmp_path: Path) -> None:
    result = run(handlers, make_project(project))
    with pytest.raises(RpcError) as e:
        handlers.export({"run": result["run"], "format": "obj", "file": str(tmp_path / "x.obj")})
    assert e.value.code == srv.BAD_REQUEST
    with pytest.raises(RpcError) as e:
        handlers.export(
            {"run": result["run"], "format": "step", "file": str(tmp_path / "missing" / "x.step")}
        )
    assert e.value.code == srv.EXPORT_FAILED


def test_console_changes_the_objects(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    out = handlers.console({"source": "a = plate.faces('>Z').val().Area()"})
    assert out == {"output": "", "more": False, "changed": False}
    assert handlers.console({"source": "round(a)"})["output"].strip().isdigit()
    assert handlers.console({"source": "for i in range(2):"})["more"] is True
    assert handlers.console({"source": "    print(i)"})["more"] is True
    assert handlers.console({"source": ""})["output"] == "0\n1\n"
    out = handlers.console({"source": "show_object(plate.edges('|Z'), name='verticals')"})
    assert out["changed"] is True
    objs = handlers.objects({"run": result["run"]})
    assert [o["name"] for o in objs["objects"] if o["parent"] is None] == [
        "plate",
        "pin",
        "verticals",
    ]
    edges = handlers.pick(
        {"run": result["run"], "picks": [{"component": "/Group/verticals/edges/edges_0"}]}
    )
    assert edges["items"][0]["geom_type"] == "LINE"
    err = handlers.console({"source": "1/0"})
    assert "ZeroDivisionError" in err["output"]
    items = handlers.complete({"source": "plate.fac", "cursor": 9})["items"]
    assert "faces" in items


def test_assembly_parts_and_debug(handlers: Handlers, project: Path) -> None:
    script = write(
        project / "asm.py",
        """\
        import cadquery as cq
        box = cq.Workplane().box(10, 10, 10)
        assy = cq.Assembly(name="assy")
        assy.add(box, name="a", color=cq.Color("green"))
        assy.add(cq.Workplane().sphere(3), name="b", loc=cq.Location((20, 0, 0)))
        show_object(assy)
        debug(box.faces(">Z"), name="top")
        """,
    )
    result = run(handlers, script)
    assert result["status"] == "ok", result["error"]
    objs = {o["path"]: o for o in result["objects"]}
    assert objs["/Group/assy"]["kind"] == "cadquery.Assembly"
    assert objs["/Group/assy"]["children"]
    parts = [p for p, o in objs.items() if o["parent"] and p.startswith("/Group/assy/")]
    assert parts
    assert objs["/Group/top"]["debug"] is True and objs["/Group/top"]["color"] == "#ff0000"
    sphere_leaf = next(
        p for p in parts if p.endswith("/b") and "parts" not in objs[p] and not objs[p]["children"]
    )
    picked = handlers.pick(
        {"run": result["run"], "picks": [{"component": f"{sphere_leaf}/faces/faces_0"}]}
    )
    assert picked["items"][0]["center"][0] == pytest.approx(20, abs=1e-6)
    # hints are evaluated on the part's own Workplane (the sphere, at its origin)
    assert picked["index_form"]
    assert all(h["library"] == "cadquery" for h in picked["hints"])


def test_syntax_error(handlers: Handlers, project: Path) -> None:
    result = run(handlers, project / "bad.py", "import cadquery as cq\nx = (\n")
    assert result["status"] == "error"
    assert result["error"]["type"] == "SyntaxError"
    assert result["error"]["frames"][-1]["file"].endswith("bad.py")


def test_jedi_completion_when_available(handlers: Handlers, project: Path) -> None:
    pytest.importorskip("jedi")
    run(handlers, make_project(project))
    items = handlers.complete({"source": "x = plate.wor", "cursor": 13})["items"]
    assert "workplane" in items


def _first(items: list[dict[str, Any]]) -> dict[str, Any]:
    return items[0]
