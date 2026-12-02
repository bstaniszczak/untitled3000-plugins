"""The Django map inside the real editor (plugin API 1.2): the live backend runs in the
project's Python (``.untitled/project.json`` ``"python"``) with Django, F12 on a
``reverse(…)`` jumps to the view, the URLs pane loads, a Mermaid diagram renders under the
pages' CSP — and static mode when the project has no Python.

Run from an editor checkout with API 1.2 (editor 0.4.0); older editors skip it. The
project's Python: ``U3K_TEST_DJANGO_PYTHON`` (an interpreter with Django), else a virtual
environment made with ``uv`` (on PATH; Django from PyPI) once per run."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import pump
from untitled3000 import api

pytestmark = pytest.mark.skipif(
    not hasattr(api.PluginContext, "definition_provider"),
    reason="django_map needs plugin API 1.2 (editor 0.4.0)",
)

# Editors before 0.6.0 (plugin API 1.4) cannot tell whether a folder is trusted: live mode
# (the project's own Python) never starts there. The editor 0.6.0 fixtures trust tmp_path.
TRUST = hasattr(api.PluginContext, "is_trusted")
needs_trust = pytest.mark.skipif(
    not TRUST, reason="live mode needs a trusted folder: editor 0.6.0 (plugin API 1.4)"
)

REPO = Path(__file__).resolve().parent.parent
PLUGIN_SRC = REPO / "django_map"
FIXTURE = REPO / "tests" / "django_map" / "fixture_project"
MODULE = "u3k_plugins.django_map.main"
DJANGO = "django==6.1.3"
TIMEOUT = 60


@pytest.fixture(scope="session")
def django_python(tmp_path_factory: pytest.TempPathFactory) -> str:
    given = os.environ.get("U3K_TEST_DJANGO_PYTHON")
    if given:
        return given
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("no uv on PATH to make the project's environment (or U3K_TEST_DJANGO_PYTHON)")
    venv = tmp_path_factory.mktemp("django-venv") / "venv"
    subprocess.run([uv, "venv", "--python", sys.executable, str(venv)], check=True)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run([uv, "pip", "install", "--python", str(python), DJANGO], check=True)
    return str(python)


def make_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    data = home / "data"
    (data / "plugins").mkdir(parents=True)
    shutil.copytree(
        PLUGIN_SRC, data / "plugins" / "django_map", ignore=shutil.ignore_patterns("__pycache__")
    )
    (data / "plugins.json").write_text(json.dumps({"django_map": {"enabled": True}}))
    config = home / "config"
    config.mkdir(parents=True)
    (config / "settings.jsonc").write_text(json.dumps({"django_map": {"refresh_on_save": False}}))
    return home


def make_project(tmp_path: Path, python: str | None) -> Path:
    root = tmp_path / "mysite"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("__pycache__", "*.sqlite3"))
    (root / ".untitled").mkdir()
    config = {"python": python} if python else {}
    (root / ".untitled" / "project.json").write_text(json.dumps(config))
    return root


def plugin() -> Any:
    return sys.modules[MODULE].PLUGIN


def start(u3k: Any, project: Path) -> Any:
    host = u3k.app.plugins
    host.start(defer=False)
    rec = host.records["django_map"]
    assert rec.state in ("inactive", "active"), rec.error
    u3k.open_folder(project)
    assert pump(lambda: u3k.project_root == project.resolve(), timeout=TIMEOUT)
    return host


def stop(host: Any) -> None:
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


@pytest.fixture
def dj_home(tmp_path: Path) -> Path:
    """The plugin installed into the editor's U3K_HOME (before the editor starts)."""
    return make_home(tmp_path)


@pytest.fixture
def live_frame(
    dj_home: Path, tmp_path: Path, django_python: str, u3k: Any
) -> Iterator[tuple[Any, Path]]:
    assert dj_home == Path(os.environ["U3K_HOME"])
    project = make_project(tmp_path, django_python)
    host = start(u3k, project)
    yield u3k, project
    stop(host)


@pytest.fixture
def static_frame(dj_home: Path, tmp_path: Path, u3k: Any) -> Iterator[tuple[Any, Path]]:
    assert dj_home == Path(os.environ["U3K_HOME"])
    project = make_project(tmp_path, None)  # no project Python: static mode
    host = start(u3k, project)
    yield u3k, project
    stop(host)


def open_file(frame: Any, path: Path, text: str | None = None) -> Any:
    if text is not None:
        path.write_text(text, encoding="utf-8")
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None, timeout=TIMEOUT)
    return frame.find_view(path.resolve())


def project_state(frame: Any) -> Any:
    assert pump(lambda: MODULE in sys.modules and plugin() is not None, timeout=TIMEOUT)
    p = plugin().project()
    assert p is not None
    assert pump(lambda: p.mode in ("live", "static", "none"), timeout=TIMEOUT), p.mode
    return p


def go_to_definition(frame: Any, view: Any, needle: str) -> Any:
    text = view.GetText()
    view.GotoPos(len(text[: text.index(needle) + 2].encode("utf-8")))
    frame.focus_view(view)
    assert frame.run_command("lsp.goto_definition")


def arrived(frame: Any, target: Path) -> bool:
    v = frame.active_view()
    return v is not None and v.buffer.path == target.resolve()


def plugin_log(frame: Any) -> str:
    return "\n".join(e.format() for e in frame.app.plugins.log.for_plugin("django_map"))


@needs_trust
def test_f12_on_reverse_jumps_to_the_view(live_frame: tuple[Any, Path]) -> None:
    frame, project = live_frame
    view = open_file(
        frame,
        project / "check.py",
        'from django.urls import reverse\n\nURL = reverse("blog:archive", args=[2026])\n',
    )
    p = project_state(frame)
    assert p.mode == "live", f"{p.reason}\n{plugin_log(frame)}"
    assert p.info["django"].startswith("6.")
    go_to_definition(frame, view, "blog:archive")
    target = project / "blog" / "views.py"
    assert pump(lambda: arrived(frame, target), timeout=TIMEOUT), plugin_log(frame)
    v = frame.active_view()
    assert v.LineFromPosition(v.GetCurrentPos()) == 26  # def archive (below its decorators)


@needs_trust
def test_f12_on_a_template_name_in_a_template(live_frame: tuple[Any, Path]) -> None:
    frame, project = live_frame
    view = open_file(frame, project / "blog" / "templates" / "blog" / "post_list.html")
    assert project_state(frame).mode == "live"
    go_to_definition(frame, view, "base.html")
    assert pump(lambda: arrived(frame, project / "templates" / "base.html"), timeout=TIMEOUT)


@needs_trust
def test_the_urls_pane_loads(live_frame: tuple[Any, Path]) -> None:
    frame, project = live_frame
    open_file(frame, project / "blog" / "views.py")
    project_state(frame)
    assert frame.run_command("django.toggle_urls_pane")

    def loaded() -> bool:
        shown = plugin().shown_urls
        return shown is not None and len(shown[1]) > 10

    assert pump(loaded, timeout=TIMEOUT), plugin_log(frame)  # the page asked for them
    names = {u.get("full_name") for u in plugin().shown_urls[1]}
    assert {"blog:post-detail", "shop:order", "admin:index"} <= names
    assert "page:" not in plugin_log(frame)  # no page errors (CSP violations among them)


@needs_trust
def test_mermaid_renders_under_the_csp(live_frame: tuple[Any, Path]) -> None:
    frame, project = live_frame
    open_file(frame, project / "blog" / "views.py")
    project_state(frame)
    assert frame.run_command("django.show_model_diagram", {"app": "shop"})
    assert pump(lambda: plugin().rendered is not None, timeout=TIMEOUT), plugin_log(frame)
    rendered = plugin().rendered
    assert rendered["ok"], rendered
    assert rendered["title"] == "Models of shop"
    assert rendered["hooked"] >= 4  # the models can be clicked
    assert frame.run_command("django.show_migration_graph", {"app": "blog"})
    assert pump(
        lambda: (
            plugin().rendered is not None and plugin().rendered.get("title") == "Migrations of blog"
        ),
        timeout=TIMEOUT,
    ), plugin_log(frame)
    assert plugin().rendered["ok"], plugin().rendered
    log = plugin_log(frame)
    assert "page:" not in log, log  # no CSP violation, no uncaught error


def test_static_mode_without_a_project_python(static_frame: tuple[Any, Path]) -> None:
    frame, project = static_frame
    view = open_file(frame, project / "shop" / "check.py", 'redirect("shop:order", pk=1)\n')
    p = project_state(frame)
    assert p.mode == "static"
    # an editor before 0.6.0 names its missing trust first, 0.6.0 the missing Python
    assert "Python" in p.reason or "python" in p.reason or "trusted" in p.reason, p.reason
    go_to_definition(frame, view, "shop:order")
    assert pump(lambda: arrived(frame, project / "shop" / "views.py"), timeout=TIMEOUT)
    v = frame.active_view()
    assert v.LineFromPosition(v.GetCurrentPos()) == 18  # class OrderView


@pytest.mark.skipif(TRUST, reason="the editor has trust (0.6.0): the live tests cover it")
def test_without_editor_trust_the_project_python_is_not_used(
    dj_home: Path, tmp_path: Path, u3k: Any
) -> None:
    assert dj_home == Path(os.environ["U3K_HOME"])
    project = make_project(tmp_path, sys.executable)  # names a Python, which must not start
    host = start(u3k, project)
    try:
        open_file(u3k, project / "blog" / "views.py")  # a Python file starts the plugin
        p = project_state(u3k)
        assert p.mode == "static"
        assert "needs 0.6.0" in p.reason, p.reason
    finally:
        stop(host)
