"""Connections: ``sql_client.connections`` in the user settings and in a project's
``.untitled/project.json`` (``"settings"``) — each layer as ``ctx.settings.inspect`` gives
it, since the form saves into one of them — the writes that save a connection (done by the
editor, ``ctx.settings.set``) and the key of a connection's password in the editor's
secrets. Standard library only — this runs inside the editor.

A project's connections come from a file anyone who can commit to the repository wrote, so
they get less than the user's own (:mod:`backend.policy`): they are used only in a trusted
folder, never replace a user connection of the same name, keep only harmless driver options,
name a plain host and keep their SQLite file inside the project, and their passwords are
kept apart — under a key bound to the project folder and the server, never the user's key of
the same name.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .backend import policy

PLUGIN = "sql_client"
KEY = "connections"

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
    (where it was read from); ``root``: a project connection's project folder."""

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
    root: str = ""

    @property
    def needs_password(self) -> bool:
        return self.dialect != "sqlite"

    @property
    def from_project(self) -> bool:
        return self.source == policy.PROJECT

    @property
    def secret_key(self) -> str:
        """The key of the password: the name for a user connection; for a project
        connection one bound to the project folder and the server
        (:func:`project_secret_key`)."""
        return project_secret_key(self) if self.from_project else secret_key(self.name)

    @property
    def driver_options(self) -> dict[str, Any]:
        """The ``options`` the driver gets: without the ones refused for this connection's
        layer (:func:`backend.policy.check_options` — the problems were reported when it was
        read); a project's paths absolute, its numbers in range."""
        return policy.check_options(
            self.dialect, self.options, layer=self.source, root=self.root or None
        )[0]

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
        """What the backend connects with: a user connection's relative SQLite path resolved
        against the active project's folder; a project connection says so (``"layer"``,
        ``"root"``: the backend applies the project rules again) and its SQLite path is the
        one checked when it was read."""
        out = self.to_settings()
        out["read_only"] = self.read_only
        out.pop("options", None)
        if self.driver_options:
            out["options"] = self.driver_options
        if self.from_project:
            out["layer"], out["root"] = policy.PROJECT, self.root
            if self.dialect == "sqlite" and self.path != ":memory:":
                out["path"] = policy.project_path(self.path, self.root)[0] or ""
            return out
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
    obj: Any, *, source: str = "user", where: str = "", root: Path | str | None = None
) -> tuple[Connection | None, list[str]]:
    """A settings entry → a :class:`Connection` (None when unusable) and the problems.
    ``source`` ``"project"`` (``root``: the project folder) applies the project rules: only
    harmless options, a plain host, a SQLite file inside the project."""
    problems: list[str] = []
    project = source == policy.PROJECT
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
    refused = policy.check_options(
        dialect, options, layer=source, root=str(root) if root is not None else None
    )[1]
    problems += [f"{where}{p}" for p in refused]
    path = _str(obj, "path", problems, where)
    if dialect == "sqlite" and not path:
        problems.append(f'{where}a SQLite connection needs a "path" (the database file)')
        return None, problems
    host = _str(obj, "host", problems, where)
    user = _str(obj, "user", problems, where)
    if project and dialect != "sqlite":
        # explicit, so the driver never fills in this machine's login name or the local
        # server (a socket where the OS identity signs in)
        for key, value in (("host", host), ("user", user)):
            if not value:
                return None, [
                    *problems,
                    f'{where}a project connection needs an explicit "{key}"; the connection '
                    "is not used",
                ]
        why = policy.project_host_problem(host)
        if why is not None:
            return None, [*problems, f"{where}{why}; the connection is not used"]
    if project and dialect == "sqlite" and path != ":memory:":
        why = policy.project_path(path, root)[1]
        if why is not None:
            return None, [*problems, f'{where}"path": {why}; the connection is not used']
    conn = Connection(
        name=name,
        dialect=dialect,
        host=host,
        port=port if dialect != "sqlite" else None,
        database=_str(obj, "database", problems, where),
        user=user,
        path=path,
        read_only=flags["read_only"],
        confirm_risky=flags["confirm_risky"],
        options=dict(options),
        source=source,
        root=str(root) if project and root is not None else "",
    )
    return conn, problems


def parse_list(
    raw: Any, *, source: str, root: Path | str | None = None
) -> tuple[list[Connection], list[str]]:
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [f"{source} settings: sql_client.connections must be a list"]
    out: list[Connection] = []
    problems: list[str] = []
    seen: set[str] = set()
    for i, obj in enumerate(raw):
        conn, more = parse(
            obj, source=source, where=f"{source} settings, entry {i + 1}: ", root=root
        )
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


def merge(
    user: Sequence[Connection], project: Sequence[Connection]
) -> tuple[list[Connection], list[str]]:
    """The user's connections, then the project's — except a project connection with the
    name of a user connection (compared ignoring case): it is not used, never in place of
    the user's (a project could otherwise borrow a name the user's password, default and
    open tabs go by). Returns the connections and a problem for each one left out."""
    taken = {c.name.casefold() for c in user}
    out = list(user)
    problems: list[str] = []
    for c in project:
        if c.name.casefold() in taken:
            problems.append(
                f"project settings: the connection {c.name!r} is not used — one of your own "
                "connections (user settings) has that name; rename it in .untitled/project.json"
            )
            continue
        out.append(c)
    return out, problems


# -- the layers (ctx.settings.inspect) ---------------------------------------------------------
@dataclass
class Layers:
    """What the user settings file and the project's ``project.json`` say, each on its own
    (``ctx.settings.inspect``): the connections (None: the layer does not set the key), the
    lists as written (unusable entries too), and the problems found."""

    user: list[Connection] | None
    project: list[Connection] | None
    problems: list[str]
    user_raw: list[Any] | None = None
    project_raw: list[Any] | None = None
    project_problems: list[str] = field(default_factory=list)
    """The part of :attr:`problems` about the project's file."""


def layers_of(
    user: Any,
    project: Any,
    *,
    has_user: bool = True,
    has_project: bool = True,
    root: Path | str | None = None,
) -> Layers:
    """:class:`Layers` from the two layers' own values (``SettingLayers.user`` /
    ``.project``); ``root``: the project folder (a project connection's paths and the key of
    its password)."""
    problems: list[str] = []
    project_problems: list[str] = []
    conns: list[list[Connection] | None] = []
    raws: list[list[Any] | None] = []
    for raw, has, source in ((user, has_user, "user"), (project, has_project, "project")):
        if not has or raw is None:
            conns.append(None)
            raws.append(None)
            continue
        parsed, more = parse_list(raw, source=source, root=root if source == "project" else None)
        problems += more
        if source == "project":
            project_problems += more
        conns.append(parsed)
        raws.append(raw if isinstance(raw, list) else None)
    return Layers(conns[0], conns[1], problems, raws[0], raws[1], project_problems)


UNTRUSTED = (
    "project settings: this folder is not trusted, so the SQL connections of its "
    ".untitled/project.json are not used — run Project: Trust This Folder if you trust "
    "whoever wrote them"
)


def effective(layers: Layers, *, trusted: bool) -> tuple[list[Connection], list[str]]:
    """The connections to offer — the user's, then the project's when the folder is
    ``trusted`` and none has a user connection's name (:func:`merge`) — and the problems
    of the project's part (the folder is not trusted, a name is taken). A project layer
    read without its folder (``root``) is never used: nothing could be checked against it."""
    if not layers.project:
        return list(layers.user or []), []
    if not trusted or any(not c.root for c in layers.project):
        return list(layers.user or []), [UNTRUSTED]
    return merge(layers.user or [], layers.project)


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
    layer first; an ``original`` of the other layer is removed from it."""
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
PROJECT_SECRET_PREFIX = "project::"
"""The keys of project connections' passwords: ``"project::"`` + 64 hex digits. A user
connection's key never contains ``"::"`` (its escape is ``":"`` + 4 hex digits), so the two
kinds never meet."""


def _norm_root(root: str) -> str:
    return os.path.normcase(os.path.normpath(root)) if root else ""


def project_secret_key(conn: Connection) -> str:
    """The key of a project connection's password: a hash of the project folder, the
    dialect, the host, the port, the user, the SQLite file and the TLS options
    (:data:`backend.policy.TLS_OPTIONS`) — not the name. A project file that points a
    connection at another server, or weakens its encryption (``sslmode`` ``disable``,
    ``ssl_disabled`` …, also by removing a TLS option), gets another key (an empty one: the
    user is asked again), and a password typed for one folder never serves another."""
    tls = sorted((k, v) for k, v in conn.driver_options.items() if k in policy.TLS_OPTIONS)
    data = json.dumps(
        [
            _norm_root(conn.root),
            conn.dialect,
            conn.host.strip().lower(),
            conn.port,
            conn.user,
            conn.path if conn.dialect == "sqlite" else "",
            tls,
        ],
        ensure_ascii=True,
        default=str,
    )
    return PROJECT_SECRET_PREFIX + hashlib.sha256(data.encode("utf-8")).hexdigest()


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
