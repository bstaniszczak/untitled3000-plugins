"""The plugin folder passes the editor's install checks, its manifest matches the code, the
backend stays readable by older Pythons (the runner needs 3.10+), and the docs cover the
commands and settings."""

from __future__ import annotations

import ast
import json
import re
import sys
from dataclasses import fields
from importlib.metadata import version
from pathlib import Path

from untitled3000.core.plugin_imports import scan_plugin
from untitled3000.core.plugin_manifest import validate_plugin_dir

from django_map import main as plugin

from .fakes_dj import DjContext, DjWindow

REPO = Path(__file__).resolve().parents[2]
FOLDER = REPO / "django_map"
BACKEND = FOLDER / "django_map_backend"
EDITOR_VERSION = version("untitled3000")


def manifest_json() -> dict:
    return json.loads((FOLDER / "plugin.json").read_text(encoding="utf-8"))


def test_editor_accepts_the_plugin_folder() -> None:
    m = validate_plugin_dir(FOLDER, editor_version=EDITOR_VERSION, expected_name="django_map")
    assert m.warnings == ()
    assert m.activates_on("on_syntax", "python") and m.activates_on("on_syntax", "html")
    assert [(b.name, b.module, b.envs) for b in m.backends] == [
        ("main", "django_map_backend.live", ("project",)),
        ("static", "django_map_backend.static", ("plugin",)),
    ]
    assert [(p.id, p.entry, p.placement) for p in m.panes] == [
        ("urls", "web/urls.html", "right"),
        ("diagram", "web/diagram.html", "bottom"),
    ]
    assert m.min_editor_version == "0.4.0"
    assert "requires" not in manifest_json()  # Django comes from the project


def test_the_editor_side_imports_only_stdlib_and_the_api() -> None:
    assert [str(f) for f in scan_plugin(FOLDER, skip=["django_map_backend"])] == []


def test_the_backend_imports_only_stdlib_and_django() -> None:
    allowed = set(sys.stdlib_module_names) | {"django"}
    for f in sorted(BACKEND.glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"), feature_version=(3, 10))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in allowed, f"{f.name}: {name}"
    # static mode and the shared code never import Django
    for name in ("common.py", "static.py"):
        assert "django." not in "".join(
            line
            for line in (BACKEND / name).read_text(encoding="utf-8").splitlines()
            if line.lstrip().startswith(("import ", "from "))
        )


def test_the_backend_package_name_is_unique() -> None:
    """The runner imports ``<package>.<module>`` with the plugin folder first on sys.path,
    so a common name (``backend``) would hide a project app of that name."""
    assert BACKEND.name == "django_map_backend"
    assert not (FOLDER / "backend").exists()


def test_manifest_commands_are_implemented(tmp_path: Path) -> None:
    m = validate_plugin_dir(FOLDER, editor_version=EDITOR_VERSION, expected_name="django_map")
    ctx = DjContext(DjWindow(tmp_path))
    plugin.activate(ctx)
    assert set(ctx.commands.registered) == {c.id for c in m.commands}
    for c in m.commands:
        assert c.id.startswith("django.")
        assert c.title and c.title.startswith("Django: ")
        assert c.description
        assert ctx.commands.registered[c.id].fn.__doc__
    assert ctx.definitions and ctx.hovers and set(ctx.panes) == {"urls", "diagram"}


def test_settings_defaults_match_the_code() -> None:
    settings = manifest_json()["contributes"]["settings"]
    defaults = plugin.Config()
    assert set(settings) == {f.name for f in fields(plugin.Config)}
    for key, spec in settings.items():
        assert spec["description"], key
        assert spec["default"] == getattr(defaults, key), key


def test_web_pages() -> None:
    web = FOLDER / "web"
    for page in ("urls", "diagram"):
        html = (web / f"{page}.html").read_text(encoding="utf-8")
        assert f'src="{page}.js"' in html
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)  # no inline code (CSP)
        assert not re.search(r"\son[a-z]+=", html)  # no inline handlers
        assert "http://" not in html and "https://" not in html  # no network
        assert (web / f"{page}.js").is_file()
    diagram = (web / "diagram.html").read_text(encoding="utf-8")
    assert 'src="vendor/mermaid/mermaid.min.js"' in diagram
    js = (web / "diagram.js").read_text(encoding="utf-8")
    assert 'securityLevel: "strict"' in js
    for f in web.glob("*.js"):
        text = f.read_text(encoding="utf-8")
        assert "eval(" not in text and "new Function" not in text, f.name
        assert "fetch(" not in text, f.name


def test_readme_and_changelog() -> None:
    readme = (FOLDER / "README.md").read_text(encoding="utf-8")
    data = manifest_json()
    for c in data["contributes"]["commands"]:
        assert c["title"] in readme and c["id"] in readme, c["id"]
    for key in data["contributes"]["settings"]:
        assert f"django_map.{key}" in readme, key
    assert "https://github.com/mstaniszczak/untitled3000-plugins#django_map" in readme
    changelog = (FOLDER / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## \[Unreleased\]", changelog, re.MULTILINE)
    root = (REPO / "README.md").read_text(encoding="utf-8")
    assert "(django_map/README.md)" in root
    row = next(line for line in root.splitlines() if "(django_map/README.md)" in line)
    released = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.MULTILINE)
    latest = f"`django_map/v{released[0]}`" if released else "not released yet"
    assert row.rstrip().endswith(f"| {latest} |")
