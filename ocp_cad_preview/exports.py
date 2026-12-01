"""Where exports and screenshots go: the formats and the save dialog's filters, the default
file next to the script (or in the folder used last), the format a chosen file asks for, a
screenshot's PNG from the page. Pure (no editor API)."""

from __future__ import annotations

import os
import re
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
#: the save dialog's filters: one pattern each, so a name typed without a suffix gets the
#: chosen filter's (``.gltf``, the text form of glTF, has its own)
FILTERS: list[tuple[str, str, str]] = [
    *((fmt, FORMAT_LABELS[fmt], f"*{suffix}") for fmt, suffix in FORMATS.items()),
    ("gltf", "glTF text (.gltf)", "*.gltf"),
]
PNG_FILTERS = [("PNG image", "*.png")]
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_BLOB = re.compile(r"^screenshot-(\d+)\.png$")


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
    script: Path | None,
    root: Path | None,
    fmt: str,
    names: list[str] | None = None,
    folder: str | None = None,
) -> Path:
    """``<script stem>.<suffix>``, or ``<script stem>-<object>.<suffix>`` for one object —
    in ``folder`` (the one used last) when given, else next to the script."""
    stem = safe_stem(script.stem if script is not None else "model")
    if names and len(names) == 1:
        stem = f"{stem}-{safe_stem(names[0])}"
    suffix = FORMATS.get(fmt, ".step") if fmt != "png" else ".png"
    base = Path(folder) if folder and Path(folder).is_absolute() else default_folder(script, root)
    return base / f"{stem}{suffix}"


def export_filters(first: str = "step") -> list[tuple[str, str]]:
    """The export dialog's ``(label, pattern)`` filters, ``first`` (the format used last)
    first — the dialog selects it."""
    rows = sorted(FILTERS, key=lambda f: (f[0] != first, FILTERS.index(f)))
    return [(label, pattern) for _fmt, label, pattern in rows]


def format_of(path: str | Path, fallback: str = "step") -> str:
    """The format a file name asks for by its suffix (``.stp`` → step)."""
    return SUFFIXES.get(Path(path).suffix.lower(), fallback)


def with_suffix(path: Path, fmt: str) -> Path:
    """``path`` with the format's suffix when it has none of a known format."""
    if path.suffix.lower() in SUFFIXES or (fmt == "png" and path.suffix.lower() == ".png"):
        return path
    return Path(os.fspath(path) + (FORMATS.get(fmt, ".step") if fmt != "png" else ".png"))


def screenshot_name(sid: int) -> str:
    """The name the page sends a screenshot under (``u3k.postBlob``)."""
    return f"screenshot-{sid}.png"


def screenshot_id(name: str) -> int | None:
    m = _BLOB.match(name)
    return int(m.group(1)) if m else None


def check_png(data: bytes) -> bytes:
    """``data`` when it is a PNG image (``ValueError`` otherwise)."""
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG image")
    return data


def write_file(path: Path, data: bytes) -> Path:
    """Write ``data`` (creating the folder); returns ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
