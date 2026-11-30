"""Exact geometry on the B-rep (OCP): what a picked face / edge / vertex is, and
measurements between picks. Works with OCP 7.x (CadQuery) and 8.x (build123d)."""

from __future__ import annotations

import math
from typing import Any

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepTools import BRepTools
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.gp import gp_Pnt, gp_Quaternion, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.TopAbs import (
    TopAbs_COMPOUND,
    TopAbs_COMPSOLID,
    TopAbs_EDGE,
    TopAbs_FACE,
    TopAbs_REVERSED,
    TopAbs_SHELL,
    TopAbs_SOLID,
    TopAbs_VERTEX,
    TopAbs_WIRE,
)
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

Vec3 = list[float]


def _cast(name: str) -> Any:
    # OCP 7: TopoDS.Face_s; OCP 8: TopoDS.Face
    return getattr(TopoDS, name) if hasattr(TopoDS, name) else getattr(TopoDS, name + "_s")


_DOWNCAST = {
    TopAbs_VERTEX: _cast("Vertex"),
    TopAbs_EDGE: _cast("Edge"),
    TopAbs_WIRE: _cast("Wire"),
    TopAbs_FACE: _cast("Face"),
    TopAbs_SHELL: _cast("Shell"),
    TopAbs_SOLID: _cast("Solid"),
    TopAbs_COMPSOLID: _cast("CompSolid"),
    TopAbs_COMPOUND: _cast("Compound"),
}
_TYPE_NAMES = {
    TopAbs_VERTEX: "vertex",
    TopAbs_EDGE: "edge",
    TopAbs_WIRE: "wire",
    TopAbs_FACE: "face",
    TopAbs_SHELL: "shell",
    TopAbs_SOLID: "solid",
    TopAbs_COMPSOLID: "compsolid",
    TopAbs_COMPOUND: "compound",
}
# GeomAbs names as CadQuery / build123d spell them (geomType(), GeomType)
_SURFACES = {
    "GeomAbs_Plane": "PLANE",
    "GeomAbs_Cylinder": "CYLINDER",
    "GeomAbs_Cone": "CONE",
    "GeomAbs_Sphere": "SPHERE",
    "GeomAbs_Torus": "TORUS",
    "GeomAbs_BezierSurface": "BEZIER",
    "GeomAbs_BSplineSurface": "BSPLINE",
    "GeomAbs_SurfaceOfRevolution": "REVOLUTION",
    "GeomAbs_SurfaceOfExtrusion": "EXTRUSION",
    "GeomAbs_OffsetSurface": "OFFSET",
    "GeomAbs_OtherSurface": "OTHER",
}
_CURVES = {
    "GeomAbs_Line": "LINE",
    "GeomAbs_Circle": "CIRCLE",
    "GeomAbs_Ellipse": "ELLIPSE",
    "GeomAbs_Hyperbola": "HYPERBOLA",
    "GeomAbs_Parabola": "PARABOLA",
    "GeomAbs_BezierCurve": "BEZIER",
    "GeomAbs_BSplineCurve": "BSPLINE",
    "GeomAbs_OffsetCurve": "OFFSET",
    "GeomAbs_OtherCurve": "OTHER",
}


def downcast(shape: Any) -> Any:
    return _DOWNCAST[shape.ShapeType()](shape)


def shape_kind(shape: Any) -> str:
    return _TYPE_NAMES.get(shape.ShapeType(), "shape")


def placed(shape: Any, loc: Any) -> Any:
    """``shape`` moved by a three-cad-viewer location ``((x, y, z), (qx, qy, qz, qw))``."""
    if loc is None:
        return shape
    (x, y, z), (qx, qy, qz, qw) = loc
    if (x, y, z) == (0, 0, 0) and (qx, qy, qz, qw) == (0, 0, 0, 1):
        return shape
    t = gp_Trsf()
    t.SetRotation(gp_Quaternion(qx, qy, qz, qw))
    t.SetTranslationPart(gp_Vec(x, y, z))
    return downcast(shape.Moved(TopLoc_Location(t)))


def _xyz(p: Any) -> Vec3:
    return [p.X(), p.Y(), p.Z()]


def bbox(shape: Any) -> dict[str, float] | None:
    box = Bnd_Box()
    try:
        BRepBndLib.AddOptimal_s(shape, box, False, False)
    except Exception:
        BRepBndLib.Add_s(shape, box)
    if box.IsVoid():
        return None
    # CornerMin / CornerMax: Get() returns a struct in OCP 8, a tuple in OCP 7
    lo, hi = box.CornerMin(), box.CornerMax()
    xmin, ymin, zmin, xmax, ymax, zmax = lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z()
    return {"xmin": xmin, "xmax": xmax, "ymin": ymin, "ymax": ymax, "zmin": zmin, "zmax": zmax}


def _props(shape: Any, kind: str) -> GProp_GProps:
    props = GProp_GProps()
    if kind == "edge":
        BRepGProp.LinearProperties_s(shape, props)
    elif kind == "face":
        BRepGProp.SurfaceProperties_s(shape, props)
    else:
        BRepGProp.VolumeProperties_s(shape, props)
    return props


def _unit(v: gp_Vec) -> Vec3 | None:
    n = v.Magnitude()
    if n < 1e-12:
        return None
    return [v.X() / n, v.Y() / n, v.Z() / n]


def _dir(d: Any) -> Vec3:
    return [d.X(), d.Y(), d.Z()]


def face_normal_at(face: Any, point: gp_Pnt) -> Vec3 | None:
    """The outward normal (face orientation respected) at the surface point nearest to
    ``point``."""
    try:
        surface = BRep_Tool.Surface_s(face)
        proj = GeomAPI_ProjectPointOnSurf(point, surface)
        if proj.NbPoints() > 0:
            u, v = proj.LowerDistanceParameters()
        else:
            umin, umax, vmin, vmax = BRepTools.UVBounds_s(face)
            u, v = (umin + umax) / 2, (vmin + vmax) / 2
        p, n = gp_Pnt(), gp_Vec()
        BRepGProp_Face(face).Normal(u, v, p, n)
        return _unit(n)
    except Exception:
        return None


def describe(shape: Any) -> dict[str, Any]:
    """``{kind, geom_type, center, normal, axis, radius, size, bbox}`` of a face, edge,
    vertex or solid / compound (``size``: area, length or volume)."""
    kind = shape_kind(shape)
    out: dict[str, Any] = {
        "kind": kind,
        "geom_type": None,
        "center": None,
        "normal": None,
        "axis": None,
        "radius": None,
        "size": None,
        "bbox": bbox(shape),
    }
    if kind == "vertex":
        out["geom_type"] = "VERTEX"
        out["center"] = _xyz(BRep_Tool.Pnt_s(shape))
        return out
    if kind == "edge":
        curve = BRepAdaptor_Curve(shape)
        name = _CURVES.get(curve.GetType().name, "OTHER")
        out["geom_type"] = name
        props = _props(shape, "edge")
        out["size"] = props.Mass()
        out["center"] = _xyz(props.CentreOfMass())
        if name == "LINE":
            line = curve.Line()
            d = _dir(line.Direction())
            if shape.Orientation() == TopAbs_REVERSED:
                d = [-c for c in d]
            p0 = curve.Value(curve.FirstParameter())
            out["axis"] = {"origin": _xyz(p0), "direction": d}
        elif name == "CIRCLE":
            circ = curve.Circle()
            out["axis"] = {
                "origin": _xyz(circ.Location()),
                "direction": _dir(circ.Axis().Direction()),
            }
            out["radius"] = circ.Radius()
        return out
    if kind == "face":
        surf = BRepAdaptor_Surface(shape)
        name = _SURFACES.get(surf.GetType().name, "OTHER")
        out["geom_type"] = name
        props = _props(shape, "face")
        out["size"] = props.Mass()
        center = props.CentreOfMass()
        out["center"] = _xyz(center)
        out["normal"] = face_normal_at(shape, center)
        gp_axis = None
        if name == "CYLINDER":
            cyl = surf.Cylinder()
            gp_axis, out["radius"] = cyl.Axis(), cyl.Radius()
        elif name == "CONE":
            gp_axis = surf.Cone().Axis()
        elif name == "SPHERE":
            sph = surf.Sphere()
            gp_axis, out["radius"] = sph.Position().Axis(), sph.Radius()
        elif name == "TORUS":
            gp_axis = surf.Torus().Axis()
        if gp_axis is not None:
            out["axis"] = {
                "origin": _xyz(gp_axis.Location()),
                "direction": _dir(gp_axis.Direction()),
            }
        return out
    props = _props(shape, "solid")
    out["geom_type"] = kind.upper()
    out["size"] = props.Mass() if kind in ("solid", "compsolid", "compound") else None
    out["center"] = _xyz(props.CentreOfMass())
    return out


def _direction_like(info: dict[str, Any]) -> tuple[str, Vec3] | None:
    """("plane", normal) for a planar face, ("line", direction) for a straight edge or the
    axis of a cylinder / cone, else None."""
    if info["kind"] == "face" and info["geom_type"] == "PLANE" and info["normal"]:
        return "plane", info["normal"]
    if info["axis"] and (
        (info["kind"] == "edge" and info["geom_type"] == "LINE")
        or (info["kind"] == "face" and info["geom_type"] in ("CYLINDER", "CONE"))
    ):
        return "line", info["axis"]["direction"]
    return None


def _angle(a: Vec3, b: Vec3) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    c = max(-1.0, min(1.0, dot / (na * nb)))
    return math.degrees(math.acos(c))


def angle_between(i1: dict[str, Any], i2: dict[str, Any]) -> float | None:
    """Degrees between two planes (their normals, 0 to 180), two lines (0 to 90) or a line and
    a plane (0 to 90); None when either is neither."""
    d1, d2 = _direction_like(i1), _direction_like(i2)
    if d1 is None or d2 is None:
        return None
    a = _angle(d1[1], d2[1])
    if d1[0] == d2[0] == "plane":
        return a
    if d1[0] == d2[0] == "line":
        return min(a, 180.0 - a)
    return abs(90.0 - a) if a <= 90.0 else abs(a - 90.0)


def _merge_boxes(boxes: list[dict[str, float] | None]) -> dict[str, float] | None:
    real = [b for b in boxes if b]
    if not real:
        return None
    return {
        k: (min if k.endswith("min") else max)(b[k] for b in real)
        for k in ("xmin", "xmax", "ymin", "ymax", "zmin", "zmax")
    }


def measure(shapes: list[Any]) -> dict[str, Any]:
    """The measurement of one or two shapes (keys that do not apply are None)."""
    infos = [describe(s) for s in shapes]
    out: dict[str, Any] = {
        "distance": None,
        "min_points": None,
        "angle_deg": None,
        "center_distance": None,
        "area": None,
        "length": None,
        "volume": None,
        "bbox": _merge_boxes([i["bbox"] for i in infos]),
    }
    if len(shapes) == 1:
        info, shape = infos[0], shapes[0]
        if info["kind"] == "face":
            out["area"] = info["size"]
        elif info["kind"] == "edge":
            out["length"] = info["size"]
        elif info["kind"] in ("solid", "compsolid", "compound", "shell"):
            out["volume"] = info["size"] if info["kind"] != "shell" else None
            out["area"] = _props(shape, "face").Mass()
        return out
    a, b = shapes[0], shapes[1]
    dist = BRepExtrema_DistShapeShape(a, b)
    if dist.IsDone() and dist.NbSolution() > 0:
        out["distance"] = dist.Value()
        out["min_points"] = [_xyz(dist.PointOnShape1(1)), _xyz(dist.PointOnShape2(1))]
    out["angle_deg"] = angle_between(infos[0], infos[1])
    c1, c2 = infos[0]["center"], infos[1]["center"]
    if c1 and c2:
        out["center_distance"] = math.dist(c1, c2)
    return out
