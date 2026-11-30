"""Editing JSONC in place: comments, layout and other members stay byte for byte."""

from __future__ import annotations

import json

import pytest

from sql_client import jsonc_edit as je

PATH = ("sql_client", "connections")
PROJECT = ("settings", "sql_client", "connections")

USER = """// my settings
{
    "editor.font_size": 13, // big enough
    /* the plugin */
    "sql_client": {
        "connections": [
            // production, careful
            {"name": "prod", "dialect": "postgresql", "host": "db1"},
            {
                "name": "local",
                "dialect": "sqlite",
                "path": "app.db", // relative
            },
        ],
        "page_size": 200,
    },
}
"""


def strip(text: str) -> object:
    return je.loads(text)


def test_loads_jsonc() -> None:
    data = strip(USER)
    assert isinstance(data, dict)
    assert data["sql_client"]["connections"][1]["path"] == "app.db"
    assert je.loads("") is None
    assert je.loads("// nothing") is None
    with pytest.raises(je.JsoncError):
        je.loads("{")


def test_get_nested_and_dotted() -> None:
    assert je.get(USER, PATH)[0]["name"] == "prod"
    dotted = '{"sql_client.connections": [{"name": "a"}]}'
    assert je.get(dotted, PATH) == [{"name": "a"}]
    project = '{"settings": {"sql_client.connections": [{"name": "p"}]}}'
    assert je.get(project, PROJECT) == [{"name": "p"}]
    assert je.get('{"settings": {}}', PROJECT) is None


def test_upsert_replaces_the_named_item_and_keeps_comments() -> None:
    item = {"name": "local", "dialect": "sqlite", "path": "other.db"}
    out = je.upsert_item(USER, PATH, item)
    assert "// production, careful" in out
    assert "// my settings" in out
    assert '"editor.font_size": 13, // big enough' in out
    assert '"page_size": 200' in out
    data = je.loads(out)
    assert data["sql_client"]["connections"][1] == item
    assert data["sql_client"]["connections"][0]["host"] == "db1"
    # only the replaced item changed; it takes the file's indentation (4 spaces a level)
    head = USER[: USER.index('{\n                "name": "local"')]
    tail = USER[USER.index("},\n        ],") + 1 :]
    block = (
        "{\n"
        '                "name": "local",\n'
        '                "dialect": "sqlite",\n'
        '                "path": "other.db"\n'
        "            }"
    )
    assert out == head + block + tail


def test_upsert_appends_a_new_item_with_the_siblings_indent() -> None:
    out = je.upsert_item(USER, PATH, {"name": "new", "dialect": "mysql", "port": 3307})
    data = je.loads(out)
    assert [c["name"] for c in data["sql_client"]["connections"]] == ["prod", "local", "new"]
    assert '\n            {\n                "name": "new",' in out
    assert "// relative" in out


def test_upsert_renames_by_the_old_name() -> None:
    out = je.upsert_item(USER, PATH, {"name": "prod2", "dialect": "postgresql"}, name="prod")
    names = [c["name"] for c in je.loads(out)["sql_client"]["connections"]]
    assert names == ["prod2", "local"]


def test_upsert_creates_the_list_in_an_empty_or_missing_file() -> None:
    out = je.upsert_item("", PATH, {"name": "a", "dialect": "sqlite", "path": "x.db"})
    assert je.loads(out) == {
        "sql_client": {"connections": [{"name": "a", "dialect": "sqlite", "path": "x.db"}]}
    }
    out = je.upsert_item('{\n  // hi\n  "a": 1\n}\n', PATH, {"name": "b", "dialect": "mysql"})
    assert "// hi" in out
    assert je.loads(out)["sql_client"]["connections"] == [{"name": "b", "dialect": "mysql"}]
    assert je.loads(out)["a"] == 1


def test_upsert_into_an_existing_namespace_object() -> None:
    text = '{\n  "sql_client": {\n    "page_size": 10 // small\n  }\n}\n'
    out = je.upsert_item(text, PATH, {"name": "a", "dialect": "mysql"})
    assert "// small" in out
    data = je.loads(out)
    assert data["sql_client"] == {
        "page_size": 10,
        "connections": [{"name": "a", "dialect": "mysql"}],
    }


def test_upsert_into_project_settings() -> None:
    text = '{\n  "python": ".venv",\n  "settings": {\n    "editor.tab_size": 2\n  }\n}\n'
    out = je.upsert_item(text, PROJECT, {"name": "p", "dialect": "sqlite", "path": "a.db"})
    data = je.loads(out)
    assert data["python"] == ".venv"
    assert data["settings"]["editor.tab_size"] == 2
    assert data["settings"]["sql_client"]["connections"][0]["name"] == "p"


def test_upsert_dotted_key_list() -> None:
    text = '{\n  "sql_client.connections": [\n    {"name": "a", "dialect": "mysql"}\n  ]\n}\n'
    out = je.upsert_item(text, PATH, {"name": "a", "dialect": "mysql", "port": 1})
    assert je.loads(out) == {
        "sql_client.connections": [{"name": "a", "dialect": "mysql", "port": 1}]
    }


def test_remove_item_keeps_the_rest() -> None:
    out = je.remove_item(USER, PATH, "prod")
    assert "// production, careful" in out  # a comment line above stays
    assert [c["name"] for c in je.loads(out)["sql_client"]["connections"]] == ["local"]
    out = je.remove_item(USER, PATH, "local")
    assert [c["name"] for c in je.loads(out)["sql_client"]["connections"]] == ["prod"]
    assert je.remove_item(USER, PATH, "missing") == USER
    assert je.remove_item("{}", PATH, "x") == "{}"


def test_remove_the_last_item_without_trailing_comma() -> None:
    text = '{"sql_client": {"connections": [\n  {"name": "a"},\n  {"name": "b"}\n]}}'
    out = je.remove_item(text, PATH, "b")
    assert json.loads(out) == {"sql_client": {"connections": [{"name": "a"}]}}
    out = je.remove_item(text, PATH, "a")
    assert json.loads(out) == {"sql_client": {"connections": [{"name": "b"}]}}


def test_set_member_keeps_crlf() -> None:
    text = '{\r\n  "a": 1\r\n}\r\n'
    out = je.set_member(text, ["b", "c"], [1, 2])
    assert "\r\n" in out and "\n" not in out.replace("\r\n", "")
    assert je.loads(out) == {"a": 1, "b": {"c": [1, 2]}}


def test_set_member_replaces_every_spelling() -> None:
    text = '{"sql_client.page_size": 1, "sql_client": {"page_size": 2}}'
    out = je.set_member(text, ["sql_client", "page_size"], 3)
    assert out == '{"sql_client.page_size": 3, "sql_client": {"page_size": 3}}'


def test_not_an_object() -> None:
    with pytest.raises(je.JsoncError):
        je.set_member("[1]", ["a"], 1)
