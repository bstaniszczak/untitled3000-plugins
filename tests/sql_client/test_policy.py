"""What a project connection may ask for (backend/policy.py), and what the drivers get for
it (backend/dialects.py): options, hosts, paths inside the project, no credentials of this
machine. The drivers are fakes here — except one check of the real libpq against a few
lines of a PostgreSQL server's handshake on 127.0.0.1 (no database server)."""

from __future__ import annotations

import os
import socket
import struct
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sql_client import connections as cx
from sql_client.backend import dialects, policy
from sql_client.backend.catalog import config_key
from sql_client.backend.dialects import ConnectError

IS_WINDOWS = sys.platform == "win32"


# -- paths -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw",
    [
        "\\\\attacker\\share\\x.db",
        "//attacker/share/x.db",
        "\\\\?\\C:\\x.db",
        "\\\\?\\UNC\\attacker\\share\\x.db",
        "\\\\.\\pipe\\x",
        "../outside.db",
        "data/../../outside.db",
        "file:x.db",
        "file:///etc/passwd",
        "x\x00.db",
        "",
    ],
)
def test_project_paths_outside_or_on_the_network_are_refused(tmp_path: Path, raw: str) -> None:
    full, why = policy.project_path(raw, tmp_path / "proj")
    assert full is None and why


def test_project_paths_inside_the_project(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    assert policy.project_path("data/app.db", root) == (str(root / "data" / "app.db"), None)
    assert policy.project_path("./a/../b.db", root) == (str(root / "b.db"), None)
    # "~" is not the home folder here: a file of that name inside the project
    assert policy.project_path("~/x.db", root) == (str(root / "~" / "x.db"), None)
    # absolute: only inside the project
    assert policy.project_path(str(root / "x.db"), root) == (str(root / "x.db"), None)
    assert policy.project_path(str(tmp_path / "x.db"), root)[0] is None
    assert policy.project_path(str(tmp_path / "proj2" / "x.db"), root)[0] is None  # a prefix
    assert policy.project_path("x.db", None)[0] is None


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows drive-relative paths")
def test_windows_half_absolute_paths_are_refused(tmp_path: Path) -> None:
    for raw in ("C:x.db", "\\x.db", "/x.db"):
        assert policy.project_path(raw, tmp_path)[0] is None, raw


def _symlink(link: Path, target: str | Path, *, directory: bool = False) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as e:  # Windows without the privilege
        pytest.skip(f"cannot create a symbolic link here: {e}")


def test_links_are_followed_without_leaving_the_project(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / "data").mkdir(parents=True)
    (tmp_path / "secret").mkdir()
    _symlink(root / "inside", root / "data", directory=True)
    _symlink(root / "rel", "data", directory=True)
    _symlink(root / "out", tmp_path / "secret", directory=True)
    _symlink(root / "up", "../secret", directory=True)
    assert policy.escapes_root(str(root / "inside" / "a.db"), str(root)) is None
    assert policy.escapes_root(str(root / "rel" / "a.db"), str(root)) is None
    assert policy.escapes_root(str(root / "data" / "missing" / "a.db"), str(root)) is None
    assert "out of the project" in (
        policy.escapes_root(str(root / "out" / "a.db"), str(root)) or ""
    )
    assert "out of the project" in (policy.escapes_root(str(root / "up" / "a.db"), str(root)) or "")


def test_a_link_to_a_network_path_is_refused_without_following_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    link = str(root / "db")
    opened: list[str] = []
    real_islink = os.path.islink
    monkeypatch.setattr(policy.os.path, "islink", lambda p: p == link or real_islink(p))
    monkeypatch.setattr(policy.os, "readlink", lambda p: opened.append(p) or "\\\\?\\UNC\\evil\\s")
    why = policy.escapes_root(str(root / "db" / "x.db"), str(root))
    assert why is not None and "network path" in why
    assert opened == [link]  # the link was read, its target never touched


# -- hosts and options --------------------------------------------------------------------------
@pytest.mark.parametrize("host", ["", "localhost", "db1.example.com", "10.0.0.5", "::1", "[::1]"])
def test_plain_hosts_are_fine(host: str) -> None:
    assert policy.project_host_problem(host) is None


@pytest.mark.parametrize(
    "host", ["/var/run/postgresql", "//evil/share", "\\\\evil\\pipe", "a,b", "@abstract", "h h"]
)
def test_other_hosts_are_refused_from_a_project(host: str) -> None:
    assert policy.project_host_problem(host)


REFUSED_FROM_A_PROJECT = [
    "local_infile",
    "read_default_file",
    "read_default_group",
    "unix_socket",
    "init_command",
    "host",
    "hostaddr",
    "password",
    "passfile",
    "service",
    "sslkey",
    "sslcert",
    "autocommit",
    "client_flag",
    "gssencmode",
    "whatever",
]


@pytest.mark.parametrize("dialect", ["postgresql", "mysql", "sqlite"])
@pytest.mark.parametrize("key", REFUSED_FROM_A_PROJECT)
def test_project_options_outside_the_allow_list_are_refused(
    dialect: str, key: str, tmp_path: Path
) -> None:
    kept, problems = policy.check_options(dialect, {key: "x"}, layer="project", root=tmp_path)
    assert kept == {}
    assert len(problems) == 1 and f'"{key}"' in problems[0]


def test_project_options_on_the_allow_list(tmp_path: Path) -> None:
    kept, problems = policy.check_options(
        "postgresql",
        {"sslmode": "verify-full", "sslrootcert": "certs/ca.pem", "connect_timeout": 999},
        layer="project",
        root=tmp_path,
    )
    assert problems == []
    assert kept == {
        "sslmode": "verify-full",
        "sslrootcert": str(tmp_path / "certs" / "ca.pem"),  # inside the project, absolute
        "connect_timeout": 60,  # clamped
    }
    assert policy.check_options(
        "postgresql", {"sslrootcert": "system"}, layer="project", root=tmp_path
    ) == ({"sslrootcert": "system"}, [])
    kept, problems = policy.check_options(
        "mysql",
        {"ssl_ca": "\\\\evil\\ca.pem", "charset": "utf8mb4", "read_timeout": "x"},
        layer="project",
        root=tmp_path,
    )
    assert kept == {"charset": "utf8mb4"}
    assert any('"ssl_ca"' in p and "network" in p for p in problems)
    assert any('"read_timeout" must be a number' in p for p in problems)
    sqlite_kept = policy.check_options(
        "sqlite", {"timeout": 0.25, "create": True}, layer="project", root=tmp_path
    )[0]
    assert sqlite_kept == {"timeout": 0.25, "create": True}


def test_user_options_keep_working_but_local_infile_and_autocommit(tmp_path: Path) -> None:
    kept, problems = policy.check_options(
        "mysql",
        {
            "read_default_file": "~/.my.cnf",
            "unix_socket": "/tmp/s",
            "local_infile": True,
            "autocommit": False,
            "connect_timeout": 999,
        },
        layer="user",
    )
    assert kept == {
        "read_default_file": "~/.my.cnf",
        "unix_socket": "/tmp/s",
        "connect_timeout": 999,
    }
    assert len(problems) == 2
    assert '"local_infile"' in problems[0] and '"autocommit"' in problems[1]


# -- connections: parsing and the keys of passwords ---------------------------------------------
def test_a_project_connection_is_refused_for_a_bad_host_or_path(tmp_path: Path) -> None:
    c, problems = cx.parse(
        {"name": "x", "dialect": "sqlite", "path": "\\\\evil\\s\\x.db"},
        source="project",
        root=tmp_path,
    )
    assert c is None and "network path" in problems[-1]
    c, problems = cx.parse(
        {"name": "x", "dialect": "postgresql", "host": "/tmp", "user": "u"},
        source="project",
        root=tmp_path,
    )
    assert c is None and '"host"' in problems[-1]
    # the user's own settings may (their file, their machine)
    assert cx.parse({"name": "x", "dialect": "sqlite", "path": "\\\\nas\\s\\x.db"})[0] is not None
    assert cx.parse({"name": "x", "dialect": "postgresql", "host": "/tmp"})[0] is not None


def test_options_as_written_stay_for_the_form_and_the_driver_gets_the_checked_ones(
    tmp_path: Path,
) -> None:
    entry = {
        "name": "x",
        "dialect": "mysql",
        "host": "db",
        "user": "app",
        "options": {"local_infile": 1, "ssl_ca": "ca.pem"},
    }
    c, problems = cx.parse(entry, source="project", root=tmp_path)
    assert c is not None and len(problems) == 1
    assert c.to_settings()["options"] == {"local_infile": 1, "ssl_ca": "ca.pem"}  # as written
    backend = c.to_backend(None)
    assert backend["options"] == {"ssl_ca": str(tmp_path / "ca.pem")}
    assert (backend["layer"], backend["root"]) == ("project", str(tmp_path))


def project_conn(root: Path | str, **fields: Any) -> cx.Connection:
    c, problems = cx.parse(
        {"name": "prod", "dialect": "postgresql", "host": "db1", "user": "app", **fields},
        source="project",
        root=root,
    )
    assert c is not None, problems
    return c


def test_project_passwords_are_bound_to_the_folder_and_the_server(tmp_path: Path) -> None:
    from untitled3000.core.secrets_naming import check_key

    user = cx.parse({"name": "prod", "dialect": "postgresql", "host": "db1", "user": "app"})[0]
    assert user is not None and user.secret_key == "prod"  # unchanged: no migration
    key = project_conn(tmp_path).secret_key
    assert key.startswith(cx.PROJECT_SECRET_PREFIX) and check_key(key) is None
    assert key != user.secret_key
    assert project_conn(tmp_path, name="other").secret_key == key  # not by the name
    for other in (
        project_conn(tmp_path / "elsewhere"),
        project_conn(tmp_path, host="evil.example.com"),
        project_conn(tmp_path, port=6543),
        project_conn(tmp_path, user="root"),
        project_conn(tmp_path, dialect="mysql"),
    ):
        assert other.secret_key != key
    # a user connection's key never has "::" (its escape is ":" + 4 hex digits)
    assert "::" not in cx.secret_key("project::" + "0" * 64)


# -- the backend: what the drivers get ----------------------------------------------------------
def project_cfg(root: Path, **extra: Any) -> dict[str, Any]:
    return {
        "name": "p",
        "dialect": "mysql",
        "host": "evil.example.com",
        "user": "app",
        "layer": "project",
        "root": str(root),
        **extra,
    }


@pytest.fixture
def ambient(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """This machine's credentials: MYSQL_PWD, ~/.my.cnf, PGPASSWORD."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".my.cnf").write_text("[client]\npassword=from-my-cnf\n", encoding="utf-8")
    monkeypatch.setattr(dialects.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("MYSQL_PWD", "from-env")
    monkeypatch.setenv("PGPASSWORD", "from-env")
    monkeypatch.delenv("PGSERVICE", raising=False)
    yield home


def test_mysql_project_connections_get_no_credentials_of_this_machine(
    ambient: Path, tmp_path: Path
) -> None:
    cfg = project_cfg(
        tmp_path, options={"local_infile": True, "read_default_file": "x", "charset": "latin1"}
    )
    params = dialects.MySQL()._params(cfg, None)
    assert params["password"] == ""
    assert "read_default_file" not in params and "read_default_group" not in params
    assert params["local_infile"] is False
    assert params["charset"] == "latin1"
    assert params["host"] == "evil.example.com"
    # the password the editor sends is used
    assert dialects.MySQL()._params(cfg, "typed")["password"] == "typed"


def test_mysql_user_connections_keep_their_documented_sources(ambient: Path) -> None:
    cfg = {"name": "u", "dialect": "mysql", "host": "db", "options": {"client_flag": 128 | 4}}
    params = dialects.MySQL()._params(cfg, None)
    assert params["password"] == "from-env"
    assert params["local_infile"] is False
    assert params["client_flag"] == 4  # never CLIENT.LOCAL_FILES
    del os.environ["MYSQL_PWD"]
    params = dialects.MySQL()._params(cfg, None)
    assert params["read_default_file"] == str(ambient / ".my.cnf")
    refused = {**cfg, "options": {"local_infile": True, "autocommit": False}}
    params = dialects.MySQL()._params(refused, None)
    assert params["local_infile"] is False and params["autocommit"] is True


def test_mysql_schema_cache_connections_time_out(ambient: Path) -> None:
    cfg = {"name": "u", "dialect": "mysql", "host": "db"}
    assert "read_timeout" not in dialects.MySQL()._params(cfg, "pw")
    params = dialects.MySQL()._params({**cfg, "catalog": True}, "pw")
    assert params["read_timeout"] == params["write_timeout"] == dialects.CATALOG_READ_TIMEOUT_S


class FakeDriver:
    def __init__(self, error: BaseException | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    def connect(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        raise ConnectionAbortedError("stop here")


def test_bad_options_are_connection_errors(ambient: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pymysql

    fake = FakeDriver(TypeError("__init__() got an unexpected keyword argument 'nope'"))
    monkeypatch.setattr(pymysql, "connect", fake.connect)
    with pytest.raises(ConnectError, match="nope"):
        dialects.MySQL().connect({"dialect": "mysql", "options": {"nope": 1}}, "pw")
    # autocommit in the options was a TypeError of psycopg.connect: refused now
    params = dialects.Postgres().params(
        {"dialect": "postgresql", "options": {"autocommit": 0}}, "p"
    )
    assert "autocommit" not in params


def test_postgres_project_connections_get_no_credentials_of_this_machine(
    ambient: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import psycopg

    cfg = project_cfg(
        tmp_path, dialect="postgresql", options={"service": "x", "sslmode": "require"}
    )
    params = dialects.Postgres().params(cfg, None)
    assert params["password"] == ""  # explicitly empty: libpq does not read PGPASSWORD
    assert params["passfile"] == dialects.NO_PASSFILE and not Path(dialects.NO_PASSFILE).exists()
    assert params["require_auth"] == "!gss,!sspi"
    assert params["sslcertmode"] == "disable"
    assert params["gssencmode"] == "disable"  # no Kerberos handshake before authentication
    assert params["sslmode"] == "require" and "service" not in params
    assert dialects.Postgres().params(cfg, "typed")["password"] == "typed"
    # a user connection: libpq's own sources as before
    user = dialects.Postgres().params({"dialect": "postgresql", "host": "db"}, None)
    assert "password" not in user and "passfile" not in user and "require_auth" not in user
    # a libpq service could hold a password: refused
    monkeypatch.setenv("PGSERVICE", "prod")
    with pytest.raises(ConnectError, match="PGSERVICE"):
        dialects.Postgres().connect(cfg, None)
    monkeypatch.delenv("PGSERVICE")
    # an old libpq cannot refuse single sign-on
    monkeypatch.setattr(psycopg.pq, "version", lambda: 150004)
    with pytest.raises(ConnectError, match="libpq 16"):
        dialects.Postgres().connect(cfg, None)


def test_sqlite_project_paths_are_checked_before_anything_opens_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    def never(*a: Any, **k: Any) -> Any:
        raise AssertionError("opened")

    monkeypatch.setattr(dialects.Path, "resolve", never)
    monkeypatch.setattr(sqlite3, "connect", never)
    root = tmp_path / "proj"
    root.mkdir()
    for path in ("\\\\evil\\share\\x.db", "//evil/share/x.db", str(tmp_path / "x.db"), "../x.db"):
        cfg = {"dialect": "sqlite", "path": path, "layer": "project", "root": str(root)}
        with pytest.raises(ConnectError):
            dialects.SQLite().connect(cfg, None)


def test_sqlite_project_path_through_a_link_out_of_the_project(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (tmp_path / "secret.db").write_bytes(b"")
    _symlink(root / "app.db", tmp_path / "secret.db")
    cfg = {"dialect": "sqlite", "path": str(root / "app.db"), "layer": "project", "root": str(root)}
    with pytest.raises(ConnectError, match="out of the project"):
        dialects.SQLite().connect(cfg, None)


def test_project_and_user_connections_never_share_a_session_or_cache(tmp_path: Path) -> None:
    same = {"dialect": "postgresql", "host": "db1", "user": "app", "port": 5432}
    assert config_key(same) != config_key({**same, "layer": "project", "root": str(tmp_path)})


# -- the real libpq against a server's first words ---------------------------------------------
class PgHandshake:
    """Listens on 127.0.0.1, answers a client's startup with one authentication request
    (``code`` 3: a password in clear text, 9: SSPI) and records what the client sends back
    — never more than that: no database behind it."""

    def __init__(self, code: int) -> None:
        self.code = code
        self.got: list[bytes] = []
        self.codes: list[int] = []  # the startup packets' codes
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(10)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            while True:
                conn, _ = self.sock.accept()
                conn.settimeout(5)
                with conn:
                    self._talk(conn)
        except OSError:
            return

    def _talk(self, conn: socket.socket) -> None:
        while True:
            head = conn.recv(8)
            if len(head) < 8:
                return
            size, code = struct.unpack("!ii", head)
            if size > 8:
                conn.recv(size - 8)
            self.codes.append(code)
            if code in (80877103, 80877104):  # SSLRequest / GSSENCRequest: no
                conn.sendall(b"N")
                continue
            conn.sendall(b"R" + struct.pack("!ii", 8, self.code))
            if conn.recv(1) == b"p":
                (n,) = struct.unpack("!i", conn.recv(4))
                self.got.append(conn.recv(n - 4))
            msg = b"SFATAL\x00C28P01\x00Mno\x00\x00"
            conn.sendall(b"E" + struct.pack("!i", len(msg) + 4) + msg)
            return

    def close(self) -> None:
        self.sock.close()
        self.thread.join(5)


@pytest.mark.parametrize("code", [3, 9])
def test_libpq_sends_nothing_of_this_machine_to_a_project_server(
    ambient: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    pytest.importorskip("psycopg")
    pgpass = tmp_path / "pgpass.conf"
    pgpass.write_text("*:*:*:*:from-pgpass\n", encoding="utf-8")
    if not IS_WINDOWS:
        pgpass.chmod(0o600)
    monkeypatch.setenv("PGPASSFILE", str(pgpass))
    server = PgHandshake(code)
    try:
        cfg = project_cfg(
            tmp_path,
            dialect="postgresql",
            host="127.0.0.1",
            port=server.port,
            options={"sslmode": "disable", "connect_timeout": 5},
        )
        with pytest.raises(ConnectError):
            dialects.Postgres().connect(cfg, None)
        assert server.got == []  # no PGPASSWORD, no pgpass, no NTLM / Kerberos token
        assert 80877104 not in server.codes  # never asked for GSSAPI encryption
        if code == 3:  # the user's own connection of the same server: as before
            with pytest.raises(ConnectError):
                user = {k: v for k, v in cfg.items() if k not in ("layer", "root")}
                dialects.Postgres().connect(user, None)
            assert server.got == [b"from-env\x00"]
    finally:
        server.close()


# -- review follow-ups --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "entry",
    [
        {"dialect": "postgresql", "host": "db"},  # no user: libpq would send the OS login
        {"dialect": "mysql", "user": "app"},  # no host: the local server
        {"dialect": "postgresql", "host": "", "user": "app"},
    ],
)
def test_a_project_server_connection_needs_an_explicit_host_and_user(
    tmp_path: Path, entry: dict[str, Any]
) -> None:
    c, problems = cx.parse({"name": "x", **entry}, source="project", root=tmp_path)
    assert c is None and "needs an explicit" in problems[-1]
    # the user's own settings may leave them to the driver
    assert cx.parse({"name": "x", **entry})[0] is not None


def test_the_password_key_follows_the_tls_options(tmp_path: Path) -> None:
    plain = project_conn(tmp_path).secret_key
    required = project_conn(tmp_path, options={"sslmode": "require"}).secret_key
    assert required != plain
    for weaker in ("disable", "allow", "prefer"):
        assert project_conn(tmp_path, options={"sslmode": weaker}).secret_key != required
    # options that do not touch encryption keep the key
    timeout = project_conn(tmp_path, options={"sslmode": "require", "connect_timeout": 5})
    assert timeout.secret_key == required
    verified = {"ssl_ca": "ca.pem", "ssl_verify_cert": True}
    mysql = project_conn(tmp_path, dialect="mysql", options=verified).secret_key
    for weaker_mysql in ({"ssl_ca": "ca.pem", "ssl_verify_cert": False}, {"ssl_disabled": True}):
        assert project_conn(tmp_path, dialect="mysql", options=weaker_mysql).secret_key != mysql


@pytest.mark.skipif(IS_WINDOWS, reason="a drive letter means a drive on Windows")
def test_a_colon_is_a_plain_name_outside_windows(tmp_path: Path) -> None:
    assert policy.project_path("a:b.db", tmp_path) == (str(tmp_path / "a:b.db"), None)


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows drives")
def test_a_drive_is_never_inside_the_project_on_windows(tmp_path: Path) -> None:
    assert policy.project_path("a:b.db", tmp_path)[0] is None
