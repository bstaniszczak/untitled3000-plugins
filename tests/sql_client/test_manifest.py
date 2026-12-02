"""The plugin folder passes the editor's install checks, its manifest matches the code, the
backend stays importable by the editor's runner (Python 3.10+), and the docs cover the
commands and settings."""

from __future__ import annotations

import ast
import json
import re
import sys
from importlib.metadata import version
from pathlib import Path

from untitled3000.core.plugin_imports import scan_plugin
from untitled3000.core.plugin_manifest import validate_plugin_dir

from sql_client import main as plugin

from .fakes_sql import SqlContext, SqlWindow

REPO = Path(__file__).resolve().parents[2]
FOLDER = REPO / "sql_client"
EDITOR_VERSION = version("untitled3000")


def manifest_json() -> dict:
    return json.loads((FOLDER / "plugin.json").read_text(encoding="utf-8"))


def test_editor_accepts_the_plugin_folder() -> None:
    m = validate_plugin_dir(FOLDER, editor_version=EDITOR_VERSION, expected_name="sql_client")
    assert m.warnings == ()
    assert m.activates_on("on_syntax", "sql")
    assert [(b.name, b.module, b.envs) for b in m.backends] == [
        ("main", "backend.server", ("plugin",))
    ]
    assert m.min_editor_version == "0.6.0"  # plugin API 1.4: is_trusted, trust_changed
    assert [t.id for t in m.tree_views] == ["databases"]
    assert {e.command for e in m.menus} <= {c.id for c in m.commands}


def test_the_editor_side_imports_only_stdlib_and_the_api() -> None:
    assert [str(f) for f in scan_plugin(FOLDER, skip=["backend"])] == []


def test_the_backend_imports_only_stdlib_and_its_requires() -> None:
    allowed = set(sys.stdlib_module_names) | {"psycopg", "pymysql", "sqlparse", "backend"}
    for f in sorted((FOLDER / "backend").glob("*.py")):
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


def test_requires_name_the_dev_dependencies() -> None:
    requires = manifest_json()["requires"]
    assert {re.split(r"[\[<>=]", r)[0].lower() for r in requires} == {
        "psycopg",
        "pymysql",
        "sqlparse",
    }
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    for r in requires:
        assert f'"{r}"' in pyproject, r


def test_manifest_commands_are_implemented(tmp_path: Path) -> None:
    m = validate_plugin_dir(FOLDER, editor_version=EDITOR_VERSION, expected_name="sql_client")
    ctx = SqlContext(SqlWindow(tmp_path))
    plugin.activate(ctx)
    ctx.discard()
    assert set(ctx.commands.registered) == {c.id for c in m.commands}
    for c in m.commands:
        assert c.title and c.title.startswith("SQL: ")
        assert c.description
        assert ctx.commands.registered[c.id].fn.__doc__
    keys = {b.command: b.keys for b in m.keymap}
    assert keys == {"sql.run_statement": ("ctrl+enter",), "sql.run_file": ("ctrl+shift+enter",)}


def test_settings_defaults_match_the_code() -> None:
    settings = manifest_json()["contributes"]["settings"]
    assert set(settings) == {
        "connections",
        "default_connection",
        "page_size",
        "max_rows",
        "csv_delimiter",
        "results_panel",
    }
    assert all(s["description"] for s in settings.values())
    assert settings["page_size"]["default"] == 500
    assert settings["max_rows"]["default"] == 100_000
    assert settings["results_panel"]["default"] == "shown"
    # a project's connections are held back by the editor in an untrusted folder
    assert {k for k, s in settings.items() if s.get("scope") == "machine"} == {
        "connections",
        "default_connection",
    }
    m = validate_plugin_dir(FOLDER, editor_version=EDITOR_VERSION, expected_name="sql_client")
    assert set(m.machine_setting_keys()) == {
        "sql_client.connections",
        "sql_client.default_connection",
    }


def test_web_pages_exist() -> None:
    web = FOLDER / "web"
    for page in ("results", "connection", "confirm"):
        html = (web / f"{page}.html").read_text(encoding="utf-8")
        assert f'src="{page}.js"' in html and "<script>" not in html  # no inline code (CSP)
        assert (web / f"{page}.js").is_file()
    main = (FOLDER / "main.py").read_text(encoding="utf-8")
    for ref in re.findall(r'"(web/[^"]+)"', main):
        assert (FOLDER / ref).is_file(), ref


def test_readme_and_changelog() -> None:
    readme = (FOLDER / "README.md").read_text(encoding="utf-8")
    data = manifest_json()
    for c in data["contributes"]["commands"]:
        assert c["title"] in readme and c["id"] in readme
    for key in data["contributes"]["settings"]:
        assert f"`{key}`" in readme or f"sql_client.{key}" in readme
    assert "https://github.com/mstaniszczak/untitled3000-plugins#sql_client" in readme
    changelog = (FOLDER / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## \[Unreleased\]", changelog, re.MULTILINE)
    root = (REPO / "README.md").read_text(encoding="utf-8")
    assert "(sql_client/README.md)" in root
