"""CadQuery: the Workplane stack for the inspector, and exports through CadQuery's own
exporters."""

from __future__ import annotations

import os
from typing import Any

from .. import libs
from ..runner import short_repr, type_name

FORMATS = ("step", "stl", "3mf", "brep", "gltf", "svg", "dxf")


def _cq() -> Any:
    import cadquery

    return cadquery


def _vec(v: Any) -> list[float]:
    return [float(c) for c in v.toTuple()]


def plane_info(plane: Any) -> dict[str, Any] | None:
    try:
        return {"origin": _vec(plane.origin), "x_dir": _vec(plane.xDir), "z_dir": _vec(plane.zDir)}
    except Exception:
        return None


def _item(obj: Any) -> dict[str, Any]:
    return {"type": type(obj).__name__, "value": short_repr(obj), "obj": obj}


def frames(value: Any) -> list[dict[str, Any]]:
    """Inspector frames ``{label, plane, items}`` (``items``: ``{type, value, obj}``)."""
    kind = libs.kind(value)
    if kind == "workplane":
        chain = []
        w = value
        while w is not None:
            chain.append(w)
            w = getattr(w, "parent", None)
        chain.reverse()
        out = []
        for i, w in enumerate(chain):
            objs = list(getattr(w, "objects", []) or [])
            types = sorted({type(o).__name__ for o in objs})
            summary = f"{len(objs)} x {', '.join(types)}" if objs else "empty"
            tag = getattr(w, "_tag", None)
            label = f"{i}: Workplane ({summary})" + (f" tag {tag!r}" if tag else "")
            out.append(
                {
                    "label": label,
                    "plane": plane_info(getattr(w, "plane", None)),
                    "items": [_item(o) for o in objs],
                }
            )
        return out
    if kind == "assembly":
        items = []
        for name, child in getattr(value, "objects", {}).items():
            obj = getattr(child, "obj", None)
            items.append(
                {
                    "type": type_name(obj) if obj is not None else "Assembly",
                    "value": name,
                    "obj": child.toCompound() if obj is None else obj,
                }
            )
        return [{"label": f"Assembly {value.name!r}", "plane": None, "items": items}]
    if kind == "sketch":
        faces = getattr(value, "_faces", None)
        items = [_item(f) for f in (faces.Faces() if faces is not None else [])]
        return [{"label": "Sketch faces", "plane": None, "items": items}]
    if isinstance(value, (list, tuple)):
        return [
            {
                "label": f"{type_name(value)} [{len(value)}]",
                "plane": None,
                "items": [_item(v) for v in value],
            }
        ]
    return [{"label": type_name(value), "plane": None, "items": [_item(value)]}]


# -- export -------------------------------------------------------------------------------
def wrap(topods: Any) -> Any:
    return _cq().Shape.cast(topods)


def to_shape(obj: Any) -> Any:
    """A CadQuery Shape of a shown object (a Workplane's / Assembly's compound)."""
    cq = _cq()
    kind = libs.kind(obj)
    if kind == "workplane":
        shapes = [o for o in obj.vals() if isinstance(o, cq.Shape)]
        return shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)
    if kind == "assembly":
        return obj.toCompound()
    if kind == "sketch":
        return obj._faces
    if kind == "topods":
        return wrap(obj)
    if isinstance(obj, cq.Shape):
        return obj
    if isinstance(obj, (list, tuple)):
        return cq.Compound.makeCompound([to_shape(o) for o in obj])
    raise TypeError(f"cannot export a {type_name(obj)}")


def _assembly(entries: list[tuple[str, Any, Any]]) -> Any:
    cq = _cq()
    if len(entries) == 1 and libs.kind(entries[0][1]) == "assembly":
        return entries[0][1]
    assy = cq.Assembly(name="model")
    for name, obj, color in entries:
        c = cq.Color(*color) if color else None
        if libs.kind(obj) == "assembly":
            assy.add(obj, name=name)
        else:
            assy.add(to_shape(obj), name=name, color=c)
    return assy


def export(
    entries: list[tuple[str, Any, Any]], fmt: str, file: str, options: dict[str, Any]
) -> None:
    """Export ``entries`` (name, object, RGBA floats or None) to ``file``."""
    cq = _cq()
    tol = float(options.get("tolerance") or 0.1)
    ang = float(options.get("angular_tolerance") or 0.1)
    if fmt == "step":
        if len(entries) == 1 and libs.kind(entries[0][1]) != "assembly":
            cq.exporters.export(to_shape(entries[0][1]), file, "STEP")
        else:
            _assembly(entries).export(file, "STEP")
        return
    if fmt == "gltf":
        binary = bool(options.get("binary", file.lower().endswith(".glb")))
        _assembly(entries).export(file, "GLTF", tolerance=tol, angularTolerance=ang, binary=binary)
        return
    shapes = [to_shape(obj) for _, obj, _ in entries]
    shape = shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)
    if fmt == "stl":
        ok = shape.exportStl(
            file, tolerance=tol, angularTolerance=ang, ascii=not options.get("binary", True)
        )
        if ok is False:
            raise RuntimeError("the STL writer failed")
    elif fmt == "3mf":
        cq.exporters.export(shape, file, "3MF", tolerance=tol, angularTolerance=ang)
    elif fmt == "brep":
        shape.exportBrep(file)
    elif fmt == "svg":
        opt = {}
        if options.get("projection_dir"):
            opt["projectionDir"] = tuple(float(c) for c in options["projection_dir"])
        cq.exporters.export(shape, file, "SVG", opt=opt or None)
    elif fmt == "dxf":
        wp = cq.Workplane("XY").add(shape)
        if shape.Solids() or options.get("section_height") is not None:
            wp = wp.section(float(options.get("section_height") or 0.0))
        cq.exporters.export(wp, file, "DXF")
    else:
        raise ValueError(f"unknown format {fmt!r}")
    if not os.path.exists(file):
        raise RuntimeError(f"CadQuery wrote no {fmt} file")
