"""Backend paths → this machine's: the same machine, WSL, Docker with and without
``django_map.path_mappings``."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from django_map.paths import PathMap, wsl_share

windows = pytest.mark.skipif(os.name != "nt", reason="Windows paths")


def test_same_machine_is_identity(tmp_path: Path) -> None:
    m = PathMap(tmp_path, str(tmp_path))
    assert m.identity
    outside = tmp_path.parent / "site-packages" / "django" / "x.py"
    assert m.to_local(str(outside)) == outside
    assert m.to_local(None) is None and m.to_local("") is None
    assert PathMap(tmp_path, None).identity  # static mode: our own paths


def test_relative(tmp_path: Path) -> None:
    m = PathMap(tmp_path, str(tmp_path))
    assert m.relative(tmp_path / "blog" / "views.py") == "blog/views.py"
    assert m.relative(tmp_path.parent / "x.py") is None


def test_docker_project_folder_and_mappings(tmp_path: Path) -> None:
    m = PathMap(tmp_path, "/app", {"/usr/local/lib/python3.12": "vendor/py", "": "x", "/b": 3})  # type: ignore[dict-item]
    assert not m.identity
    assert m.to_local("/app/blog/views.py") == tmp_path / "blog" / "views.py"
    assert m.to_local("/app") == tmp_path
    assert m.to_local("/application/x.py") is None  # not below /app
    assert m.to_local("/usr/local/lib/python3.12/site-packages/django/a.py") == (
        tmp_path / "vendor" / "py" / "site-packages" / "django" / "a.py"
    )
    assert m.to_local("/usr/lib/other.py") is None
    assert m.to_local("/app/../etc/passwd") is None


@windows
def test_wsl_project() -> None:
    root = Path(r"\\wsl.localhost\Ubuntu\home\me\site")
    assert wsl_share(root) == r"\\wsl.localhost\Ubuntu"
    assert wsl_share(Path(r"\\wsl$\Debian\x")) == r"\\wsl$\Debian"
    assert wsl_share(Path(r"C:\x")) is None
    m = PathMap(root, "/home/me/site")
    assert not m.identity
    assert m.to_local("/home/me/site/blog/views.py") == root / "blog" / "views.py"
    assert m.to_local("/home/me/.venv/lib/python3.12/site-packages/django/urls.py") == Path(
        r"\\wsl.localhost\Ubuntu\home\me\.venv\lib\python3.12\site-packages\django\urls.py"
    )


@windows
def test_windows_backend_paths_ignore_case(tmp_path: Path) -> None:
    m = PathMap(Path(r"C:\Work\Site"), r"c:\work\site")
    assert m.identity
