"""OCP CAD Preview inside the real editor (plugin API 1.2), with a real web view: the 3D page
loads three-cad-viewer under the editor's Content Security Policy, gets a WebGL 2 context (or
shows why not), renders a recorded model (``tests/ocp_cad_preview/data/sample_model.json``,
a plate and a pin), and picks round-trip — an object (its show_object line) and a face (the
backend's ``pick``, the info panel with the selector hints). An error greys the model out
and marks the line; a Python tab without cadquery / build123d is not run.

The backend is an in-process stand-in that answers like ``backend/server.py`` (no CadQuery
needed). Run from an editor checkout with API 1.2 (editor 0.4.0); older editors skip it."""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import pump
from untitled3000 import api

pytestmark = pytest.mark.skipif(
    not hasattr(api.PluginContext, "preview_provider"),
    reason="ocp_cad_preview needs plugin API 1.2 (editor 0.4.0)",
)

REPO = Path(__file__).resolve().parent.parent
PLUGIN_SRC = REPO / "ocp_cad_preview"
SAMPLE = REPO / "tests" / "ocp_cad_preview" / "data" / "sample_model.json"
MODULE = "u3k_plugins.ocp_cad_preview.main"
TIMEOUT = 60
SCRIPT = """import cadquery as cq

plate = cq.Workplane("XY").box(20, 10, 4).faces(">Z").workplane().hole(4)
pin = cq.Workplane("XY").cylinder(8, 1.5).translate((7, 0, 6))
show_object(plate, name="plate")
show_object(pin, name="pin")
"""


class StandInBackend:
    """Answers like the plugin's backend: ``run`` with the recorded model (or an error when
    the script contains ``raise``), ``pick`` with a face and its hints."""

    def __init__(self, script: Path) -> None:
        self.script = script
        self.model = json.loads(SAMPLE.read_text(encoding="utf-8"))
        self.requests: list[tuple[str, Any]] = []
        self.runs = 0
        self.state = "ready"
        self.name = "main"

    def objects(self) -> list[dict[str, Any]]:
        return [
            {
                "path": "/Group/plate",
                "name": "plate",
                "parent": None,
                "kind": "cadquery.Workplane",
                "file": str(self.script),
                "line": 5,
                "color": "#e8b024",
                "alpha": 1.0,
                "edge_color": "#707070",
                "debug": False,
                "children": [],
            },
            {
                "path": "/Group/pin",
                "name": "pin",
                "parent": None,
                "kind": "cadquery.Workplane",
                "file": str(self.script),
                "line": 6,
                "color": "#5b9bd5",
                "alpha": 1.0,
                "edge_color": "#707070",
                "debug": False,
                "children": [],
            },
        ]

    async def request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: Any = None,
        on_progress: Callable[[Any], None] | None = None,
    ) -> Any:
        self.requests.append((method, params))
        if method == "run":
            self.runs += 1
            if on_progress is not None:
                on_progress({"log": {"time": time.time(), "level": "stdout", "message": "hi"}})
            if "raise" in params["text"]:
                return {
                    "run": self.runs,
                    "status": "error",
                    "library": "cadquery",
                    "model": None,
                    "objects": [],
                    "variables": [],
                    "log": [],
                    "duration_ms": 5,
                    "error": {
                        "type": "ValueError",
                        "message": "boom",
                        "frames": [
                            {"file": params["file"], "line": 3, "name": "<module>", "text": "raise"}
                        ],
                    },
                }
            return {
                "run": self.runs,
                "status": "ok",
                "library": "cadquery",
                "model": self.model,
                "objects": self.objects(),
                "variables": [
                    {"name": "plate", "type": "Workplane", "value": "<plate>", "cad": True}
                ],
                "error": None,
                "log": [{"time": time.time(), "level": "stdout", "message": "hi"}],
                "duration_ms": 12,
            }
        if method == "pick":
            return {
                "items": [
                    {
                        "path": "/Group/plate",
                        "kind": "face",
                        "index": 6,
                        "geom_type": "PLANE",
                        "center": [0.0, 0.0, 2.0],
                        "normal": [0.0, 0.0, 1.0],
                        "size": 186.43,
                        "bbox": {"min": [-10, -5, 2], "max": [10, 5, 2]},
                    }
                ],
                "hints": [{"code": '.faces(">Z")', "library": "cadquery", "count": 1}],
                "index_form": ".faces()[6]",
            }
        return {}

    def notify(self, method: str, params: Any = None) -> None: ...

    def on_notification(self, method: str, fn: Any) -> api.Disposable:
        return api.Disposable()

    def on_state(self, fn: Any) -> api.Disposable:
        return api.Disposable()

    def cancel_all(self) -> None: ...

    async def stop(self) -> None: ...

    def methods(self) -> list[str]:
        return [m for m, _ in self.requests]


@pytest.fixture
def cad_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    data = home / "data"
    (data / "plugins").mkdir(parents=True)
    shutil.copytree(
        PLUGIN_SRC,
        data / "plugins" / "ocp_cad_preview",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (data / "plugins.json").write_text(json.dumps({"ocp_cad_preview": {"enabled": True}}))
    return home


@pytest.fixture
def frame(cad_home: Path, u3k: Any) -> Iterator[Any]:
    host = u3k.app.plugins
    host.start(defer=False)
    rec = host.records["ocp_cad_preview"]
    assert rec.state in ("inactive", "active"), rec.error
    yield u3k
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def plugin() -> Any:
    module = sys.modules.get(MODULE)
    return module.PLUGIN if module is not None else None


def open_script(frame: Any, path: Path, text: str) -> tuple[Any, StandInBackend]:
    path.write_text(text, encoding="utf-8")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    assert pump(lambda: plugin() is not None, timeout=TIMEOUT)
    backend = StandInBackend(path.resolve())

    def use(tab: Any) -> StandInBackend:
        tab.backend = backend
        return backend

    plugin().backend = use
    return view, backend


def show_preview(frame: Any, view: Any) -> Any:
    assert frame.run_command("cad.show_preview")
    assert pump(lambda: view.buffer.id in plugin().tabs, timeout=TIMEOUT)
    tab = plugin().tabs[view.buffer.id]
    assert pump(lambda: tab.page is not None, timeout=TIMEOUT)
    assert pump(lambda: bool(tab.page_info), timeout=TIMEOUT), "the page never said hello"
    return tab


def probe(tab: Any) -> dict[str, Any]:
    tab.probe = {}
    tab.page.post({"kind": "probe"})
    assert pump(lambda: bool(tab.probe), timeout=TIMEOUT)
    return tab.probe


def test_the_page_loads_three_cad_viewer_and_renders_a_model(frame: Any, tmp_path: Path) -> None:
    view, backend = open_script(frame, tmp_path / "part.py", SCRIPT)
    tab = show_preview(frame, view)
    info = tab.page_info
    assert info.get("error") is None, info
    assert info.get("version") == "5.2.1"
    if info.get("webgl2") is False:
        page = probe(tab)
        assert "WebGL 2" in (page.get("notice") or "")
        pytest.skip("no WebGL 2 in this web view: the page shows the fallback message")
    assert info["webgl2"] is True
    assert pump(lambda: bool(tab.rendered), timeout=TIMEOUT), (
        backend.methods(),
        tab.state.status,
        tab.state.message,
        list(tab.state.log),
        probe(tab),
    )
    assert tab.rendered.get("ok") is True, tab.rendered
    assert backend.methods() == ["run"]
    page = probe(tab)
    assert page["viewer"]["rendered"] is True
    assert page["viewer"]["leaves"] == 2  # the plate and the pin in the viewer's tree
    assert page["viewer"]["canvas"] and page["viewer"]["canvas"][0] > 0
    assert page["notice"] is None and page["stale"] is False
    assert [o["name"] for o in tab.state.objects] == ["plate", "pin"]


def test_picks_round_trip(frame: Any, tmp_path: Path) -> None:
    view, backend = open_script(frame, tmp_path / "pick.py", SCRIPT)
    tab = show_preview(frame, view)
    if tab.page_info.get("webgl2") is False:
        pytest.skip("no WebGL 2 in this web view")
    assert pump(lambda: tab.rendered.get("ok") is True, timeout=TIMEOUT)
    # an object, as a click in the viewer's tree: selected, the caret on its show_object line
    tab.page.post({"kind": "probe_pick", "path": "/Group/pin"})
    assert pump(lambda: tab.state.selected == "/Group/pin", timeout=TIMEOUT)
    assert view.LineFromPosition(view.GetCurrentPos()) == 5  # 0-based: show_object(pin…)
    assert "pick" not in backend.methods()
    # a face, as a double click: the backend identifies it, the page shows the hints
    tab.page.post(
        {"kind": "probe_pick", "path": "/Group/plate", "component": "/Group/plate/faces/faces_6"}
    )
    assert pump(lambda: "pick" in backend.methods(), timeout=TIMEOUT)
    params = dict(backend.requests)["pick"]
    assert params["picks"] == [{"path": "/Group/plate", "component": "/Group/plate/faces/faces_6"}]

    def shown() -> bool:
        return '.faces(">Z")' in (probe(tab).get("info") or "")

    assert pump(shown, timeout=TIMEOUT), probe(tab)
    text = probe(tab)["info"]
    assert "PLANE" in text and "fragile" in text and ".faces()[6]" in text


def test_an_error_greys_the_model_and_marks_the_line(frame: Any, tmp_path: Path) -> None:
    view, backend = open_script(frame, tmp_path / "err.py", SCRIPT)
    tab = show_preview(frame, view)
    if tab.page_info.get("webgl2") is False:
        pytest.skip("no WebGL 2 in this web view")
    assert pump(lambda: tab.rendered.get("ok") is True, timeout=TIMEOUT)
    view.SetText(SCRIPT.replace("pin = ", "raise ValueError('boom')\npin = ", 1))
    assert frame.run_command("cad.run")
    assert pump(lambda: backend.runs == 2 and not tab.running, timeout=TIMEOUT)
    assert tab.state.status == "error"
    page = probe(tab)
    assert page["stale"] is True  # the plate and the pin stay, greyed out
    assert page["viewer"]["leaves"] == 2
    assert "boom" in (page["notice"] or "")
    assert "boom" in view.AnnotationGetText(2)


def test_a_python_tab_without_cad_imports_is_not_run(frame: Any, tmp_path: Path) -> None:
    view, backend = open_script(frame, tmp_path / "plain.py", "print('hello')\n")
    tab = show_preview(frame, view)
    page = probe(tab)
    assert "not a CadQuery / build123d script" in (page.get("notice") or "")
    assert backend.methods() == []


# -- the real backend (optional): U3K_TEST_CAD_PYTHON = a Python with CadQuery -------------------
CAD_PYTHON = os.environ.get("U3K_TEST_CAD_PYTHON")


@pytest.mark.skipif(not CAD_PYTHON, reason="U3K_TEST_CAD_PYTHON names no Python with CadQuery")
def test_the_real_backend_end_to_end(frame: Any, tmp_path: Path) -> None:
    from tests.ui.conftest import wait_project

    root = tmp_path / "proj"
    (root / ".untitled").mkdir(parents=True)
    (root / ".untitled" / "project.json").write_text(json.dumps({"python": CAD_PYTHON}))
    frame.workspace.load(root)
    wait_project(frame)
    path = root / "real.py"
    path.write_text(SCRIPT, encoding="utf-8")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    view = frame.find_view(path.resolve())
    assert pump(lambda: plugin() is not None, timeout=TIMEOUT)
    tab = show_preview(frame, view)
    if tab.page_info.get("webgl2") is False:
        pytest.skip("no WebGL 2 in this web view")
    assert pump(lambda: tab.rendered.get("ok") is True, timeout=180), (
        tab.state.status,
        tab.state.message,
        tab.state.error,
        list(tab.state.log)[-5:],
    )
    assert [o["path"] for o in tab.state.objects] == ["/Group/plate", "/Group/pin"]
    page = probe(tab)
    assert page["viewer"]["leaves"] == 2
    tab.page.post(
        {"kind": "probe_pick", "path": "/Group/plate", "component": "/Group/plate/faces/faces_5"}
    )

    def hints() -> bool:
        return "fragile" in (probe(tab).get("info") or "")

    assert pump(hints, timeout=TIMEOUT), probe(tab)
    print("pick info:", probe(tab)["info"])
    # the inspector: the Workplane's stack as extra shapes under the model's root
    errors: list[str] = []
    plugin().viewer_message = _spy(plugin().viewer_message, errors)
    plugin().inspect(tab, "plate")
    assert pump(lambda: probe(tab)["viewer"]["leaves"] > 2, timeout=TIMEOUT), probe(tab)
    assert errors == []


def _spy(fn: Callable[..., Any], errors: list[str]) -> Callable[..., Any]:
    def spy(tab: Any, msg: dict[str, Any]) -> Any:
        if msg.get("kind") == "page_error":
            errors.append(str(msg.get("message")))
        return fn(tab, msg)

    return spy
