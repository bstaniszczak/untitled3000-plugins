"""Where exports and screenshots go: the formats, the default file next to the script, the
path the user typed, a screenshot's PNG from the page. Pure (no editor API)."""

from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path

FORMATS: dict[str, str] = {
    "step": ".step",
    "stl": ".stl",
    "3mf": ".3mf",
    "brep": ".brep",
    "gltf": ".glb",
    "svg": ".svg",
    "dxf": ".dxf",
}
"""Export formats (the backend's ``export``) and their file suffix."""
SUFFIXES = {".stp": "step", ".gltf": "gltf", **{v: k for k, v in FORMATS.items()}}
FORMAT_LABELS: dict[str, str] = {
    "step": "STEP (exact B-rep)",
    "stl": "STL (mesh)",
    "3mf": "3MF (mesh, for printing)",
    "brep": "BREP (OpenCascade)",
    "gltf": "glTF binary (.glb)",
    "svg": "SVG (2D projection)",
    "dxf": "DXF (2D section)",
}
PNG_PREFIX = "data:image/png;base64,"


def safe_stem(name: str, fallback: str = "model") -> str:
    """``name`` as a safe part of a file name."""
    out = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name).strip("._")
    return out or fallback


def default_folder(script: Path | None, root: Path | None) -> Path:
    """Next to the script, else the project's folder, else the home folder."""
    if script is not None:
        return script.parent
    return root if root is not None else Path.home()


def default_path(
    script: Path | None, root: Path | None, fmt: str, names: list[str] | None = None
) -> Path:
    """``<script stem>.<suffix>``, or ``<script stem>-<object>.<suffix>`` for one object."""
    stem = safe_stem(script.stem if script is not None else "model")
    if names and len(names) == 1:
        stem = f"{stem}-{safe_stem(names[0])}"
    suffix = FORMATS.get(fmt, ".step") if fmt != "png" else ".png"
    return default_folder(script, root) / f"{stem}{suffix}"


def format_of(path: str, fallback: str = "step") -> str:
    """The format a file name asks for by its suffix (``.stp`` → step)."""
    return SUFFIXES.get(Path(path).suffix.lower(), fallback)


def resolve_path(text: str, folder: Path, fmt: str | None = None) -> Path:
    """The file the user typed: ``~`` expanded, a relative name taken from ``folder``,
    ``..`` resolved by the name alone, the format's suffix added when the name has none."""
    path = Path(text.strip()).expanduser()
    if not path.is_absolute():
        path = folder / path
    path = Path(os.path.normpath(path))
    if fmt is not None and not path.suffix:
        path = path.with_suffix(FORMATS.get(fmt, ".png") if fmt != "png" else ".png")
    return path


def png_bytes(data_url: object) -> bytes:
    """The PNG of a ``data:image/png;base64,…`` URL (``ValueError`` otherwise)."""
    if not isinstance(data_url, str) or not data_url.startswith(PNG_PREFIX):
        raise ValueError("not a PNG data URL")
    try:
        data = base64.b64decode(data_url[len(PNG_PREFIX) :], validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"bad PNG data: {e}") from None
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG image")
    return data


def write_file(path: Path, data: bytes) -> Path:
    """Write ``data`` (creating the folder); returns ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
