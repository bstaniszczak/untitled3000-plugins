"""Connections: parsing, the merge of user and project settings by name, the settings
layers, saving from the form, and the secret key of a password."""

from __future__ import annotations

from pathlib import Path

import pytest

from sql_client import connections as cx


def conn(obj: dict, source: str = "user", root: str | Path | None = None) -> cx.Connection:
    c, problems = cx.parse(obj, source=source, root=root)
    assert c is not None, problems
    return c


def test_parse_defaults_and_aliases() -> None:
    c = conn({"name": "prod", "dialect": "postgres", "host": "db1"})
    assert (c.dialect, c.port, c.read_only, c.confirm_risky) == ("postgresql", 5432, False, True)
    assert conn({"name": "m", "dialect": "MariaDB"}).port == 3306
    s = conn({"name": "s", "dialect": "sqlite3", "path": " app.db ", "port": 1})
    assert (s.dialect, s.path, s.port) == ("sqlite", "app.db", None)


@pytest.mark.parametrize(
    ("obj", "problem"),
    [
        ({"dialect": "mysql"}, 'needs a "name"'),
        ({"name": "x", "dialect": "oracle"}, '"dialect" must be one of'),
        ({"name": "x", "dialect": "sqlite"}, 'needs a "path"'),
        ("nope", "must be an object"),
    ],
)
def test_parse_rejects(obj: object, problem: str) -> None:
    c, problems = cx.parse(obj)
    assert c is None
    assert any(problem in p for p in problems)


def test_parse_warns_but_keeps() -> None:
    c, problems = cx.parse(
        {
            "name": "x",
            "dialect": "mysql",
            "password": "secret",
            "port": "70000",
            "read_only": "yes",
            "options": {"ssl": {"ca": 1}},
        }
    )
    assert c is not None
    assert c.port == 3306 and c.read_only is False and c.options == {}
    text = " ".join(problems)
    assert "password in settings is ignored" in text
    assert '"port"' in text and '"read_only"' in text and '"options"' in text
    assert "secret" not in text


def test_describe_and_settings_form() -> None:
    c = conn(
        {"name": "p", "dialect": "postgresql", "host": "db", "user": "app", "database": "shop"}
    )
    assert c.describe() == "postgresql://app@db:5432/shop"
    assert c.to_settings() == {
        "name": "p",
        "dialect": "postgresql",
        "host": "db",
        "port": 5432,
        "database": "shop",
        "user": "app",
    }
    ro = conn(
        {
            "name": "r",
            "dialect": "sqlite",
            "path": "a.db",
            "read_only": True,
            "confirm_risky": False,
        }
    )
    assert ro.to_settings() == {
        "name": "r",
        "dialect": "sqlite",
        "path": "a.db",
        "read_only": True,
        "confirm_risky": False,
    }
    assert ro.describe() == "sqlite:a.db"
    assert not ro.needs_password


def test_to_backend_resolves_a_relative_sqlite_path(tmp_path: Path) -> None:
    c = conn({"name": "s", "dialect": "sqlite", "path": "data/app.db"})
    assert c.to_backend(tmp_path)["path"] == str(tmp_path / "data" / "app.db")
    assert c.to_backend(tmp_path)["read_only"] is False
    mem = conn({"name": "m", "dialect": "sqlite", "path": ":memory:"})
    assert mem.to_backend(tmp_path)["path"] == ":memory:"


def test_merge_never_lets_a_project_entry_replace_a_user_one() -> None:
    user = [conn({"name": n, "dialect": "mysql", "host": "u"}) for n in ("a", "b", "c")]
    project = [
        conn({"name": "b", "dialect": "mysql", "host": "p", "user": "u"}, "project", root="/p"),
        conn({"name": "z", "dialect": "mysql", "host": "q", "user": "u"}, "project", root="/p"),
        conn({"name": "A", "dialect": "mysql", "host": "p", "user": "u"}, "project", root="/p"),
    ]
    merged, problems = cx.merge(user, project)
    assert [(c.name, c.host, c.source) for c in merged] == [
        ("a", "u", "user"),
        ("b", "u", "user"),
        ("c", "u", "user"),
        ("z", "q", "project"),
    ]
    # names compare ignoring case: "A" would look like the user's "a"
    assert len(problems) == 2
    assert "'b' is not used" in problems[0] and "'A' is not used" in problems[1]


def test_parse_list_duplicates_and_bad_values() -> None:
    conns, problems = cx.parse_list(
        [{"name": "a", "dialect": "mysql"}, {"name": "a", "dialect": "sqlite", "path": "x"}, 3],
        source="user",
    )
    assert [(c.name, c.dialect) for c in conns] == [("a", "sqlite")]
    assert len(problems) == 2
    assert cx.parse_list({"a": 1}, source="user")[1]
    assert cx.parse_list(None, source="user") == ([], [])


USER = [
    {"name": "dev", "dialect": "postgresql", "host": "localhost"},
    {"name": "shared", "dialect": "mysql", "host": "user-host"},
]
PROJECT = [
    {"name": "shared", "dialect": "mysql", "host": "project-host", "user": "app"},
    {"name": "local", "dialect": "sqlite", "path": "app.db"},
]


def test_layers_and_effective(tmp_path: Path) -> None:
    layers = cx.layers_of(USER, PROJECT, root=tmp_path)
    assert layers.problems == []
    merged, problems = cx.effective(layers, trusted=True)
    assert [(c.name, c.source) for c in merged] == [
        ("dev", "user"),
        ("shared", "user"),
        ("local", "project"),
    ]
    assert merged[1].host == "user-host"
    assert len(problems) == 1 and "'shared' is not used" in problems[0]
    assert layers.user_raw == USER and layers.project_raw == PROJECT


def test_an_untrusted_folder_offers_only_the_users_connections(tmp_path: Path) -> None:
    layers = cx.layers_of(USER, PROJECT, root=tmp_path)
    merged, problems = cx.effective(layers, trusted=False)
    assert [(c.name, c.source) for c in merged] == [("dev", "user"), ("shared", "user")]
    assert problems == [cx.UNTRUSTED]
    # nothing from the project: nothing to say
    assert cx.effective(cx.layers_of(USER, None, has_project=False), trusted=False) == (
        merged,
        [],
    )


def test_a_layer_that_does_not_set_the_key(tmp_path: Path) -> None:
    layers = cx.layers_of(None, PROJECT, has_user=False, root=tmp_path)
    assert layers.user is None and layers.user_raw is None
    assert [c.name for c in cx.effective(layers, trusted=True)[0]] == ["shared", "local"]
    empty = cx.layers_of(None, None, has_user=False, has_project=False)
    assert cx.effective(empty, trusted=True) == ([], [])


def test_layers_report_problems_and_keep_the_raw_list() -> None:
    raw = [{"name": "x", "dialect": "oracle"}, {"name": "ok", "dialect": "mysql"}]
    layers = cx.layers_of(raw, None, has_project=False)
    assert [c.name for c in layers.user or []] == ["ok"]
    assert layers.user_raw == raw  # the unusable entry stays when the list is written back
    assert any("dialect" in p for p in layers.problems)
    bad = cx.layers_of({"not": "a list"}, None, has_project=False)
    assert bad.problems and bad.user_raw is None


def test_upsert_and_remove_keep_other_entries() -> None:
    items = [{"name": "a", "dialect": "sqlite"}, "junk", {"name": "b", "x": 1}]
    assert cx.upsert(items, {"name": "b2"}, "b") == [items[0], "junk", {"name": "b2"}]
    assert cx.upsert(items, {"name": "c"}, "c")[-1] == {"name": "c"}
    assert cx.remove(items, "a") == ["junk", {"name": "b", "x": 1}]
    assert items[2] == {"name": "b", "x": 1}  # not changed in place


def test_plan_save_to_the_user_settings() -> None:
    layers = cx.layers_of(USER, None, has_project=False)
    new = conn({"name": "new", "dialect": "sqlite", "path": "n.db"})
    ((scope, value),) = cx.plan_save(new, layer="user", layers=layers)
    assert scope == "user"
    assert [c["name"] for c in value or []] == ["dev", "shared", "new"]
    assert value is not None and value[-1] == {"name": "new", "dialect": "sqlite", "path": "n.db"}


def test_plan_save_renames_in_place() -> None:
    layers = cx.layers_of(USER, None, has_project=False)
    original = conn({"name": "dev", "dialect": "postgresql", "host": "localhost"})
    renamed = conn({"name": "dev2", "dialect": "postgresql", "host": "h"})
    ((_scope, value),) = cx.plan_save(renamed, layer="user", layers=layers, original=original)
    assert [c["name"] for c in value or []] == ["dev2", "shared"]


def test_plan_save_moves_between_layers() -> None:
    layers = cx.layers_of(USER, PROJECT)
    original = conn({"name": "dev", "dialect": "postgresql"}, "user")
    moved = conn({"name": "dev", "dialect": "postgresql", "host": "h", "user": "u"}, "project")
    writes = cx.plan_save(moved, layer="project", layers=layers, original=original)
    assert [s for s, _ in writes] == ["project", "user"]
    assert [c["name"] for c in writes[0][1] or []] == ["shared", "local", "dev"]
    assert [c["name"] for c in writes[1][1] or []] == ["shared"]
    # the last one of a layer: the key goes (unset)
    only = cx.layers_of([{"name": "x", "dialect": "mysql"}], None, has_project=False)
    x = conn({"name": "x", "dialect": "mysql"}, "user")
    writes = cx.plan_save(
        conn({"name": "x", "dialect": "mysql", "host": "h", "user": "u"}, "project"),
        layer="project",
        layers=only,
        original=x,
    )
    assert writes == [
        (
            "project",
            [{"name": "x", "dialect": "mysql", "host": "h", "port": 3306, "user": "u"}],
        ),
        ("user", None),
    ]


def test_plan_save_never_writes_a_password() -> None:
    layers = cx.layers_of(None, None, has_user=False, has_project=False)
    c = conn({"name": "p", "dialect": "postgresql", "password": "hunter2"})
    ((_scope, value),) = cx.plan_save(c, layer="user", layers=layers)
    assert value == [{"name": "p", "dialect": "postgresql", "port": 5432}]


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("prod", "prod"),
        ("Prod", "Prod"),
        ("db.prod-1@eu_west", "db.prod-1@eu_west"),
        ("Prod DB", "Prod:0020DB"),
        ("a:b", "a:003ab"),
        ("_x", "0:005fx"),
        ("baza żółta", "baza:0020:017c:00f3:0142ta"),
        ("😀", "0:d83d:de00"),
    ],
)
def test_secret_key(name: str, key: str) -> None:
    assert cx.secret_key(name) == key


def test_secret_keys_differ_by_case_and_stay_valid() -> None:
    keys = {cx.secret_key(n) for n in ("prod", "Prod", "PROD", "Prod DB", "Prod:0020DB")}
    assert len(keys) == 5
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-@:")
    for k in {*keys, cx.secret_key("_x"), cx.secret_key("😀")}:
        assert set(k) <= allowed and k[0].isalnum()
    with pytest.raises(ValueError):
        cx.secret_key("x" * 129)


@pytest.mark.parametrize(
    "name", ["prod", "Prod DB", "_x", "a:b", "baza żółta", "😀", "-", "x" * 128]
)
def test_secret_keys_pass_the_editors_check(name: str) -> None:
    from untitled3000.core.secrets_naming import check_key

    assert check_key(cx.secret_key(name)) is None


def test_a_project_layer_without_its_folder_is_never_used() -> None:
    project = [{"name": "p", "dialect": "mysql", "host": "h", "user": "u"}]
    layers = cx.layers_of(USER, project)  # no root
    assert layers.project and not layers.project[0].root
    merged, problems = cx.effective(layers, trusted=True)
    assert [c.source for c in merged] == ["user", "user"] and problems == [cx.UNTRUSTED]
