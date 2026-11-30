"""The CAD backend against a real OCP with CadQuery or build123d. These tests run with a
CAD environment's Python (3.11 to 3.14: cadquery, or build123d, plus pytest and jedi), not
with the repository's dev environment, which has no OCP:

    <cad-venv>/python -m pytest tests/ocp_cad_preview/real

CI: the jobs "CAD backend (cadquery)" / "CAD backend (build123d)". Without OCP they are
not collected at all."""

from __future__ import annotations

import importlib.util
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

if importlib.util.find_spec("OCP") is None:
    collect_ignore_glob = ["test_*.py"]

from ocp_cad_preview.backend.server import Handlers, setup

from ..fakes import FakeServer


def needs(library: str) -> None:
    if importlib.util.find_spec(library) is None:
        pytest.skip(f"{library} is not installed in this environment")


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def handlers(server: FakeServer) -> Iterator[Handlers]:
    yield setup(server)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    return root


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def run(
    handlers: Handlers, script: Path, text: str | None = None, **settings: Any
) -> dict[str, Any]:
    if text is None:
        text = script.read_text(encoding="utf-8")
    else:
        text = textwrap.dedent(text)
        script.write_text(text, encoding="utf-8")
    return handlers.run(
        {"file": str(script), "text": text, "root": str(script.parent), "settings": settings}
    )


def objects_by_name(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {o["name"]: o for o in result["objects"]}
