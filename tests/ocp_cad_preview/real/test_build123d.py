"""The backend with a real build123d."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
from ocp_cad_preview.backend import server as srv
from ocp_cad_preview.backend.server import Handlers

from ..fakes import RpcError
from .conftest import needs, objects_by_name, run, write


@pytest.fixture(autouse=True)
def _build123d() -> None:
    needs("build123d")


PART = """\
    from build123d import *
    from jig import HOLE
    from ocp_vscode import show, set_port

    set_port(3939)
    with BuildPart() as bp:
        Box(40, 20, 5)
        with Locations((0, 0, 2.5)):
            Hole(HOLE / 2)
    plate = bp.part
    pin = Pos(30, 0, 0) * Cylinder(2, 10)
    print("volume", round(plate.volume, 3))
    show(plate, pin, names=["plate", "pin"], colors=["red", (0, 0, 255)], alphas=[0.5, None])
    """


def make_project(project: Path, hole: float = 4.0) -> Path:
    write(project / "jig.py", f"HOLE = {hole}\n")
    return write(project / "part.py", PART)


def face_index(handlers: Handlers, path: str, face: object) -> int:
    leaf = handlers.model.leaves[path]
    target = getattr(face, "wrapped", face)
    (index,) = [i for i, f in enumerate(leaf.subs("face")) if f.IsSame(target)]
    return index


def top_face(handlers: Handlers) -> Any:
    from build123d import Axis

    return handlers.runner.namespace["plate"].faces().sort_by(Axis.Z)[-1]


def test_run_with_ocp_vscode_calls(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    assert result["status"] == "ok", result["error"]
    assert result["library"] == "build123d"
    objs = objects_by_name(result)
    assert list(objs) == ["plate", "pin"]
    assert objs["plate"]["color"] == "#ff0000" and objs["plate"]["alpha"] == pytest.approx(0.5)
    assert objs["pin"]["color"] == "#0000ff"
    assert objs["plate"]["kind"].startswith("build123d.") and objs["plate"]["line"] == 13
    assert ("stdout", f"volume {round(40 * 20 * 5 - math.pi * 4 * 5, 3)}") in [
        (e["level"], e["message"]) for e in result["log"]
    ]
    names = {v["name"]: v for v in result["variables"]}
    assert names["bp"]["cad"] and names["plate"]["cad"] and not names["HOLE"]["cad"]


def test_error_keeps_objects_and_jig_reimport(handlers: Handlers, project: Path) -> None:
    script = make_project(project)
    first = run(handlers, script)
    broken = run(
        handlers, script, "from build123d import *\nb = Box(1, 1, 1)\nfillet(b.edges(), 5)\n"
    )
    assert broken["status"] == "error" and [o["name"] for o in broken["objects"]] == [
        "plate",
        "pin",
    ]
    assert broken["error"]["frames"][-1]["line"] == 3
    write(project / "jig.py", "HOLE = 8.0\n")
    again = run(handlers, script, PART)
    assert again["run"] == first["run"] + 2
    assert handlers.runner.namespace["plate"].volume == pytest.approx(
        40 * 20 * 5 - math.pi * 16 * 5
    )


def test_pick_hints_and_measure(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    r = result["run"]
    top = face_index(handlers, "/Group/plate", top_face(handlers))
    out = handlers.pick({"run": r, "picks": [{"component": f"/Group/plate/faces/faces_{top}"}]})
    item = out["items"][0]
    assert item["geom_type"] == "PLANE" and item["normal"] == pytest.approx([0, 0, 1])
    assert out["index_form"]
    plate = handlers.runner.namespace["plate"]
    for hint in out["hints"]:
        assert hint["library"] == "build123d"
        got = eval("plate" + hint["code"], {"plate": plate, **_b3d_names()})
        got = got if isinstance(got, list) else [got]
        assert len(got) == 1 and got[0].wrapped.IsSame(top_face(handlers).wrapped)
    pin = handlers.pick({"run": r, "picks": [{"component": "/Group/pin/faces/faces_0"}]})
    assert pin["items"][0]["bbox"]["xmin"] == pytest.approx(28, abs=1e-6)
    m = handlers.measure(
        {"run": r, "picks": [{"component": "/Group/plate"}, {"component": "/Group/pin"}]}
    )
    assert m["distance"] == pytest.approx(8.0)
    edge = handlers.pick({"run": r, "picks": [{"component": "/Group/plate/edges/edges_0"}]})
    assert edge["items"][0]["kind"] == "edge"


def _b3d_names() -> dict[str, object]:
    import build123d

    return {k: getattr(build123d, k) for k in dir(build123d) if not k.startswith("_")}


def test_inspect_builder_and_shapelist(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    out = handlers.inspect({"run": result["run"], "variable": "bp"})
    labels = [f["label"] for f in out["frames"]]
    assert labels[0] == "BuildPart result"
    assert any(label.startswith("last ") for label in labels)
    assert out["model"]["shapes"]["id"] == "/__inspect__"
    edges = handlers.inspect({"run": result["run"], "variable": "plate.edges()"})
    (frame,) = edges["frames"]
    assert len(frame["objects"]) == len(handlers.runner.namespace["plate"].edges())
    assert all(o["path"] for o in frame["objects"])


def test_assembly_children(handlers: Handlers, project: Path) -> None:
    script = write(
        project / "asm.py",
        """\
        from build123d import *
        b = Box(10, 10, 10); b.label = "box"
        s = Pos(20, 0, 0) * Sphere(3); s.label = "ball"
        asm = Compound(label="asm", children=[b, s])
        show_object(asm)
        """,
    )
    result = run(handlers, script)
    objs = {o["path"]: o for o in result["objects"]}
    assert set(objs["/Group/asm"]["children"]) == {"/Group/asm/box", "/Group/asm/ball"}
    ball = handlers.pick(
        {"run": result["run"], "picks": [{"component": "/Group/asm/ball/faces/faces_0"}]}
    )
    assert ball["items"][0]["center"][0] == pytest.approx(20, abs=1e-6)
    assert ball["index_form"]


@pytest.mark.parametrize("fmt", srv.FORMATS)
def test_export_every_format(handlers: Handlers, project: Path, tmp_path: Path, fmt: str) -> None:
    result = run(handlers, make_project(project))
    target = tmp_path / f"out.{'glb' if fmt == 'gltf' else fmt}"
    handlers.export(
        {"run": result["run"], "paths": [], "format": fmt, "file": str(target), "options": {}}
    )
    assert target.stat().st_size > 0
    one = tmp_path / f"one.{fmt}"
    options = {"section_height": 0.0} if fmt == "dxf" else {}
    handlers.export(
        {
            "run": result["run"],
            "paths": ["/Group/plate"],
            "format": fmt,
            "file": str(one),
            "options": options,
        }
    )
    assert one.stat().st_size > 0


def test_console_and_objects(handlers: Handlers, project: Path) -> None:
    result = run(handlers, make_project(project))
    out = handlers.console(
        {"source": "show_object(plate.edges().filter_by(Axis.Z), name='verticals')"}
    )
    assert out["changed"] is True and out["output"] == ""
    objs = handlers.objects({"run": result["run"]})
    assert "verticals" in [o["name"] for o in objs["objects"]]
    assert "filter_by" in handlers.complete({"source": "plate.edges().filt"})["items"]
    with pytest.raises(RpcError) as e:
        handlers.objects({"run": result["run"] + 5})
    assert e.value.code == srv.NO_RUN
