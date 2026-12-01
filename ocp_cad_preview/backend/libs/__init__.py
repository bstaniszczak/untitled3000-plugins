"""What CAD library an object belongs to, by duck typing (no import of OCP or the
libraries here); the library-specific parts are ``libs.cadquery`` / ``libs.build123d``."""

from __future__ import annotations

import types
from typing import Any

LIBRARIES = ("cadquery", "build123d")
# CAD containers without a ``wrapped`` OCP object
_CONTAINERS = {
    "cadquery": {"Workplane", "Assembly", "Sketch"},
    "build123d": {"ShapeList", "BuildPart", "BuildSketch", "BuildLine", "GroupBy"},
}


def _root(t: type) -> str:
    return (getattr(t, "__module__", "") or "").split(".")[0]


def library_of(value: Any) -> str | None:
    """``cadquery`` / ``build123d`` for a value of (or a module / class / function from)
    one of the libraries, else None."""
    if isinstance(value, types.ModuleType):
        root = value.__name__.split(".")[0]
    elif isinstance(value, (type, types.FunctionType, types.BuiltinFunctionType)):
        root = (getattr(value, "__module__", "") or "").split(".")[0]
    else:
        root = _root(type(value))
    return root if root in LIBRARIES else None


def _is_topods(value: Any) -> bool:
    t = type(value)
    return _root(t) == "OCP" and any(c.__name__ == "TopoDS_Shape" for c in t.__mro__)


def is_cad(value: Any) -> bool:
    """An OCP-backed object: a TopoDS shape, a library object wrapping one (``wrapped``),
    a CadQuery Workplane / Assembly / Sketch, a build123d ShapeList / builder, or a
    non-empty list / tuple of such."""
    if isinstance(value, (types.ModuleType, type)):
        return False
    if _is_topods(value):
        return True
    t = type(value)
    lib = _root(t)
    if lib in LIBRARIES:
        names = {c.__name__ for c in t.__mro__}
        if names & _CONTAINERS[lib]:
            return True
        try:
            return _is_topods(getattr(value, "wrapped", None))
        except Exception:
            return False
    if isinstance(value, (list, tuple)) and 0 < len(value) <= 1000:
        return all(is_cad(v) for v in value)
    return False


def kind(value: Any) -> str:
    """``workplane``, ``assembly``, ``sketch``, ``shapelist``, ``builder``, ``shape``,
    ``topods``, ``list`` or ``other``."""
    names = {c.__name__ for c in type(value).__mro__}
    if _is_topods(value):
        return "topods"
    if "Workplane" in names:
        return "workplane"
    if "Assembly" in names:
        return "assembly"
    if "Sketch" in names and library_of(value) == "cadquery":
        return "sketch"
    if "ShapeList" in names:
        return "shapelist"
    if "Builder" in names or names & {"BuildPart", "BuildSketch", "BuildLine"}:
        return "builder"
    if is_cad(value) and isinstance(value, (list, tuple)):
        return "list"
    if is_cad(value):
        return "shape"
    return "other"
