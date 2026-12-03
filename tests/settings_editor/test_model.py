"""The settings editor's pure logic: schema entries, value parsing, edits at a JSON path, the
view of a setting's layers per scope, and an edit request turned into a write."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from settings_editor.model import (
    EditError,
    Entry,
    Write,
    apply_edit,
    entries_from_schema,
    json_type,
    layers_payload,
    parse_value,
    plan_write,
    scope_view,
    value_at,
)
from tests.fakes import FakeSettingInfo


# -- schema ----------------------------------------------------------------------------------
def test_entries_keep_order_and_read_optional_fields() -> None:
    plain = SimpleNamespace(
        key="c", default=None, type="string", description="", section="", scope="any", source="core"
    )
    infos = [
        FakeSettingInfo("a.b", 1, "integer", "d", "sec", "machine", "plug", {"x": "y"}),
        plain,
        FakeSettingInfo("a.b", 2, "integer"),  # a duplicate key is dropped
    ]
    entries = entries_from_schema(infos)
    assert [e.key for e in entries] == ["a.b", "c"]
    assert entries[0].machine and entries[0].source == "plug" and entries[0].docs == {"x": "y"}
    assert entries[1].docs == {} and not entries[1].machine  # an editor without `docs`
    assert entries[0].to_json()["docs"] == {"x": "y"}


# -- parsing ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "mode", "expected", "result"),
    [
        ("12", "text", "integer", 12),
        (" 12.0 ", "text", "integer", 12),
        ("1.5", "text", "number", 1.5),
        ("3", "text", "number", 3),
        ("hello", "text", "string", "hello"),
        (True, "bool", "boolean", True),
        ("true", "text", "boolean", True),
        ('{"a": [1, 2]}', "json", "object", {"a": [1, 2]}),
        ("[1]", "json", "array", [1]),
        ("null", "json", None, None),
    ],
)
def test_parse_value(raw: Any, mode: str, expected: str | None, result: Any) -> None:
    assert parse_value(raw, mode, expected) == result


@pytest.mark.parametrize(
    ("raw", "mode", "expected", "message"),
    [
        ("1.5", "text", "integer", "no fraction"),
        ("abc", "text", "number", "not a number"),
        ("", "text", "integer", "Enter a number"),
        ("nan", "text", "number", "finite"),
        ("inf", "text", "number", "finite"),
        ("{", "json", "object", "Not valid JSON"),
        ("NaN", "json", None, "Not valid JSON"),
        ("[1]", "json", "object", "needs an object"),
        ("1.5", "json", "integer", "no fraction"),
        ('"x"', "json", "number", "needs a number"),
        ("maybe", "text", "boolean", "true or false"),
        ("x", "text", "object", "as JSON"),
        (1, "bool", "boolean", "true / false"),
    ],
)
def test_parse_value_errors(raw: Any, mode: str, expected: str, message: str) -> None:
    with pytest.raises(EditError, match=message):
        parse_value(raw, mode, expected)


def test_a_null_default_takes_any_json_type() -> None:
    assert parse_value("[1]", "json", "string", default=None) == [1]
    assert parse_value("5", "json", "null", default=None) == 5
    with pytest.raises(EditError):
        parse_value("[1]", "json", "string", default="x")


def test_json_type() -> None:
    values = (None, True, 1, 1.5, "s", [1], {"a": 1})
    assert [json_type(v) for v in values] == [
        "null",
        "boolean",
        "integer",
        "number",
        "string",
        "array",
        "object",
    ]


# -- edits at a path -------------------------------------------------------------------------
BASE = {"py": {"args": ["--a", "--b"], "on": True}, "list": [{"n": 1}, {"n": 2}]}


def test_set_at_a_path_copies_and_keeps_the_rest() -> None:
    new = apply_edit(BASE, ["py", "on"], "set", False)
    assert new["py"]["on"] is False and BASE["py"]["on"] is True
    assert apply_edit(BASE, ["list", 1, "n"], "set", 9)["list"][1] == {"n": 9}
    assert apply_edit(BASE, ["py", "args", 0], "set", "--x")["py"]["args"] == ["--x", "--b"]
    assert apply_edit(BASE, [], "set", [1]) == [1]


def test_set_needs_an_existing_element() -> None:
    with pytest.raises(EditError, match="no longer exists"):
        apply_edit(BASE, ["py", "nope"], "set", 1)
    with pytest.raises(EditError, match="no longer exists"):
        apply_edit(BASE, ["list", 5], "set", 1)
    with pytest.raises(EditError, match="Bad path"):
        apply_edit(BASE, [True], "set", 1)
    with pytest.raises(EditError, match="no longer exists"):
        apply_edit(BASE, ["py", 0], "set", 1)  # an index on an object


def test_add_a_key_or_an_item() -> None:
    assert apply_edit(BASE, ["py"], "add", 1, "new")["py"]["new"] == 1
    assert apply_edit(BASE, ["py", "args"], "add", "--c")["py"]["args"] == ["--a", "--b", "--c"]
    assert apply_edit(BASE, ["py", "args"], "add", "--z", 0)["py"]["args"][0] == "--z"
    assert apply_edit({}, [], "add", None, "k") == {"k": None}
    assert apply_edit([], [], "add", 1) == [1]


def test_add_errors() -> None:
    with pytest.raises(EditError, match="exists already"):
        apply_edit(BASE, ["py"], "add", 1, "on")
    with pytest.raises(EditError, match="key is needed"):
        apply_edit(BASE, ["py"], "add", 1, "")
    with pytest.raises(EditError, match="out of range"):
        apply_edit(BASE, ["py", "args"], "add", 1, 9)
    with pytest.raises(EditError, match="only be added"):
        apply_edit(BASE, ["py", "on"], "add", 1, "k")


def test_remove_a_key_or_an_item() -> None:
    assert "on" not in apply_edit(BASE, ["py", "on"], "remove")["py"]
    assert apply_edit(BASE, ["py", "args", 0], "remove")["py"]["args"] == ["--b"]
    assert apply_edit(BASE, ["list", 0], "remove")["list"] == [{"n": 2}]
    assert BASE["list"] == [{"n": 1}, {"n": 2}]
    with pytest.raises(EditError, match="Reset"):
        apply_edit(BASE, [], "remove")
    with pytest.raises(EditError, match="no longer exists"):
        apply_edit(BASE, ["py", "zzz"], "remove")
    with pytest.raises(EditError, match="Unknown edit"):
        apply_edit(BASE, ["py"], "frobnicate")


def test_value_at() -> None:
    assert value_at(BASE, ["list", 1, "n"]) == 2


# -- layers ----------------------------------------------------------------------------------
def layers(**kw: Any) -> SimpleNamespace:
    base: dict[str, Any] = {
        "key": "k",
        "value": None,
        "default": 1,
        "user": None,
        "project": None,
        "has_default": True,
        "has_user": False,
        "has_project": False,
    }
    return SimpleNamespace(**{**base, **kw})


ENTRY = Entry("k", "integer", 1)


def test_nothing_set_shows_the_default_in_both_scopes() -> None:
    p = layers_payload(layers(), ENTRY)
    assert p["user"] == {"set": False, "value": 1, "origin": "default"}
    assert p["project"] == {"set": False, "value": 1, "origin": "default"}


def test_a_user_value_is_inherited_by_the_project_scope() -> None:
    p = layers_payload(layers(user=5, has_user=True, value=5), ENTRY)
    assert p["user"] == {"set": True, "value": 5, "origin": "user"}
    assert p["project"] == {"set": False, "value": 5, "origin": "user"}


def test_a_project_value_hides_the_user_one_with_a_note_in_the_user_scope() -> None:
    p = layers_payload(layers(user=5, project=7, has_user=True, has_project=True, value=7), ENTRY)
    assert p["project"] == {"set": True, "value": 7, "origin": "project"}
    assert p["user"] == {
        "set": True,
        "value": 5,
        "origin": "user",
        "effective": 7,
        "effective_from": "project",
    }


def test_a_project_value_over_the_default_notes_it_in_the_user_scope() -> None:
    v = scope_view(layers(project=7, has_project=True, value=7), ENTRY, "user")
    assert (v["set"], v["value"], v["origin"]) == (False, 1, "default")
    assert (v["effective"], v["effective_from"]) == (7, "project")


def test_a_value_equal_to_the_default_still_counts_as_set() -> None:
    v = scope_view(layers(user=1, has_user=True, value=1), ENTRY, "user")
    assert v["set"] is True and "effective" not in v


def test_the_entry_default_is_used_when_the_layers_have_none() -> None:
    v = scope_view(layers(default=None, has_default=False), Entry("k", "integer", 3), "user")
    assert v["value"] == 3


def test_values_are_copies() -> None:
    src = layers(user=[1], has_user=True, value=[1])
    v = scope_view(src, Entry("k", "array", []), "user")
    v["value"].append(2)
    assert src.user == [1]


# -- an edit request -------------------------------------------------------------------------
SERVERS = Entry("lsp.servers", "object", {"a": {"command": "x"}})
RULERS = Entry("editor.rulers", "array", [80])
INT = Entry("a", "integer", 1)


def test_plan_a_scalar() -> None:
    assert plan_write(INT, 1, {"op": "set", "mode": "text", "raw": "42"}) == Write(value=42)
    with pytest.raises(EditError, match="no fraction"):
        plan_write(INT, 1, {"op": "set", "mode": "text", "raw": "4.2"})
    flag = Entry("a", "boolean", False)
    assert plan_write(flag, False, {"op": "set", "mode": "bool", "raw": True}) == Write(value=True)


def test_plan_reset_and_restore() -> None:
    assert plan_write(RULERS, [80], {"op": "reset"}) == Write(unset=True)
    unset = {"op": "restore", "snapshot": {"set": False, "value": [1]}}
    assert plan_write(RULERS, [80], unset) == Write(unset=True)
    was_set = {"op": "restore", "snapshot": {"set": True, "value": [1]}}
    assert plan_write(RULERS, [80], was_set) == Write(value=[1])
    with pytest.raises(EditError, match="needs an array"):
        plan_write(RULERS, [80], {"op": "restore", "snapshot": {"set": True, "value": 1}})
    with pytest.raises(EditError, match="Nothing to restore"):
        plan_write(RULERS, [80], {"op": "restore"})


def test_plan_nested_edits_write_the_whole_setting() -> None:
    base = {"a": {"command": "x", "n": 1}}
    req = {"op": "set", "path": ["a", "command"], "mode": "text", "raw": "y"}
    assert plan_write(SERVERS, base, req) == Write(value={"a": {"command": "y", "n": 1}})
    # the type of the existing element decides how text is read
    req = {"op": "set", "path": ["a", "n"], "mode": "text", "raw": "7"}
    assert plan_write(SERVERS, base, req).value["a"]["n"] == 7
    req = {"op": "set", "path": ["a", "n"], "mode": "text", "raw": "x"}
    with pytest.raises(EditError, match="not a number"):
        plan_write(SERVERS, base, req)
    # JSON mode may change the type inside a free-form object
    req = {"op": "set", "path": ["a", "n"], "mode": "json", "raw": '"s"'}
    assert plan_write(SERVERS, base, req).value["a"]["n"] == "s"


def test_plan_add_and_remove() -> None:
    base = {"a": {}}
    w = plan_write(SERVERS, base, {"op": "add", "path": ["a"], "name": "k", "raw": "[1]"})
    assert w.value == {"a": {"k": [1]}}
    assert plan_write(RULERS, [80], {"op": "add", "path": [], "raw": "100"}).value == [80, 100]
    req = {"op": "add", "path": [], "name": "0", "raw": "10"}
    assert plan_write(RULERS, [80], req).value == [10, 80]
    assert plan_write(RULERS, [80, 100], {"op": "remove", "path": [0]}).value == [100]
    with pytest.raises(EditError, match="Not valid JSON"):
        plan_write(RULERS, [80], {"op": "add", "path": [], "raw": "abc"})
    with pytest.raises(EditError, match="whole number"):
        plan_write(RULERS, [80], {"op": "add", "path": [], "name": "x", "raw": "1"})


def test_plan_the_whole_setting_as_json_must_keep_its_type() -> None:
    req = {"op": "set", "path": [], "mode": "json", "raw": "[1, 2]"}
    assert plan_write(RULERS, [80], req) == Write(value=[1, 2])
    req = {"op": "set", "path": [], "mode": "json", "raw": '{"a": 1}'}
    with pytest.raises(EditError, match="needs an array"):
        plan_write(RULERS, [80], req)
    # unless the setting is null by default
    free = Entry("x.y", "string", None)
    req = {"op": "set", "path": [], "mode": "json", "raw": "[1]"}
    assert plan_write(free, None, req).value == [1]


def test_plan_rejects_nonsense() -> None:
    with pytest.raises(EditError, match="not a setting"):
        plan_write(None, 1, {"op": "reset"})
    with pytest.raises(EditError, match="Unknown edit"):
        plan_write(RULERS, [], {"op": "explode"})
    with pytest.raises(EditError, match="Bad path"):
        plan_write(RULERS, [], {"op": "set", "path": "x", "raw": "1"})
