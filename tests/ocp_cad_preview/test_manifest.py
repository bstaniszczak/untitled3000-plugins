"""The plugin folder passes the editor's install checks, its manifest matches the code (every
command implemented and documented, settings defaults = the code's), the pages exist and
follow the editor's CSP rules, the vendored viewer is complete, and the docs cover the
commands and settings."""

from __future__ import annotations

import json
import re
from importlib.metadata import version
from pathlib import Path
from typing import Any

from untitled3000.core.plugin_imports import scan_plugin
from untitled3000.core.plugin_manifest import validate_plugin_dir

from ocp_cad_preview import main as plugin
from ocp_cad_preview.settings import PANES, Settings

from .fakes_cad import CadContext, CadWindow

REPO = Path(__file__).resolve().parents[2]
FOLDER = REPO / "ocp_cad_preview"
WEB = FOLDER / "web"
EDITOR_VERSION = version("untitled3000")
VENDOR = WEB / "vendor" / "three-cad-viewer"


def manifest_json() -> dict[str, Any]:
    return json.loads((FOLDER / "plugin.json").read_text(encoding="utf-8"))


def test_editor_accepts_the_plugin_folder() -> None:
    m = validate_plugin_dir(FOLDER, editor_version=EDITOR_VERSION, expected_name=FOLDER.name)
    assert m.warnings == ()
    assert m.activates_on("on_syntax", "python")
    assert [(b.name, b.module, b.envs) for b in m.backends] == [
        ("main", "backend.server", ("project",))
    ]
    assert m.min_editor_version == "0.5.0"  # plugin API 1.3
    assert [(p.id, p.entry) for p in m.panes] == [(p, f"web/{p}.html") for p in PANES]


def test_the_editor_side_imports_only_stdlib_and_the_api() -> None:
    assert [str(f) for f in scan_plugin(FOLDER, skip=["backend"])] == []


def test_manifest_commands_are_implemented(tmp_path: Path) -> None:
    m = validate_plugin_dir(FOLDER, editor_version=EDITOR_VERSION, expected_name=FOLDER.name)
    ctx = CadContext(CadWindow(tmp_path))
    plugin.activate(ctx)
    ctx.discard()
    assert set(ctx.commands.registered) == {c.id for c in m.commands}
    for c in m.commands:
        assert c.title and c.title.startswith("CAD: ")
        assert c.description
        assert ctx.commands.registered[c.id].fn.__doc__
    keys = {b.command: b.keys for b in m.keymap}
    assert keys == {"cad.run": ("ctrl+alt+r",), "cad.cancel": ("ctrl+alt+k",)}
    assert {e.command for e in m.menu} <= {c.id for c in m.commands}
    titles = {p.id: p.title for p in m.panes}
    assert titles == plugin.PANE_TITLES


def test_settings_defaults_match_the_code() -> None:
    settings = manifest_json()["contributes"]["settings"]
    assert set(settings) == set(Settings.keys())
    assert all(s["description"] for s in settings.values())
    assert {k: s["default"] for k, s in settings.items()} == Settings().defaults()
    assert Settings.read(lambda k, d: settings[k]["default"]) == Settings()


def test_web_pages_exist_and_follow_the_csp() -> None:
    pages = ["viewer", "save", *PANES]
    for page in pages:
        html = (WEB / f"{page}.html").read_text(encoding="utf-8")
        assert f'src="{page}.js"' in html, page
        assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None, page  # no inline code
        assert re.search(r"\son[a-z]+=", html) is None, page  # no inline handlers
        assert "http://" not in html and "https://" not in html, page
    main = (FOLDER / "main.py").read_text(encoding="utf-8")
    for ref in re.findall(r'"(web/[^"{]+)"', main):
        assert (FOLDER / ref).is_file(), ref
    for js in WEB.glob("*.js"):
        text = js.read_text(encoding="utf-8")
        assert "eval(" not in text and "new Function" not in text, js.name
        assert "innerHTML" not in text, js.name  # text only: names come from the script
        for imp in re.findall(r'from "(\./[^"]+)"', text):
            assert (WEB / imp).is_file(), f"{js.name}: {imp}"


def test_only_the_adapter_imports_the_viewer() -> None:
    for js in WEB.glob("*.js"):
        text = js.read_text(encoding="utf-8")
        if js.name != "tcv_adapter.js":
            assert "vendor/three-cad-viewer" not in text, js.name


def test_the_vendored_viewer_is_complete() -> None:
    meta = json.loads((VENDOR / "VERSION.json").read_text(encoding="utf-8"))
    assert meta["version"] == "5.2.1"
    assert meta["integrity"].startswith("sha512-")
    for name in (
        "three-cad-viewer.esm.min.js",
        "three-cad-viewer.css",
        "LICENSE",
        "THIRD_PARTY_LICENSES",
    ):
        assert (VENDOR / name).is_file(), name
    assert sorted(p.name for p in VENDOR.iterdir()) == sorted(
        [
            "three-cad-viewer.esm.min.js",
            "three-cad-viewer.css",
            "LICENSE",
            "THIRD_PARTY_LICENSES",
            "VERSION.json",
        ]
    )
    adapter = (WEB / "tcv_adapter.js").read_text(encoding="utf-8")
    assert "./vendor/three-cad-viewer/three-cad-viewer.esm.min.js" in adapter
    viewer = (WEB / "viewer.html").read_text(encoding="utf-8")
    assert "vendor/three-cad-viewer/three-cad-viewer.css" in viewer


def test_readme_and_changelog() -> None:
    readme = (FOLDER / "README.md").read_text(encoding="utf-8")
    data = manifest_json()
    for c in data["contributes"]["commands"]:
        assert c["title"] in readme and c["id"] in readme, c["id"]
    for key in data["contributes"]["settings"]:
        assert f"`{key}`" in readme or f"ocp_cad_preview.{key}" in readme, key
    for pane in PANES:
        assert plugin.PANE_TITLES[pane] in readme
    changelog = (FOLDER / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## \[Unreleased\]", changelog, re.MULTILINE)
    root = (REPO / "README.md").read_text(encoding="utf-8")
    assert "(ocp_cad_preview/README.md)" in root
