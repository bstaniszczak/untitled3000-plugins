"""Connections: ``sql_client.connections`` in the user settings and in a project's
``.untitled/project.json`` (``"settings"``), merged by name (a project entry wins), plus
where those files are (each is read on its own: the form saves into one of them), the
writes that save a connection (done by the editor, ``ctx.settings.set``) and the key of a
connection's password in the editor's secrets. Standard library only — this runs inside
the editor.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import jsonc

PLUGIN = "sql_client"
KEY = "connections"
USER_PATH = (PLUGIN, KEY)
PROJECT_PATH = ("settings", PLUGIN, KEY)
PROJECT_FILE = Path(".untitled") / "project.json"
APP_NAME = "Untitled3000"

DIALECTS = ("postgresql", "mysql", "sqlite")
ALIASES = {
    "postgresql": "postgresql",
    "postgres": "postgresql",
    "pg": "postgresql",
    "mysql": "mysql",
    "mariadb": "mysql",
    "sqlite": "sqlite",
    "sqlite3": "sqlite",
}
DEFAULT_PORTS = {"postgresql": 5432, "mysql": 3306}
FIELDS = (
    "name",
    "dialect",
    "host",
    "port",
    "database",
    "user",
    "path",
    "read_only",
    "confirm_risky",
    "options",
)


@dataclass(frozen=True, slots=True)
class Connection:
    """One entry of ``sql_client.connections``. ``source``: ``"user"`` or ``"project"``
    (where it was read from)."""

    name: str
    dialect: str
    host: str = ""
    port: int | None = None
    database: str = ""
    user: str = ""
    path: str = ""
    read_only: bool = False
    confirm_risky: bool = True
    options: Mapping[str, Any] = field(default_factory=dict)
    source: str = "user"

    @property
    def needs_password(self) -> bool:
        return self.dialect != "sqlite"

    @property
    def secret_key(self) -> str:
        return secret_key(self.name)

    def describe(self) -> str:
        """``postgresql://app@db1:5432/shop`` — no password, ever."""
        if self.dialect == "sqlite":
            return f"sqlite:{self.path}"
        who = f"{self.user}@" if self.user else ""
        port = f":{self.port}" if self.port else ""
        db = f"/{self.database}" if self.database else ""
        return f"{self.dialect}://{who}{self.host or 'localhost'}{port}{db}"

    def to_settings(self) -> dict[str, Any]:
        """The entry as written to a settings file (defaults and empty fields left out)."""
        out: dict[str, Any] = {"name": self.name, "dialect": self.dialect}
        if self.dialect == "sqlite":
            out["path"] = self.path
        else:
            for key in ("host", "port", "database", "user"):
                v = getattr(self, key)
                if v not in ("", None):
                    out[key] = v
        if self.read_only:
            out["read_only"] = True
        if not self.confirm_risky:
            out["confirm_risky"] = False
        if self.options:
            out["options"] = dict(self.options)
        return out

    def to_backend(self, project_root: Path | None) -> dict[str, Any]:
        """What the backend connects with (a relative SQLite path resolved against the
        project's folder)."""
        out = self.to_settings()
        out["read_only"] = self.read_only
        if self.dialect == "sqlite" and self.path not in ("", ":memory:"):
            p = Path(self.path).expanduser()
            if not p.is_absolute() and project_root is not None:
                p = project_root / p
            out["path"] = str(p)
        return out

    def to_form(self) -> dict[str, Any]:
        """The fields of the connection form."""
        return {
            "name": self.name,
            "dialect": self.dialect,
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "user": self.user,
            "path": self.path,
            "read_only": self.read_only,
            "confirm_risky": self.confirm_risky,
            "options": dict(self.options),
            "source": self.source,
        }


def _str(obj: Mapping[str, Any], key: str, problems: list[str], where: str) -> str:
    v = obj.get(key, "")
    if v is None:
        return ""
    if not isinstance(v, str):
        problems.append(f'{where}"{key}" must be a string')
        return ""
    return v.strip()


def parse(
    obj: Any, *, source: str = "user", where: str = ""
) -> tuple[Connection | None, list[str]]:
    """A settings entry → a :class:`Connection` (None when unusable) and the problems."""
    problems: list[str] = []
    if not isinstance(obj, Mapping):
        return None, [f"{where}a connection must be an object"]
    name = _str(obj, "name", problems, where)
    if not name:
        return None, [*problems, f'{where}a connection needs a "name"']
    where = f"{where}connection {name!r}: "
    raw = obj.get("dialect")
    dialect = ALIASES.get(str(raw).strip().lower()) if isinstance(raw, str) else None
    if dialect is None:
        return None, [*problems, f'{where}"dialect" must be one of {", ".join(DIALECTS)}']
    if "password" in obj:
        problems.append(
            f"{where}a password in settings is ignored — it is kept in the system keychain"
        )
    port: int | None = None
    if obj.get("port") not in (None, ""):
        try:
            port = int(obj["port"])
            if not 0 < port < 65536:
                raise ValueError
        except (TypeError, ValueError):
            problems.append(f'{where}"port" must be a number from 1 to 65535')
            port = None
    if port is None and dialect in DEFAULT_PORTS:
        port = DEFAULT_PORTS[dialect]
    flags: dict[str, bool] = {}
    for key, default in (("read_only", False), ("confirm_risky", True)):
        v = obj.get(key, default)
        if not isinstance(v, bool):
            problems.append(f'{where}"{key}" must be true or false')
            v = default
        flags[key] = v
    options = obj.get("options", {})
    if not isinstance(options, Mapping) or not all(
        isinstance(v, (str, int, float, bool)) for v in options.values()
    ):
        problems.append(f'{where}"options" must be an object of strings, numbers and booleans')
        options = {}
    path = _str(obj, "path", problems, where)
    if dialect == "sqlite" and not path:
        problems.append(f'{where}a SQLite connection needs a "path" (the database file)')
        return None, problems
    conn = Connection(
        name=name,
        dialect=dialect,
        host=_str(obj, "host", problems, where),
        port=port if dialect != "sqlite" else None,
        database=_str(obj, "database", problems, where),
        user=_str(obj, "user", problems, where),
        path=path,
        read_only=flags["read_only"],
        confirm_risky=flags["confirm_risky"],
        options=dict(options),
        source=source,
    )
    return conn, problems


def parse_list(raw: Any, *, source: str) -> tuple[list[Connection], list[str]]:
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [f"{source} settings: sql_client.connections must be a list"]
    out: list[Connection] = []
    problems: list[str] = []
    seen: set[str] = set()
    for i, obj in enumerate(raw):
        conn, more = parse(obj, source=source, where=f"{source} settings, entry {i + 1}: ")
        problems += more
        if conn is None:
            continue
        if conn.name in seen:
            problems.append(
                f"{source} settings: the name {conn.name!r} is used twice (the last one wins)"
            )
            out = [c for c in out if c.name != conn.name]
        seen.add(conn.name)
        out.append(conn)
    return out, problems


def merge(user: Sequence[Connection], project: Sequence[Connection]) -> list[Connection]:
    """User connections, each replaced by a project connection of the same name; then the
    project's other connections. Names compare exactly (case-sensitive)."""
    by_name = {c.name: c for c in project}
    out = [by_name.pop(c.name, c) for c in user]
    return out + [c for c in project if c.name in by_name]


# -- the files ---------------------------------------------------------------------------------
def user_config_dir(
    env: Mapping[str, str] | None = None, platform: str | None = None, home: Path | None = None
) -> Path:
    """The editor's user configuration folder — what it computes with ``platformdirs``
    (``user_config_dir("Untitled3000", roaming=True)``), or ``<U3K_HOME>/config``."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    home = Path.home() if home is None else home
    if env.get("U3K_HOME"):
        return Path(env["U3K_HOME"]) / "config"
    if platform == "win32":
        base = env.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    base = env.get("XDG_CONFIG_HOME", "").strip() or str(home / ".config")
    return Path(base) / APP_NAME


def user_settings_file(env: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    return user_config_dir(env, platform) / "settings.jsonc"


def project_file(root: Path) -> Path:
    return root / PROJECT_FILE


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None


@dataclass
class Layers:
    """What the files say: None = the file or the key is not there. ``*_raw``: the lists
    as written (unusable entries too); ``broken``: the layers whose file is not valid
    JSONC."""

    user: list[Connection] | None
    project: list[Connection] | None
    problems: list[str]
    user_raw: list[Any] | None = None
    project_raw: list[Any] | None = None
    broken: set[str] = field(default_factory=set)


def read_layers(user_file: Path, project: Path | None) -> Layers:
    """Read both files (in a worker thread: file I/O)."""
    problems: list[str] = []
    out: list[list[Connection] | None] = []
    raws: list[list[Any] | None] = []
    broken: set[str] = set()
    for path, keys, source in ((user_file, USER_PATH, "user"), (project, PROJECT_PATH, "project")):
        text = _read(path) if path is not None else None
        raw = None
        if text is not None:
            try:
                raw = jsonc.get(text, keys)
            except jsonc.JsoncError as e:
                problems.append(f"{path}: {e}")
                broken.add(source)
        raws.append(raw if isinstance(raw, list) else None)
        if raw is None:
            out.append(None)
            continue
        conns, more = parse_list(raw, source=source)
        problems += more
        out.append(conns)
    return Layers(out[0], out[1], problems, raws[0], raws[1], broken)


def effective(layers: Layers, from_editor: Any) -> list[Connection]:
    """The connections to offer: both files merged by name. ``from_editor`` (the value the
    editor's settings give, project over user) is the fallback when the user settings file
    could not be found where the editor keeps it."""
    if layers.user is None:
        fallback, _ = parse_list(from_editor, source="user")
        if layers.project is None:
            return fallback
        if fallback and {c.name for c in fallback} != {c.name for c in layers.project}:
            return merge(fallback, layers.project)
        return list(layers.project)
    return merge(layers.user, layers.project or [])


# -- writing (through the editor: ctx.settings.set / unset) -----------------------------------
def upsert(items: Sequence[Any], entry: Mapping[str, Any], name: str) -> list[Any]:
    """``items`` with the connection called ``name`` replaced by ``entry`` (in its place),
    or ``entry`` added at the end. Other entries — also ones the plugin cannot use — stay
    as they are."""
    out = list(items)
    for i, item in enumerate(out):
        if isinstance(item, Mapping) and item.get("name") == name:
            out[i] = dict(entry)
            return out
    return [*out, dict(entry)]


def remove(items: Sequence[Any], name: str) -> list[Any]:
    """``items`` without the connection called ``name``."""
    return [i for i in items if not (isinstance(i, Mapping) and i.get("name") == name)]


def plan_save(
    conn: Connection, *, layer: str, layers: Layers, original: Connection | None = None
) -> list[tuple[str, list[Any] | None]]:
    """The settings writes that save ``conn`` into ``layer`` (``"user"`` / ``"project"``):
    ``[(scope, the new list of sql_client.connections or None = unset)]`` — the target
    layer first; an ``original`` of the other layer is removed from it. ``ValueError`` when
    a file to change is not valid JSONC right now (the editor would refuse to write it)."""
    for scope in {layer, *([original.source] if original is not None else [])}:
        if scope in layers.broken:
            where = "user settings" if scope == "user" else "project's settings"
            raise ValueError(f"the {where} file is not valid JSONC — fix it first")
    items = (layers.user_raw if layer == "user" else layers.project_raw) or []
    old_name = original.name if original is not None and original.source == layer else conn.name
    writes: list[tuple[str, list[Any] | None]] = [
        (layer, upsert(items, conn.to_settings(), old_name))
    ]
    if original is not None and original.source != layer:
        other = (layers.user_raw if original.source == "user" else layers.project_raw) or []
        rest = remove(other, original.name)
        if rest != other:
            writes.append((original.source, rest or None))
    return writes


# -- secrets -----------------------------------------------------------------------------------
_SECRET_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-@")
MAX_SECRET_KEY = 128


def secret_key(name: str) -> str:
    """The key of a connection's password in the editor's secrets: the name as it is
    (case-sensitive) when it fits the key rules (ASCII letters, digits, ``_ . - @``); any
    other character — and ``:``, the escape — becomes ``:`` + 4 hex digits (UTF-16), so
    every name has its own key (``"Prod DB"`` → ``"Prod:0020DB"``); a key that would start
    with the escape gets a ``0`` first (keys start with a letter or digit)."""
    out: list[str] = []
    for i, ch in enumerate(name):
        if ch in _SECRET_OK and (i > 0 or ch.isalnum()):
            out.append(ch)
            continue
        data = ch.encode("utf-16-be")
        for j in range(0, len(data), 2):
            out.append(f":{int.from_bytes(data[j : j + 2], 'big'):04x}")
    key = "".join(out)
    if key.startswith(":"):  # keys start with a letter or digit; a raw ":" is never kept
        key = "0" + key
    if not key or len(key) > MAX_SECRET_KEY:
        raise ValueError(f"the connection name {name!r} is too long for a secret key")
    return key
