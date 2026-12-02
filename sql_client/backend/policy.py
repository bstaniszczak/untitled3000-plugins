"""What a connection may ask for, by where it comes from — the user's own settings or a
project's ``.untitled/project.json``, a file anyone who can commit to the repository wrote.

* **Options**: a project connection keeps only harmless driver options (TLS settings, the
  character set, timeouts — :data:`PROJECT_OPTIONS`); everything else (``local_infile``,
  ``read_default_file``, ``init_command``, ``unix_socket``, ``host``, ``hostaddr``,
  ``password``, ``passfile``, ``service``, ``sslkey`` …) is dropped with a problem naming the
  key. From any layer ``local_infile`` (a MySQL server could read the files of this
  machine) and ``autocommit`` (the plugin's own; a second one was a ``TypeError``) are
  refused.
* **Hosts**: a project connection names a host name or an address — not a socket path, a
  list of hosts or anything else a driver would read in its own way.
* **Files** (a SQLite database, a CA certificate): a project's paths stay inside the project
  folder. Checked on the text first (:func:`project_path`: no network path, no drive or
  folder outside the project, no ``..`` out of it) — before anything touches the file
  system, so a ``\\\\server\\share`` path never reaches the network — then, in the backend,
  link by link (:func:`escapes_root`: no symbolic link or junction leads out of the
  project).

Standard library only, and Python 3.10: the editor side (``connections.py``) and the backend
(``dialects.py``) both use it.
"""

from __future__ import annotations

import ntpath
import os
import re
from collections.abc import Mapping
from typing import Any

PROJECT = "project"
USER = "user"

REFUSED_EVERYWHERE = {
    "local_infile": "a MySQL server could read any file of this computer with it",
    "autocommit": "the plugin sets it itself",
}
"""Options no connection may set (the key → why)."""

PROJECT_OPTIONS: dict[str, frozenset[str]] = {
    "postgresql": frozenset(
        {
            "sslmode",
            "sslrootcert",
            "sslcrl",
            "sslcrldir",
            "sslsni",
            "ssl_min_protocol_version",
            "ssl_max_protocol_version",
            "connect_timeout",
            "application_name",
            "client_encoding",
            "keepalives",
            "keepalives_idle",
            "keepalives_interval",
            "keepalives_count",
            "tcp_user_timeout",
            "target_session_attrs",
        }
    ),
    "mysql": frozenset(
        {
            "charset",
            "collation",
            "connect_timeout",
            "read_timeout",
            "write_timeout",
            "ssl_ca",
            "ssl_verify_cert",
            "ssl_verify_identity",
            "ssl_disabled",
        }
    ),
    "sqlite": frozenset({"create", "timeout"}),
}
"""The driver options a project connection may set, per dialect."""

PATH_OPTIONS = frozenset({"sslrootcert", "sslcrl", "sslcrldir", "ssl_ca"})
TLS_OPTIONS = frozenset(
    {
        "sslmode",
        "sslrootcert",
        "sslcrl",
        "sslcrldir",
        "sslsni",
        "ssl_min_protocol_version",
        "ssl_max_protocol_version",
        "ssl_ca",
        "ssl_verify_cert",
        "ssl_verify_identity",
        "ssl_disabled",
    }
)
"""Options that decide how (and whether) the connection is encrypted: part of the key of a
project connection's password, so a project file that weakens them gets a new key."""
IS_WINDOWS = os.name == "nt"
"""Options that name a file or folder (a project's must lie inside the project)."""

CLAMPED: dict[str, tuple[int, int]] = {
    "connect_timeout": (1, 60),
    "read_timeout": (1, 3600),
    "write_timeout": (1, 3600),
    "timeout": (0, 60),
    "keepalives_idle": (1, 3600),
    "keepalives_interval": (1, 3600),
    "keepalives_count": (1, 100),
    "tcp_user_timeout": (0, 3_600_000),
}
"""Number options of a project connection and their range (a value outside is moved in)."""
FRACTIONS = frozenset({"timeout"})
"""Number options that keep a fraction (the others become whole numbers)."""

_HOST = re.compile(
    r"^(?:[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?"  # a name or an IPv4 address
    r"|\[?[0-9A-Fa-f:.]+(?:%[\w.-]+)?\]?)$"  # an IPv6 address (with a zone)
)


def project_host_problem(host: str) -> str | None:
    """None when ``host`` is a plain host name or IP address (empty: the driver's local
    default), else why a project connection may not use it."""
    if not host or _HOST.match(host):
        return None
    return (
        f'"host" {host!r} is not a host name or address (a project connection cannot name a '
        "socket path, several hosts or a network path)"
    )


# -- paths -------------------------------------------------------------------------------------
def _is_network(text: str) -> bool:
    """A UNC path, a ``\\\\?\\`` / ``\\\\.\\`` device path, ``//server/share``."""
    t = text.replace("/", "\\")
    return t.startswith("\\\\")


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _inside(path: str, root: str) -> bool:
    p, r = _norm(path), _norm(root)
    if p == r:
        return True
    return p.startswith(r if r.endswith(os.sep) else r + os.sep)


def project_path(raw: str, root: str | os.PathLike[str] | None) -> tuple[str | None, str | None]:
    """``(absolute path, None)`` for a file a project names (``raw``: relative to the project
    folder ``root``, or absolute inside it), else ``(None, why)``. Reads only the text —
    nothing touches the file system or the network. ``~`` is not expanded (it would leave the
    project)."""
    text = str(raw)
    if root is None:
        return None, "a project path needs the project folder"
    root_s = os.fspath(root)
    outside = f"{text!r} is outside the project folder"
    if not text.strip():
        return None, "the path is empty"
    if "\x00" in text:
        return None, "the path contains a NUL character"
    if _is_network(text):
        return None, f"{text!r} is a network path (only files inside the project are allowed)"
    if "://" in text or text.lower().startswith("file:"):
        return None, f"{text!r} is a URI, not a file inside the project"
    # a drive only on Windows ("a:b.db" is a plain relative name elsewhere)
    drive = ntpath.splitdrive(text)[0] if IS_WINDOWS else ""
    if drive or text.startswith(("/", "\\")):
        # absolute — or only half so ("C:x", a leading backslash on Windows; a leading
        # backslash elsewhere): never inside the project then
        if not os.path.isabs(text):
            return None, outside
        full = os.path.normpath(text)
    else:
        full = os.path.normpath(os.path.join(root_s, text))
    if not _inside(full, root_s):
        return None, outside
    return full, None


def escapes_root(path: str, root: str, *, max_links: int = 40) -> str | None:
    """Follow ``path`` (absolute, inside ``root`` by its text — :func:`project_path`) one
    part at a time without opening anything: None when it stays inside ``root``, else why
    not — a symbolic link or junction that leads out of the project, to a network path, or
    a loop. Only ``lstat`` / ``readlink`` of the parts that exist, inside the project."""
    root_n = os.path.normpath(root)
    try:
        rel = os.path.relpath(os.path.normpath(path), root_n)
    except ValueError:
        return f"{path!r} is outside the project folder"
    parts = [] if rel == os.curdir else rel.split(os.sep)
    current = root_n
    links = 0
    while parts:
        part = parts.pop(0)
        if part in ("", os.curdir):
            continue
        if part == os.pardir:
            current = os.path.dirname(current)
            if not _inside(current, root_n):
                return f"{path!r} leads out of the project folder"
            continue
        nxt = os.path.join(current, part)
        is_link = os.path.islink(nxt) or _is_junction(nxt)
        if not is_link:
            current = nxt
            continue
        links += 1
        if links > max_links:
            return f"{path!r}: too many links"
        try:
            target = os.readlink(nxt)
        except OSError as e:
            return f"{path!r}: cannot read the link {nxt!r} ({e.strerror or e})"
        target = _strip_device_prefix(target)
        if _is_network(target):
            return f"{path!r}: the link {nxt!r} points to a network path"
        if os.path.isabs(target) or (IS_WINDOWS and ntpath.splitdrive(target)[0]):
            if not _inside(target, root_n):
                return f"{path!r}: the link {nxt!r} leads out of the project folder"
            rest = os.path.relpath(os.path.normpath(target), root_n)
            current = root_n
            parts = ([] if rest == os.curdir else rest.split(os.sep)) + parts
        else:
            parts = os.path.normpath(target).split(os.sep) + parts
    return None


def _is_junction(path: str) -> bool:
    fn = getattr(os.path, "isjunction", None)  # Python 3.12+
    return bool(fn(path)) if fn is not None else False


def _strip_device_prefix(target: str) -> str:
    r"""``\\?\C:\x`` → ``C:\x``; ``\\?\UNC\server\share`` → ``\\server\share`` (what
    ``readlink`` returns on Windows)."""
    if target.startswith("\\\\?\\UNC\\"):
        return "\\\\" + target[len("\\\\?\\UNC\\") :]
    if target.startswith("\\\\?\\") and ntpath.splitdrive(target[4:])[0]:
        return target[4:]
    return target


# -- options -----------------------------------------------------------------------------------
def check_options(
    dialect: str,
    options: Mapping[str, Any] | None,
    *,
    layer: str,
    root: str | os.PathLike[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """The options a connection of ``layer`` (``"user"`` / ``"project"``) may use, and a
    problem for each one dropped. A project's path options become absolute paths inside the
    project; its number options are moved into :data:`CLAMPED`."""
    out: dict[str, Any] = {}
    problems: list[str] = []
    for key, value in dict(options or {}).items():
        k = str(key)
        if k in REFUSED_EVERYWHERE:
            problems.append(f'the option "{k}" is not allowed ({REFUSED_EVERYWHERE[k]})')
            continue
        if layer != PROJECT:
            out[k] = value
            continue
        allowed = PROJECT_OPTIONS.get(dialect, frozenset())
        if k not in allowed:
            problems.append(
                f'the option "{k}" is not allowed in a project connection (allowed: '
                f"{', '.join(sorted(allowed)) or 'none'}); put the connection in your user "
                "settings to use it"
            )
            continue
        if k in PATH_OPTIONS and not (k == "sslrootcert" and value == "system"):
            full, why = project_path(str(value), root)
            if full is None:
                problems.append(f'the option "{k}": {why}')
                continue
            value = full
        elif k in CLAMPED:
            lo, hi = CLAMPED[k]
            try:
                number = float(value)
                if number != number:  # NaN
                    raise ValueError
            except (TypeError, ValueError):
                problems.append(f'the option "{k}" must be a number')
                continue
            number = min(max(number, lo), hi)
            value = number if k in FRACTIONS else int(number)
        out[k] = value
    return out, problems
