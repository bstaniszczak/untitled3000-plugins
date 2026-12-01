"""Paths of the live backend → this machine's (pure).

The live backend runs where the project's Python is: on this machine, inside a WSL
distribution or in the project's Docker container, and reports paths as it sees them.
Its working folder is the project's folder (``root`` in its ``init``), so a path under it
maps to the same path under the editor's project root. Beyond that:

* a WSL project (``\\\\wsl.localhost\\<distro>\\…`` / ``\\\\wsl$\\<distro>\\…``): any absolute
  Linux path is reachable through the distribution's share (site-packages too);
* ``django_map.path_mappings`` (``{"/usr/local/lib/python3.12": "D:/py312-lib"}``): a
  container path prefix → a folder here (relative to the project root, or absolute);
* anything else inside a container has no copy here: None.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
from collections.abc import Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath

_WSL_PREFIXES = ("\\\\wsl$\\", "\\\\wsl.localhost\\")


def _is_posix(path: str) -> bool:
    return path.startswith("/")


def _norm_remote(path: str) -> str:
    if _is_posix(path):
        return posixpath.normpath(path)
    return ntpath.normcase(ntpath.normpath(path))


def wsl_share(local_root: Path | str) -> str | None:
    """``\\\\wsl.localhost\\Ubuntu`` for a project inside a WSL distribution, else None."""
    text = str(local_root)
    low = text.lower()
    for prefix in _WSL_PREFIXES:
        if low.startswith(prefix):
            rest = text[len(prefix) :]
            distro = rest.split("\\", 1)[0]
            return text[: len(prefix)] + distro if distro else None
    return None


class PathMap:
    def __init__(
        self,
        local_root: Path,
        remote_root: str | None,
        mappings: Mapping[str, str] | None = None,
    ) -> None:
        self.local_root = local_root
        self.remote_root = remote_root
        self.share = wsl_share(local_root)
        self.mappings: list[tuple[str, Path]] = []
        for prefix, target in (mappings or {}).items():
            if not isinstance(prefix, str) or not isinstance(target, str) or not prefix:
                continue
            t = Path(target).expanduser()
            self.mappings.append((prefix, t if t.is_absolute() else local_root / t))
        self.mappings.sort(key=lambda m: len(m[0]), reverse=True)
        # the same machine (a local project, or static mode): every path is ours
        self.identity = remote_root is None or _same_folder(remote_root, local_root)

    def to_local(self, remote: str | None) -> Path | None:
        """This machine's path of a backend path, None when there is none."""
        if not remote:
            return None
        if self.identity:
            return Path(remote)
        root = self.remote_root
        assert root is not None
        rel = _relative(remote, root)
        if rel is not None:
            return self.local_root.joinpath(*rel) if rel else self.local_root
        for prefix, target in self.mappings:
            rel = _relative(remote, prefix)
            if rel is not None:
                return target.joinpath(*rel) if rel else target
        if self.share is not None and _is_posix(remote):
            return Path(self.share + posixpath.normpath(remote).replace("/", "\\"))
        return None

    def relative(self, local: Path) -> str | None:
        """A local file's path relative to the project root, ``/``-separated (what the
        backend joins with its own root); None outside the project."""
        try:
            rel = Path(os.path.normpath(local)).relative_to(Path(os.path.normpath(self.local_root)))
        except ValueError:
            try:
                rel = local.resolve().relative_to(self.local_root.resolve())
            except (ValueError, OSError):
                return None
        return rel.as_posix()


def _same_folder(remote: str, local: Path) -> bool:
    """The backend's folder is this machine's project folder (it runs here): the same
    path, or the same folder under another spelling (a symlink, a drive letter's case)."""
    if os.path.normcase(os.path.normpath(remote)) == os.path.normcase(os.path.normpath(local)):
        return True
    if _is_posix(remote) and os.name == "nt":
        return False  # a Linux path seen from Windows: WSL or a container
    try:
        return os.path.samefile(remote, local)
    except OSError:
        return False


def _relative(path: str, base: str) -> tuple[str, ...] | None:
    """The parts of ``path`` below ``base`` (both of the backend's kind), None when it is
    not below it; ``()`` for ``base`` itself."""
    if _is_posix(path) != _is_posix(base):
        return None
    p, b = _norm_remote(path), _norm_remote(base)
    pure = PurePosixPath if _is_posix(path) else PureWindowsPath
    if p == b:
        return ()
    sep = "/" if _is_posix(path) else "\\"
    if not p.startswith(b.rstrip(sep) + sep):
        return None
    original = pure(posixpath.normpath(path) if _is_posix(path) else ntpath.normpath(path))
    return original.parts[len(pure(b).parts) :]
