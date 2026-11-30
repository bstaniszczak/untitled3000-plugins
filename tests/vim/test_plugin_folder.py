"""The vim folder passes the editor's own install checks (manifest validator, import lint —
from the ``untitled3000`` dev dependency), and its docs match the manifest."""

from __future__ import annotations

import json
import re
from importlib.metadata import version
from pathlib import Path

from untitled3000.core.plugin_imports import scan_plugin
from untitled3000.core.plugin_manifest import validate_plugin_dir

REPO = Path(__file__).resolve().parent.parent.parent
FOLDER = REPO / "vim"
EDITOR_VERSION = version("untitled3000")


def test_editor_accepts_the_plugin_folder() -> None:
    manifest = validate_plugin_dir(FOLDER, editor_version=EDITOR_VERSION, expected_name="vim")
    assert manifest.warnings == ()
    assert manifest.activates_on("on_startup")


def test_only_stdlib_and_the_api_are_imported() -> None:
    assert [str(f) for f in scan_plugin(FOLDER)] == []


def test_docs_and_version() -> None:
    data = json.loads((FOLDER / "plugin.json").read_text(encoding="utf-8"))
    changelog = (FOLDER / "CHANGELOG.md").read_text(encoding="utf-8")
    released = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.MULTILINE)
    assert released and released[0] == data["version"]
    readme = (FOLDER / "README.md").read_text(encoding="utf-8")
    for key in data["contributes"]["settings"]:
        assert f"`vim.{key}`" in readme, key
    for command in data["contributes"]["commands"]:
        if "title" in command:
            assert command["title"] in readme, command["title"]
