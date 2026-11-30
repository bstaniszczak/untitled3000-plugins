"""Each plugin folder passes the editor's own install checks (manifest validator, import
lint — from the ``untitled3000`` dev dependency) and matches its code and docs."""

from __future__ import annotations

import importlib
import json
import re
from importlib.metadata import version
from pathlib import Path

import pytest
from untitled3000.core.plugin_imports import scan_plugin
from untitled3000.core.plugin_manifest import validate_plugin_dir

from black_format.formatkit.engine import ToolSettings

REPO = Path(__file__).resolve().parent.parent
PLUGINS = ["black_format", "isort_format"]
EDITOR_VERSION = version("untitled3000")


@pytest.mark.parametrize("name", PLUGINS)
def test_editor_accepts_the_plugin_folder(name: str) -> None:
    manifest = validate_plugin_dir(REPO / name, editor_version=EDITOR_VERSION, expected_name=name)
    assert manifest.warnings == ()
    assert manifest.activates_on("on_syntax", "python")


@pytest.mark.parametrize("name", PLUGINS)
def test_only_stdlib_and_the_api_are_imported(name: str) -> None:
    assert [str(f) for f in scan_plugin(REPO / name)] == []


@pytest.mark.parametrize("name", PLUGINS)
def test_manifest_matches_the_code(name: str) -> None:
    manifest = validate_plugin_dir(REPO / name, editor_version=EDITOR_VERSION, expected_name=name)
    spec = importlib.import_module(f"{name}.main").SPEC
    assert spec.plugin == name
    assert [c.id for c in manifest.commands] == [spec.command_id]
    assert manifest.commands[0].kind == "text"
    defaults = {s.key: s.default for s in manifest.settings}
    assert set(defaults) == {f for f in ToolSettings.__dataclass_fields__}
    assert ToolSettings.from_lookup(lambda k, d: defaults.get(k, d)) == ToolSettings()
    assert all(s.description for s in manifest.settings)


def _semver(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


@pytest.mark.parametrize("name", PLUGINS)
def test_docs_and_version(name: str) -> None:
    folder = REPO / name
    data = json.loads((folder / "plugin.json").read_text(encoding="utf-8"))
    changelog = (folder / "CHANGELOG.md").read_text(encoding="utf-8")
    sections = re.findall(r"^## \[([^\]]+)\]", changelog, re.MULTILINE)
    released = [s for s in sections if s != "Unreleased"]
    assert released and all(re.fullmatch(r"\d+\.\d+\.\d+", s) for s in released)
    if sections[0] == "Unreleased" and data["version"] != released[0]:
        # the next release: plugin.json has its version before the changelog is stamped
        # (tools/release_plugin.py)
        assert _semver(data["version"]) > _semver(released[0])
    else:
        assert released[0] == data["version"]
    readme = (folder / "README.md").read_text(encoding="utf-8")
    for key in ToolSettings.__dataclass_fields__:
        assert f"{name}.{key}" in readme or f"`{key}`" in readme
    assert data["contributes"]["commands"][0]["title"] in readme
