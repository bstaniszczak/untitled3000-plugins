"""*CAD: Debug Script*'s side inside the debugged program, with a real CadQuery / build123d:
the runner module ``backend/_debug/u3k_cad_debug.py`` runs a script in a subprocess (as the
editor's debugger does, without the debugger), the script calls what the shim evaluates at a
stop (``__u3k_cad__.snapshot(locals(), seq)``, ``__u3k_cad__.call(…)``), and the answers are
the JSON files the shim reads. Also: the run's report of the project modules it imported
(the shim's autoreload watches them)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from ocp_cad_preview.backend.server import Handlers

from .conftest import run, write

REPO = Path(__file__).resolve().parents[3]
DEBUG_DIR = REPO / "ocp_cad_preview" / "backend" / "_debug"
LIBRARY = next((lib for lib in ("cadquery", "build123d") if importlib.util.find_spec(lib)), None)

SCRIPTS = {
    "cadquery": """\
        import cadquery as cq
        from jig import WIDTH

        plate = cq.Workplane("XY").box(WIDTH, 10, 4)
        show_object(plate, name="plate")
        same = plate
        pin = cq.Workplane("XY").cylinder(8, 1.5)


        def inner(a):
            moved = a.translate((5, 0, 0))
            print("SNAP", __u3k_cad__.snapshot(locals(), 3))
            print("PICK", __u3k_cad__.call("pick", json.dumps(PICK)))
            print("INSPECT", __u3k_cad__.call("inspect", '{"run": "debug:3", "variable": "a"}',
                                              {**globals(), **locals()}))


        import json
        PICK = {"run": "debug:3", "picks": [{"path": "/Group/moved",
                                             "component": "/Group/moved/faces/faces_0"}]}
        print("TOP", __u3k_cad__.snapshot(locals(), 1))
        inner(pin)
        """,
    "build123d": """\
        from build123d import *
        from jig import WIDTH

        with BuildPart() as plate:
            Box(WIDTH, 10, 4)
        show_object(plate.part, name="plate")
        same = plate
        pin = Cylinder(1.5, 8)


        def inner(a):
            moved = a.moved(Location((5, 0, 0)))
            print("SNAP", __u3k_cad__.snapshot(locals(), 3))
            print("PICK", __u3k_cad__.call("pick", json.dumps(PICK)))
            print("INSPECT", __u3k_cad__.call("inspect", '{"run": "debug:3", "variable": "a"}',
                                              {**globals(), **locals()}))


        import json
        PICK = {"run": "debug:3", "picks": [{"path": "/Group/moved",
                                             "component": "/Group/moved/faces/faces_0"}]}
        print("TOP", __u3k_cad__.snapshot(locals(), 1))
        inner(pin)
        """,
}


@pytest.fixture(autouse=True)
def _library() -> None:
    if LIBRARY is None:
        pytest.skip("neither cadquery nor build123d is installed")


def debug_run(script: Path, out: Path | None) -> tuple[subprocess.CompletedProcess[str], dict]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(DEBUG_DIR)
    env["U3K_CAD_DEBUG"] = json.dumps(
        {"out": str(out) if out else None, "root": str(script.parent), "settings": {}}
    )
    proc = subprocess.run(
        [sys.executable, "-m", "u3k_cad_debug", str(script)],
        cwd=script.parent,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    answers = {}
    for line in proc.stdout.splitlines():
        key, _, value = line.partition(" ")
        if key in ("TOP", "SNAP", "PICK", "INSPECT"):
            answers[key] = value
    return proc, answers


def load(answer: str) -> Any:
    return json.loads(answer if answer.startswith("{") else Path(answer).read_text("utf-8"))


def test_snapshots_show_the_shown_objects_and_the_frames_cad_locals(project: Path) -> None:
    assert LIBRARY is not None
    write(project / "jig.py", "WIDTH = 20\n")
    script = write(project / "part.py", SCRIPTS[LIBRARY])
    out = project / "out"
    out.mkdir()
    proc, answers = debug_run(script, out)
    assert proc.returncode == 0, proc.stderr
    top = load(answers["TOP"])  # module level: `same` is the shown plate, not shown twice
    assert top["run"] == "debug:1" and top["status"] == "ok"
    names = [(o["name"], o["local"], o["debug"]) for o in top["objects"] if not o["parent"]]
    assert names == [("plate", False, False), ("pin", True, True)]
    assert top["locals"] == ["pin"]
    assert {"plate": True, "pin": True, "same": True}.items() <= {
        v["name"]: v["cad"] for v in top["variables"]
    }.items()
    snap = load(answers["SNAP"])  # inside inner(): the shown plate + a and moved
    assert snap["locals"] == ["a", "moved"]
    assert [o["name"] for o in snap["objects"] if not o["parent"]] == ["plate", "a", "moved"]
    assert snap["model"]["shapes"]["id"] == "/Group"
    pick = load(answers["PICK"])["result"]  # the backend's pick on the snapshot
    assert pick["items"][0]["kind"] == "face" and pick["items"][0]["path"] == "/Group/moved"
    inspect = load(answers["INSPECT"])["result"]
    assert inspect["frames"] and inspect["model"] is not None
    final = json.loads((out / "final.json").read_text("utf-8"))
    assert final["status"] == "ok" and final["error"] is None
    assert [o["name"] for o in final["objects"]] == ["plate"]


def test_without_a_folder_the_answers_are_the_json_itself(project: Path) -> None:
    assert LIBRARY is not None
    write(project / "jig.py", "WIDTH = 20\n")
    script = write(project / "part.py", SCRIPTS[LIBRARY])
    proc, answers = debug_run(script, None)
    assert proc.returncode == 0, proc.stderr
    assert answers["SNAP"].startswith("{")
    assert json.loads(answers["SNAP"])["locals"] == ["a", "moved"]


def test_an_error_ends_with_final_json_and_the_traceback(project: Path) -> None:
    assert LIBRARY is not None
    text = SCRIPTS[LIBRARY].split("\n\n\n")[0].replace("from jig import WIDTH\n", "WIDTH = 9\n")
    script = write(project / "bad.py", textwrap.dedent(text) + "\nraise ValueError('boom')\n")
    out = project / "out"
    out.mkdir()
    proc, _ = debug_run(script, out)
    assert proc.returncode == 1 and "ValueError: boom" in proc.stderr
    final = json.loads((out / "final.json").read_text("utf-8"))
    assert final["status"] == "error" and final["error"]["message"] == "boom"
    (frame,) = final["error"]["frames"]
    assert Path(frame["file"]).name == "bad.py" and frame["text"] == "raise ValueError('boom')"
    assert [o["name"] for o in final["objects"]] == ["plate"]


def test_a_run_reports_the_project_modules_it_imported(handlers: Handlers, project: Path) -> None:
    assert LIBRARY is not None
    write(project / "jigs" / "__init__.py", "")
    write(project / "jigs" / "sizes.py", "WIDTH = 20\n")
    text = SCRIPTS[LIBRARY].split("\n\n\n")[0].replace("from jig import", "from jigs.sizes import")
    result = run(handlers, project / "part.py", text)
    assert result["status"] == "ok", result["error"]
    assert [Path(p).relative_to(project).as_posix() for p in result["imports"]] == [
        "jigs/__init__.py",
        "jigs/sizes.py",
    ]
