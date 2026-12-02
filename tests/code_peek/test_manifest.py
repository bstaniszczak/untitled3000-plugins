"""The plugin folder passes the editor's install checks; the docs cover commands and settings."""

from __future__ import annotations

import ast
import json
import re
import sys
from importlib.metadata import version
from pathlib import Path

from untitled3000.core.plugin_imports import scan_plugin
from untitled3000.core.plugin_manifest import validate_plugin_dir

FOLDER = Path(__file__).resolve().parents[2] / "code_peek"


def test_editor_accepts_the_plugin_folder() -> None:
    editor = version("untitled3000")
    m = validate_plugin_dir(FOLDER, editor_version=editor, expected_name="code_peek")
    assert m.warnings == () and m.activates_on_startup() and m.min_editor_version == "0.5.0"
    assert [(b.name, b.module, b.envs) for b in m.backends] == [
        ("index", "peek_backend.server", ("plugin",))
    ]
    assert [str(f) for f in scan_plugin(FOLDER, skip=["peek_backend"])] == []


def test_backend_imports_and_syntax() -> None:
    allowed = set(sys.stdlib_module_names)
    for f in (FOLDER / "peek_backend").glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"), feature_version=(3, 10))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(a.name.split(".")[0] in allowed for a in node.names), f.name
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                assert node.module.split(".")[0] in allowed, (f.name, node.module)


def test_docs_and_version() -> None:
    data = json.loads((FOLDER / "plugin.json").read_text(encoding="utf-8"))
    changelog = (FOLDER / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [Unreleased]" in changelog and not re.findall(r"^## \[\d", changelog, re.M)
    readme = (FOLDER / "README.md").read_text(encoding="utf-8")
    for cmd in data["contributes"]["commands"]:
        assert cmd["title"] in readme and f"`{cmd['id']}`" in readme
    for key in data["contributes"]["settings"]:
        assert f"`code_peek.{key}`" in readme
    assert "## Using it" in readme
    for image in re.findall(r"\]\((docs/images/[^)]+)\)", readme):
        assert (FOLDER / image).is_file(), image
