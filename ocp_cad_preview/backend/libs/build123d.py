"""build123d: ShapeLists and builders for the inspector, and exports through build123d's
own exporters."""

from __future__ import annotations

import copy
import math
import os
from typing import Any

from .. import libs
from ..runner import short_repr, type_name

FORMATS = ("step", "stl", "3mf", "brep", "gltf", "svg", "dxf")


def _b3d() -> Any:
    import build123d

    return build123d


def _vec(v: Any) -> list[float]:
    return [float(v.X), float(v.Y), float(v.Z)]


def plane_info(plane: Any) -> dict[str, Any] | None:
    try:
        return {
            "origin": _vec(plane.origin),
            "x_dir": _vec(plane.x_dir),
            "z_dir": _vec(plane.z_dir),
        }
    except Exception:
        return None


def _item(obj: Any) -> dict[str, Any]:
    return {"type": type(obj).__name__, "value": short_repr(obj), "obj": obj}


def frames(value: Any) -> list[dict[str, Any]]:
    """Inspector frames ``{label, plane, items}`` (``items``: ``{type, value, obj}``)."""
    kind = libs.kind(value)
    if kind == "builder":
        out = []
        plane = None
        planes = getattr(value, "workplanes", None) or []
        if planes:
            plane = plane_info(planes[0])
        obj = getattr(value, "_obj", None)
        if obj is not None:
            out.append(
                {"label": f"{type(value).__name__} result", "plane": plane, "items": [_item(obj)]}
            )
        for attr in ("pending_faces", "pending_edges"):
            pending = list(getattr(value, attr, None) or [])
            if pending:
                out.append(
                    {
                        "label": attr.replace("_", " "),
                        "plane": plane,
                        "items": [_item(o) for o in pending],
                    }
                )
        lasts = getattr(value, "lasts", None)
        if isinstance(lasts, dict):
            for cls, shapes in lasts.items():
                shapes = list(shapes or [])
                if shapes:
                    name = getattr(cls, "__name__", str(cls)).lower()
                    out.append(
                        {
                            "label": f"last {name}s",
                            "plane": plane,
                            "items": [_item(o) for o in shapes],
                        }
                    )
        return out
    if kind in ("shapelist", "list"):
        return [
            {
                "label": f"{type_name(value)} [{len(value)}]",
                "plane": None,
                "items": [_item(v) for v in value],
            }
        ]
    out = [{"label": type_name(value), "plane": None, "items": [_item(value)]}]
    children = list(getattr(value, "children", None) or [])
    if children:
        out.append({"label": "children", "plane": None, "items": [_item(c) for c in children]})
    return out


# -- export -------------------------------------------------------------------------------
def wrap(topods: Any) -> Any:
    return _b3d().Shape.cast(topods)


def to_shape(obj: Any) -> Any:
    b = _b3d()
    kind = libs.kind(obj)
    if kind == "builder":
        return obj._obj
    if kind == "topods":
        return wrap(obj)
    if kind in ("shapelist", "list"):
        return b.Compound([to_shape(o) for o in obj])
    if isinstance(obj, b.Shape):
        return obj
    raise TypeError(f"cannot export a {type_name(obj)}")


def _labelled(entries: list[tuple[str, Any, Any]]) -> Any:
    b = _b3d()
    if len(entries) == 1:
        return to_shape(entries[0][1])
    children = []
    for name, obj, color in entries:
        # a copy: becoming a child sets ``parent`` (the script's objects stay as they are)
        shape = copy.deepcopy(to_shape(obj))
        try:
            shape.label = shape.label or name
            if color and getattr(shape, "color", None) is None:
                shape.color = b.Color(*color)
        except Exception:
            pass
        children.append(shape)
    return b.Compound(children=children, label="model")


def _projection(shape: Any, direction: Any) -> tuple[Any, Any]:
    """Visible and hidden edges seen from ``direction`` (a camera direction)."""
    d = [float(c) for c in (direction or (-1.75, 1.1, 5))]
    n = math.sqrt(sum(c * c for c in d)) or 1.0
    bb = shape.bounding_box()
    center = bb.center()
    dist = max(bb.diagonal, 1.0) * 3
    origin = (center.X + d[0] / n * dist, center.Y + d[1] / n * dist, center.Z + d[2] / n * dist)
    up = (0, 1, 0) if abs(d[2] / n) > 0.99 else (0, 0, 1)
    return shape.project_to_viewport(origin, viewport_up=up, look_at=(center.X, center.Y, center.Z))


def _section(shape: Any, height: float) -> Any:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    op = BRepAlgoAPI_Section(shape.wrapped, gp_Pln(gp_Pnt(0, 0, height), gp_Dir(0, 0, 1)))
    op.Build()
    return wrap(op.Shape())


def _is_3d(shape: Any) -> bool:
    try:
        return len(shape.solids()) > 0 or len(shape.shells()) > 0
    except Exception:
        return False


def export(
    entries: list[tuple[str, Any, Any]], fmt: str, file: str, options: dict[str, Any]
) -> None:
    """Export ``entries`` (name, object, RGBA floats or None) to ``file``."""
    b = _b3d()
    tol = float(options.get("tolerance") or 0.001)
    ang = float(options.get("angular_tolerance") or 0.1)
    shape = _labelled(entries)
    if fmt == "step":
        ok = b.export_step(shape, file)
    elif fmt == "stl":
        ok = b.export_stl(
            shape,
            file,
            tolerance=tol,
            angular_tolerance=ang,
            ascii_format=not options.get("binary", True),
        )
    elif fmt == "brep":
        ok = b.export_brep(shape, file)
    elif fmt == "gltf":
        binary = bool(options.get("binary", file.lower().endswith(".glb")))
        ok = b.export_gltf(
            shape, file, binary=binary, linear_deflection=tol, angular_deflection=ang
        )
    elif fmt == "3mf":
        mesher = b.Mesher()
        mesher.add_shape(
            [to_shape(obj) for _, obj, _ in entries], linear_deflection=tol, angular_deflection=ang
        )
        mesher.write(file)
        ok = True
    elif fmt in ("svg", "dxf"):
        exporter = b.ExportSVG() if fmt == "svg" else b.ExportDXF()
        if fmt == "dxf" and options.get("section_height") is not None:
            exporter.add_layer("Section")
            exporter.add_shape(_section(shape, float(options["section_height"])), layer="Section")
        elif _is_3d(shape):
            visible, hidden = _projection(shape, options.get("projection_dir"))
            exporter.add_layer("Visible")
            exporter.add_shape(visible, layer="Visible")
            if hidden:
                exporter.add_layer("Hidden", line_type=b.LineType.ISO_DOT)
                exporter.add_shape(hidden, layer="Hidden")
        else:
            exporter.add_layer("Shape")
            exporter.add_shape(shape, layer="Shape")
        exporter.write(file)
        ok = True
    else:
        raise ValueError(f"unknown format {fmt!r}")
    if ok is False or not os.path.exists(file):
        raise RuntimeError(f"build123d wrote no {fmt} file")
