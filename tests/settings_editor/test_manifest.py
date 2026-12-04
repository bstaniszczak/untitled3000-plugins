"""The plugin folder passes the editor's install checks and the docs cover the command."""

from __future__ import annotations

import json
from pathlib import Path

from untitled3000.core.plugin_imports import scan_plugin
from untitled3000.core.plugin_manifest import validate_plugin_dir

FOLDER = Path(__file__).resolve().parents[2] / "settings_editor"


def manifest_json() -> dict:
    return json.loads((FOLDER / "plugin.json").read_text(encoding="utf-8"))


def test_editor_accepts_the_plugin_folder() -> None:
    m = validate_plugin_dir(FOLDER, editor_version="0.8.0", expected_name="settings_editor")
    # the pinned editor (API 1.4) does not know "permissions" yet; nothing else is wrong
    assert all("permissions" in w for w in m.warnings)
    assert [(p.id, p.entry, p.placement) for p in m.panes] == [
        ("settings", "web/index.html", "right")
    ]
    assert m.min_editor_version == "0.8.0"
    assert [c.id for c in m.commands] == ["settings_editor.open"]
    assert m.commands[0].title == "Preferences: Open Settings Editor"


def test_the_permission_and_the_menu_entry_are_declared() -> None:
    data = manifest_json()
    assert data["permissions"] == ["settings.write_any"]
    assert data["contributes"]["menu"] == [
        {"menu": "Preferences", "command": "settings_editor.open", "caption": "Settings Editor"}
    ]
    assert "contributes" in data and "settings" not in data["contributes"]  # none of its own


def test_only_stdlib_and_the_api_are_imported() -> None:
    assert [str(f) for f in scan_plugin(FOLDER)] == []


def test_docs() -> None:
    changelog = (FOLDER / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [Unreleased]" in changelog
    readme = (FOLDER / "README.md").read_text(encoding="utf-8")
    assert "Preferences: Open Settings Editor" in readme
    assert "## Using it" in readme
    assert "settings.write_any" in readme and "0.8.0" in readme


def test_the_page_lists_no_setting_by_hand() -> None:
    """The tree comes from the schema: no core setting key appears in the page or the shim."""
    text = "".join(
        p.read_text(encoding="utf-8")
        for p in [*FOLDER.glob("*.py"), *(FOLDER / "web").glob("*.js")]
    )
    for key in ("editor.font_size", "files.encoding", "lsp.servers", "terminal.profiles"):
        assert key not in text


def test_the_page_never_uses_innerhtml() -> None:
    for js in (FOLDER / "web").glob("*.js"):
        text = js.read_text(encoding="utf-8")
        assert (
            "innerHTML" not in text and "outerHTML" not in text and "insertAdjacentHTML" not in text
        )
        assert "eval(" not in text
