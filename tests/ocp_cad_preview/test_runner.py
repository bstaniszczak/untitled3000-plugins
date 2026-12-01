"""The CAD backend's parts that need no OCP: running scripts, show_object and friends, the
log, errors, the purge of project modules, variables, the console, the handlers' checks
and the vendored-import loader. (tests/ocp_cad_preview/real/ covers the rest with a real
CadQuery / build123d.)"""

from __future__ import annotations

import json
import sys
import textwrap
import types
from pathlib import Path
from typing import Any

import pytest

from ocp_cad_preview.backend import libs, runner, server, vendored
from ocp_cad_preview.backend.runner import Runner

from .fakes import FakeServer, RpcError


def script(root: Path, text: str, name: str = "part.py") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def run(r: Runner, path: Path, root: Path, sink: Any = None) -> runner.RunOutcome:
    return r.run(str(path), path.read_text(encoding="utf-8"), str(root), sink=sink)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    p.mkdir()
    return p


def fake_cad(module: str, name: str) -> Any:
    """An object whose class pretends to come from a CAD library."""
    cls = type(name, (), {"__module__": module})
    return cls()


def test_log_lines_from_stdout_stderr_warnings_and_log(root: Path) -> None:
    path = script(
        root,
        """\
        import sys, warnings
        print("one"); print("two", end="")
        sys.stderr.write("oops\\n")
        warnings.warn("careful")
        log("hello", 42)
        """,
    )
    streamed: list[dict[str, Any]] = []
    out = run(Runner(), path, root, streamed.append)
    assert out.status == "ok" and out.error is None
    got = [(e["level"], e["message"]) for e in out.log]
    assert ("stdout", "one") in got and ("stdout", "two") in got
    assert ("stderr", "oops") in got and ("info", "hello 42") in got
    assert any(level == "warning" and "careful" in msg for level, msg in got)
    assert streamed == out.log
    assert all(set(e) == {"time", "level", "message"} for e in out.log)
    assert sys.stdout is not None and not isinstance(sys.stdout, runner.LineWriter)


def test_script_environment(root: Path) -> None:
    path = script(
        root,
        """\
        import os, sys
        here = __file__
        name = __name__
        first = sys.path[0]
        cwd = os.getcwd()
        """,
        name="sub/part.py",
    )
    r = Runner()
    run(r, path, root)
    ns = r.namespace
    assert ns["here"] == str(path) and ns["name"] == "__main__"
    assert Path(ns["first"]) == path.parent.resolve()
    assert Path(ns["cwd"]).resolve() == root.resolve()
    assert sys.modules["__main__"].__dict__ is not ns  # restored


def test_show_object_options_like_cq_editor(root: Path) -> None:
    path = script(
        root,
        """\
        a = object(); b = object(); c = object(); d = object()
        show_object(a, options={"color": (255, 0, 0), "alpha": 0.25})
        show_object(b, "bee", {"rgba": (0, 0, 255, 0.5), "edgecolor": "black"})
        show_object(c, color="green", alpha=0.3)
        debug(d)
        show_object(a, options=rand_color(0.5))
        """,
    )
    r = Runner()
    out = run(r, path, root)
    items = {s.name: s for s in out.registry.items}
    assert list(items) == ["a", "bee", "c", "d", "a(2)"]
    assert items["a"].color == (255, 0, 0) and items["a"].alpha == pytest.approx(0.75)
    assert items["a"].line == 2 and items["a"].file == str(path)
    assert items["bee"].color == (0, 0, 255) and items["bee"].alpha == pytest.approx(0.5)
    assert items["bee"].edge_color == "black"
    assert items["c"].color == "green" and items["c"].alpha == pytest.approx(0.3)
    assert items["d"].debug and items["d"].color == runner.DEBUG_COLOR
    assert items["a(2)"].alpha == pytest.approx(0.5) and len(items["a(2)"].color) == 3


def test_explicit_names_replace_derived_names_number(root: Path) -> None:
    path = script(
        root,
        """\
        for i in range(3):
            part = [i]
            show_object(part)
        show_object(1, name="x")
        show_object(2, name="x")
        show(3, 4, names=["p", None], colors=["red"], alphas=[0.5])
        """,
    )
    out = run(Runner(), path, root)
    names = [(s.name, s.obj) for s in out.registry.items]
    assert names[:3] == [("part", [0]), ("part(2)", [1]), ("part(3)", [2])]
    assert ("x", 2) in names and ("x", 1) not in names
    p = next(s for s in out.registry.items if s.name == "p")
    assert p.color == "red" and p.alpha == 0.5 and p.line == 6
    assert any(s.name == "int" and s.obj == 4 for s in out.registry.items)


def test_ocp_vscode_stand_in(root: Path) -> None:
    path = script(
        root,
        """\
        from ocp_vscode import *
        from ocp_vscode import set_port, Camera
        set_port(3939)
        set_defaults(reset_camera=Camera.RESET)
        thing = object()
        show(thing)
        show_object(thing, name="again")
        """,
    )
    out = run(Runner(), path, root)
    assert out.status == "ok", out.error
    assert [s.name for s in out.registry.items] == ["thing", "again"]
    assert "ocp_vscode" not in sys.modules or not isinstance(
        sys.modules["ocp_vscode"], runner._StandIn
    )


def test_errors_keep_frames_inside_the_project(root: Path) -> None:
    script(root, "def boom():\n    return 1 / 0\n", name="jig.py")
    path = script(root, "import json\nfrom jig import boom\njson.dumps(1)\nboom()\n")
    out = run(Runner(), path, root)
    assert out.status == "error"
    err = out.error
    assert err is not None and err["type"] == "ZeroDivisionError"
    assert [(Path(f["file"]).name, f["line"]) for f in err["frames"]] == [
        ("part.py", 4),
        ("jig.py", 2),
    ]
    assert err["frames"][-1]["text"] == "return 1 / 0"
    assert out.log[-1]["level"] == "error"


def test_syntax_error_and_sys_exit(root: Path) -> None:
    out = run(Runner(), script(root, "x = (\n"), root)
    assert out.error is not None and out.error["type"] == "SyntaxError"
    assert out.error["frames"][-1]["line"] == 1
    assert run(Runner(), script(root, "import sys\nsys.exit()\n"), root).status == "ok"
    assert run(Runner(), script(root, "import sys\nsys.exit(3)\n"), root).status == "error"


def test_unsaved_text_appears_in_tracebacks(root: Path) -> None:
    path = script(root, "pass\n")
    out = Runner().run(str(path), "x = 1\nraise ValueError('edited')\n", str(root))
    assert out.error is not None and out.error["frames"][-1]["text"] == "raise ValueError('edited')"


def test_project_modules_are_purged_environment_modules_kept(root: Path) -> None:
    script(root, "VALUE = 1\n", name="jig.py")
    script(root, "VALUE = 'env'\n", name=".venv/Lib/site-packages/envmod.py")
    path = script(root, "import jig, envmod\nvalue = jig.VALUE\n")
    sys.path.insert(0, str(root / ".venv" / "Lib" / "site-packages"))
    try:
        r = Runner()
        assert run(r, path, root).status == "ok"
        envmod = sys.modules["envmod"]
        script(root, "VALUE = 22\n", name="jig.py")  # same second, other size
        out = run(r, path, root)
        assert "jig" in out.purged and "envmod" not in out.purged
        assert r.namespace["value"] == 22
        assert sys.modules["envmod"] is envmod
    finally:
        sys.path.remove(str(root / ".venv" / "Lib" / "site-packages"))
        sys.modules.pop("envmod", None)
        sys.modules.pop("jig", None)


def test_a_run_reports_the_project_modules_it_imported(root: Path) -> None:
    script(root, "VALUE = 1\n", name="jigs/holes.py")
    script(root, "", name="jigs/__init__.py")
    script(root, "VALUE = 'env'\n", name=".venv/Lib/site-packages/envmod2.py")
    path = script(root, "import jigs.holes, envmod2, json\nvalue = jigs.holes.VALUE\n")
    sys.path.insert(0, str(root / ".venv" / "Lib" / "site-packages"))
    try:
        out = run(Runner(), path, root)
        assert out.status == "ok"
        names = [Path(p).relative_to(root).as_posix() for p in out.imports]
        assert names == ["jigs/__init__.py", "jigs/holes.py"]  # not the script, nor the env
        # a script that imports nothing of the project: nothing (the purge forgot the jigs)
        other = script(root, "import json\n", name="other.py")
        assert run(Runner(), other, root).imports == []
    finally:
        sys.path.remove(str(root / ".venv" / "Lib" / "site-packages"))
        for name in ("envmod2", "jigs", "jigs.holes"):
            sys.modules.pop(name, None)


def test_places() -> None:
    places = runner.Places("/p/root", "/elsewhere/s.py", ["/p/root/plugin"])
    assert places.in_project("/p/root/a.py") and places.in_project("/elsewhere/s.py")
    assert not places.in_project("/p/root/.venv/x.py")
    assert not places.in_project("/p/root/plugin/backend/server.py")
    assert not places.in_project("/other/x.py") and not places.in_project("<string>")


def test_variables_and_library_detection(root: Path) -> None:
    cq_obj = fake_cad("cadquery.cq", "Workplane")
    b3d_obj = fake_cad("build123d.topology", "Box")
    ns = {
        "__name__": "__main__",
        "json": json,
        "f": lambda: 1,
        "C": int,
        "n": 5,
        "text": "x" * 500,
        "wp": cq_obj,
        "show_object": print,
        "_private": 1,
    }
    vs = {v["name"]: v for v in runner.variables(ns)}
    assert set(vs) == {"n", "text", "wp", "_private"}
    assert vs["n"] == {"name": "n", "type": "int", "value": "5", "cad": False}
    assert vs["wp"]["type"] == "cadquery.Workplane" and vs["wp"]["cad"] is True
    assert len(vs["text"]["value"]) <= 120
    assert runner.detect_library(ns, []) == "cadquery"
    assert runner.detect_library({"b": b3d_obj}, []) == "build123d"
    assert runner.detect_library({"b": b3d_obj, "w": cq_obj}, []) == "mixed"
    assert runner.detect_library({"n": 1}, []) is None


def test_is_cad_duck_typing() -> None:
    wrapped_cls = type("TopoDS_Shape", (), {"__module__": "OCP.TopoDS"})
    solid_cls = type("TopoDS_Solid", (wrapped_cls,), {"__module__": "OCP.TopoDS"})
    shape = type("Solid", (), {"__module__": "build123d.topology", "wrapped": solid_cls()})()
    assert libs.is_cad(solid_cls()) and libs.kind(solid_cls()) == "topods"
    assert libs.is_cad(shape) and libs.kind(shape) == "shape"
    assert libs.is_cad([shape, shape]) and libs.kind([shape]) == "list"
    assert not libs.is_cad([]) and not libs.is_cad(3) and not libs.is_cad(types)
    enum_like = type("Align", (), {"__module__": "build123d.build_enums"})()
    assert not libs.is_cad(enum_like)
    assert libs.kind(fake_cad("cadquery.assembly", "Assembly")) == "assembly"
    assert libs.kind(fake_cad("build123d.build_part", "BuildPart")) == "builder"


def test_console(root: Path) -> None:
    r = Runner()
    run(r, script(root, "a = 2\nthing = object()\n"), root)
    assert r.console("a * 21") == {"output": "42\n", "more": False, "changed": False}
    assert r.console("def f(x):")["more"] is True
    assert r.console("    return x + a")["more"] is True
    assert r.console("")["more"] is False
    assert r.console("f(1)")["output"] == "3\n"
    out = r.console("show_object(thing)")
    assert out["changed"] is True and r.registry.items[-1].name == "thing"
    assert "NameError" in r.console("nope")["output"]
    assert r.console("log('to the console')")["output"] == "to the console\n"
    assert r.console("if True:\n    print('block')\n")["output"] == "block\n"


def test_console_before_any_run() -> None:
    r = Runner()
    assert r.console("1 + 1")["output"] == "2\n"
    assert "show_object" in r.namespace


def test_rlcompleter_fallback() -> None:
    ns = {"alpha_value": 1, "alphabet": "abc"}
    assert runner._complete_rl("alph", ns) == ["alpha_value", "alphabet"]
    assert "upper" in runner._complete_rl("x = alphabet.up", ns)


# -- handlers -----------------------------------------------------------------------------
@pytest.fixture
def handlers() -> server.Handlers:
    return server.setup(FakeServer())


def test_setup_registers_every_method() -> None:
    fake = FakeServer()
    server.setup(fake)
    assert set(fake.methods) == set(server.METHODS)


def test_run_without_a_cad_library(
    handlers: server.Handlers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "library_available", lambda: [])
    with pytest.raises(RpcError) as e:
        handlers.run({"file": "x.py", "text": "pass", "root": "."})
    assert e.value.code == server.NO_LIBRARY


def test_bad_requests(handlers: server.Handlers) -> None:
    with pytest.raises(RpcError) as e:
        handlers.run({"file": "x.py", "text": None})
    assert e.value.code == server.BAD_REQUEST
    with pytest.raises(RpcError) as e:
        handlers.pick({"run": 1, "picks": []})
    assert e.value.code == server.BAD_REQUEST
    for method in (handlers.objects, handlers.measure):
        with pytest.raises(RpcError) as e:
            method({"run": 1, "picks": [{"component": "/Group/x"}]})
        assert e.value.code == server.NO_RUN
    with pytest.raises(RpcError) as e:
        handlers.export({"run": 1, "format": "obj", "file": "x.obj"})
    assert e.value.code == server.BAD_REQUEST
    with pytest.raises(RpcError) as e:
        handlers.console({"source": 3})
    assert e.value.code == server.BAD_REQUEST


def test_console_and_complete_handlers(handlers: server.Handlers) -> None:
    assert handlers.console({"source": "zeta_value = 7"})["changed"] is False
    assert "zeta_value" in handlers.complete({"source": "zeta", "cursor": 4})["items"]


def test_simple_index_form() -> None:
    assert server.simple_index_form("cadquery", "face", [7]) == ".faces().vals()[7]"
    assert server.simple_index_form("build123d", "edge", [1, 3]) == ".edges()[1], .edges()[3]"
    assert server.simple_index_form(None, "object", [1]) == ""


# -- vendored imports -----------------------------------------------------------------------
def test_vendored_load_keeps_the_projects_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vendor = tmp_path / "_vendor"
    (vendor / "u3kfakepkg").mkdir(parents=True)
    (vendor / "u3kfakepkg" / "__init__.py").write_text("from u3kfakedep import WHO\n")
    (vendor / "u3kfakedep.py").write_text("WHO = 'vendored'\n")
    manifest = {
        "packages": {"a": {"top_level": ["u3kfakepkg"]}, "b": {"top_level": ["u3kfakedep"]}}
    }
    (vendor / "VENDOR.json").write_text(json.dumps(manifest))
    project_copy = types.ModuleType("u3kfakedep")
    project_copy.WHO = "project"  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setattr(vendored, "VENDOR", vendor)
    monkeypatch.setattr(vendored, "_cache", {})
    monkeypatch.setitem(sys.modules, "u3kfakedep", project_copy)
    mods = vendored.load("u3kfakepkg")
    assert mods["u3kfakepkg"].WHO == "vendored"
    assert sys.modules["u3kfakedep"] is project_copy  # the project's copy is back
    assert "u3kfakepkg" not in sys.modules
    assert str(vendor) not in sys.path
    assert vendored.load("u3kfakepkg")["u3kfakepkg"] is mods["u3kfakepkg"]  # once per process


def test_the_real_vendor_manifest_names_ocp_tessellate() -> None:
    assert "ocp_tessellate" in vendored.top_level_names()
