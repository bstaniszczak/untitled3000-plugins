"""Connections: parsing, the merge of user and project settings by name, the settings
files, saving from the form, and the secret key of a password."""

from __future__ import annotations

from pathlib import Path

import pytest

from sql_client import connections as cx
from sql_client import jsonc_edit


def conn(obj: dict, source: str = "user") -> cx.Connection:
    c, problems = cx.parse(obj, source=source)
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


def test_merge_by_name_project_wins() -> None:
    user = [conn({"name": n, "dialect": "mysql", "host": "u"}) for n in ("a", "b", "c")]
    project = [
        conn({"name": "b", "dialect": "mysql", "host": "p"}, "project"),
        conn({"name": "z", "dialect": "mysql"}, "project"),
        conn({"name": "A", "dialect": "mysql", "host": "p"}, "project"),  # names are case-sensitive
    ]
    merged = cx.merge(user, project)
    assert [(c.name, c.host, c.source) for c in merged] == [
        ("a", "u", "user"),
        ("b", "p", "project"),
        ("c", "u", "user"),
        ("z", "", "project"),
        ("A", "p", "project"),
    ]


def test_parse_list_duplicates_and_bad_values() -> None:
    conns, problems = cx.parse_list(
        [{"name": "a", "dialect": "mysql"}, {"name": "a", "dialect": "sqlite", "path": "x"}, 3],
        source="user",
    )
    assert [(c.name, c.dialect) for c in conns] == [("a", "sqlite")]
    assert len(problems) == 2
    assert cx.parse_list({"a": 1}, source="user")[1]
    assert cx.parse_list(None, source="user") == ([], [])


@pytest.mark.parametrize(
    ("env", "platform", "expected"),
    [
        ({"U3K_HOME": "/tmp/h"}, "win32", Path("/tmp/h/config")),
        (
            {"APPDATA": "C:/Users/m/AppData/Roaming"},
            "win32",
            Path("C:/Users/m/AppData/Roaming/Untitled3000"),
        ),
        ({}, "darwin", Path("/home/m/Library/Application Support/Untitled3000")),
        ({"XDG_CONFIG_HOME": "/x"}, "linux", Path("/x/Untitled3000")),
        ({}, "linux", Path("/home/m/.config/Untitled3000")),
    ],
)
def test_user_config_dir(env: dict[str, str], platform: str, expected: Path) -> None:
    assert cx.user_config_dir(env, platform, Path("/home/m")) == expected


def test_user_settings_file_follows_u3k_home(tmp_path: Path) -> None:
    assert (
        cx.user_settings_file({"U3K_HOME": str(tmp_path)}) == tmp_path / "config" / "settings.jsonc"
    )


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


USER_TEXT = """{
  // shared
  "sql_client": {"connections": [
    {"name": "dev", "dialect": "postgresql", "host": "localhost"},
    {"name": "shared", "dialect": "mysql", "host": "user-host"}
  ]}
}
"""

PROJECT_TEXT = """{
  "settings": {
    "sql_client.connections": [
      {"name": "shared", "dialect": "mysql", "host": "project-host"},
      {"name": "local", "dialect": "sqlite", "path": "app.db"}
    ]
  }
}
"""


def test_read_layers_and_effective(tmp_path: Path) -> None:
    user = write(tmp_path / "config" / "settings.jsonc", USER_TEXT)
    project = write(tmp_path / "proj" / ".untitled" / "project.json", PROJECT_TEXT)
    layers = cx.read_layers(user, project)
    assert layers.problems == []
    merged = cx.effective(layers, from_editor=[])
    assert [(c.name, c.source) for c in merged] == [
        ("dev", "user"),
        ("shared", "project"),
        ("local", "project"),
    ]
    assert merged[1].host == "project-host"


def test_effective_falls_back_to_the_editors_value(tmp_path: Path) -> None:
    project = write(tmp_path / "proj" / ".untitled" / "project.json", PROJECT_TEXT)
    layers = cx.read_layers(tmp_path / "missing.jsonc", project)
    assert layers.user is None
    editor = [{"name": "dev", "dialect": "sqlite", "path": "d.db"}]
    names = [c.name for c in cx.effective(layers, editor)]
    assert names == ["dev", "shared", "local"]
    nothing = cx.read_layers(tmp_path / "missing.jsonc", None)
    assert [c.name for c in cx.effective(nothing, editor)] == ["dev"]


def test_read_layers_reports_a_broken_file(tmp_path: Path) -> None:
    user = write(tmp_path / "settings.jsonc", '{"sql_client": {"connections": [}')
    layers = cx.read_layers(user, None)
    assert layers.user is None
    assert layers.problems and "settings.jsonc" in layers.problems[0]


def test_save_to_user_settings_keeps_comments(tmp_path: Path) -> None:
    user = write(tmp_path / "settings.jsonc", USER_TEXT)
    new = conn({"name": "new", "dialect": "sqlite", "path": "n.db"})
    assert cx.save(new, layer="user", user_file=user, project=None) == [user]
    text = user.read_text(encoding="utf-8")
    assert "// shared" in text
    assert [c["name"] for c in jsonc_edit.get(text, cx.USER_PATH)] == ["dev", "shared", "new"]


def test_save_creates_missing_files(tmp_path: Path) -> None:
    user = tmp_path / "config" / "settings.jsonc"
    project = tmp_path / "proj" / ".untitled" / "project.json"
    c = conn({"name": "x", "dialect": "mysql"})
    cx.save(c, layer="user", user_file=user, project=project)
    assert jsonc_edit.get(user.read_text(encoding="utf-8"), cx.USER_PATH)[0]["name"] == "x"
    cx.save(c, layer="project", user_file=user, project=project)
    assert jsonc_edit.get(project.read_text(encoding="utf-8"), cx.PROJECT_PATH)[0]["name"] == "x"
    with pytest.raises(ValueError):
        cx.save(c, layer="project", user_file=user, project=None)


def test_save_renames_in_place(tmp_path: Path) -> None:
    user = write(tmp_path / "settings.jsonc", USER_TEXT)
    original = conn({"name": "dev", "dialect": "postgresql", "host": "localhost"})
    renamed = conn({"name": "dev2", "dialect": "postgresql", "host": "h"})
    cx.save(renamed, layer="user", user_file=user, project=None, original=original)
    names = [c["name"] for c in jsonc_edit.get(user.read_text(encoding="utf-8"), cx.USER_PATH)]
    assert names == ["dev2", "shared"]


def test_save_moves_between_layers(tmp_path: Path) -> None:
    user = write(tmp_path / "settings.jsonc", USER_TEXT)
    project = write(tmp_path / "p" / ".untitled" / "project.json", PROJECT_TEXT)
    original = conn({"name": "dev", "dialect": "postgresql"}, "user")
    moved = conn({"name": "dev", "dialect": "postgresql", "host": "h"}, "project")
    written = cx.save(moved, layer="project", user_file=user, project=project, original=original)
    assert written == [project, user]
    assert [c["name"] for c in jsonc_edit.get(user.read_text(encoding="utf-8"), cx.USER_PATH)] == [
        "shared"
    ]
    project_names = [
        c["name"] for c in jsonc_edit.get(project.read_text(encoding="utf-8"), cx.PROJECT_PATH)
    ]
    assert project_names == ["shared", "local", "dev"]


def test_save_writes_lf_and_no_password(tmp_path: Path) -> None:
    user = tmp_path / "settings.jsonc"
    c = conn({"name": "p", "dialect": "postgresql", "password": "hunter2"})
    cx.save(c, layer="user", user_file=user, project=None)
    data = user.read_bytes()
    assert b"\r\n" not in data
    assert b"hunter2" not in data and b"password" not in data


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
