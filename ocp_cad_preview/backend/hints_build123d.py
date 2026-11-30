"""Selector hints in build123d's ``ShapeList`` syntax (build123d 0.13).

The methods used (``build123d/topology/shape_core.py``):

* ``filter_by(Axis.D)`` — planar faces / linear edges parallel to the axis (1e-5 rad);
  ``filter_by(GeomType.T)``; ``reverse=True`` keeps the others;
* ``sort_by(K)[i]`` — exactly one element: stable sort by the centre along an axis (or by
  ``SortBy.AREA`` / ``LENGTH`` / ``RADIUS``); offered only when that element's key is unique
  (no tie decides which one comes out);
* ``group_by(K)[i]`` — a ``ShapeList``: groups of equal ``round(key, 6)``, sorted ascending
  (``[-1]`` = the farthest group, ``[0]`` the nearest);
* chains of these: ``.edges().group_by(Axis.Z)[-1].sort_by(Axis.X)[-1]``.

``K`` is ``Axis.X`` / ``Axis.Y`` / ``Axis.Z``, ``Axis((0, 0, 0), (dx, dy, dz))`` for a
slanted direction, or a ``SortBy`` member. The operator shorthands (``>``, ``<``, ``|``,
``>>``, ``<<``) are not used: the method names read better in a hint.
"""

from __future__ import annotations

import ast
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .hints_model import (
    MAX_HINTS,
    PRINCIPAL,
    Candidate,
    Elem,
    Vec3,
    angle,
    dot,
    finalize,
    fmt_vec,
    group_position,
    normalized,
    pick_directions,
    prune,
    rounded_groups,
    type_score,
)

METHOD = {"face": "faces", "edge": "edges", "vertex": "vertices"}
GEOM_TYPES = [
    "PLANE",
    "CYLINDER",
    "CONE",
    "SPHERE",
    "TORUS",
    "BEZIER",
    "BSPLINE",
    "REVOLUTION",
    "EXTRUSION",
    "OFFSET",
    "LINE",
    "CIRCLE",
    "ELLIPSE",
    "HYPERBOLA",
    "PARABOLA",
    "OTHER",
]
SORT_BY = ("LENGTH", "RADIUS", "AREA", "VOLUME", "DISTANCE")
PARALLEL_TOL = 1e-5  # ShapeList.filter_by's default tolerance (radians)
MAX_NTH = 3
MAX_DEPTH = {"face": 2, "edge": 3, "vertex": 3}  # chained picks
MAX_FILTER_STARTS = 8
MAX_WIDER = 6
# chained picks are the build123d idiom: more of them than of CadQuery chains
PER_OP = {"atom": MAX_HINTS, "chain": 4}


@dataclass(frozen=True, slots=True)
class Key:
    """A sort / group key: its code, extra score, and its value for an element (None:
    the element has no such value, the key does not apply)."""

    text: str
    score: float
    value: Callable[[Elem], float | None]


def _axis_text(name: str | None, v: Vec3) -> str:
    return f"Axis.{name}" if name else f"Axis((0, 0, 0), {fmt_vec(v)})"


def _directions(elems: list[Elem], target: frozenset[int]) -> list[tuple[str, Vec3, float]]:
    out: list[tuple[str, Vec3, float]] = [(_axis_text(n, v), v, 0.0) for n, v in PRINCIPAL.items()]
    for v in pick_directions(elems, target):
        out.append((_axis_text(None, v), v, 0.3))
    return out


def _keys(
    elems: list[Elem],
    universe: list[int],
    target: frozenset[int],
    dirs: list[tuple[str, Vec3, float]],
    kind: str,
) -> list[Key]:
    keys: list[Key] = []
    # a curved face's centre is a point on its surface (CenterOf.GEOMETRY): sorting curved
    # faces along an axis works but says little
    curved = kind == "face" and any(elems[i].direction is None for i in target)
    for text, v, extra in dirs:
        u = normalized(v)
        keys.append(Key(text, extra + (0.6 if curved else 0.0), lambda e, u=u: dot(e.center, u)))
    if kind == "face":
        keys.append(Key("SortBy.AREA", 0.6, lambda e: e.size))
    elif kind == "edge":
        keys.append(Key("SortBy.LENGTH", 0.6, lambda e: e.size))
        if universe and all(elems[i].radius is not None for i in universe):
            keys.append(Key("SortBy.RADIUS", 0.4, lambda e: e.radius))
    return keys


@dataclass(frozen=True, slots=True)
class Step:
    text: str
    members: tuple[int, ...]  # the list after this step, in order
    score: float
    family: str


def _parallel(v: Vec3, d: Vec3 | None) -> bool:
    if d is None:
        return False
    a = angle(v, d)
    return a < PARALLEL_TOL or a > math.pi - PARALLEL_TOL


def filters(elems: list[Elem], dirs: list[tuple[str, Vec3, float]], kind: str) -> list[Step]:
    if kind == "vertex":
        return []
    universe = range(len(elems))
    out: list[Step] = []
    for text, v, extra in dirs:
        members = tuple(i for i in universe if _parallel(v, elems[i].direction))
        out.append(Step(f".filter_by({text})", members, 1.2 + extra, f"filter:{text}"))
    types: dict[str, list[int]] = {}
    for i in universe:
        if elems[i].gtype:
            types.setdefault(elems[i].gtype, []).append(i)
    for t, members in types.items():
        score = type_score(t)
        out.append(Step(f".filter_by(GeomType.{t})", tuple(members), score, f"type:{t}"))
        if len(types) > 1:
            rest = tuple(i for i in universe if elems[i].gtype != t)
            out.append(Step(f".filter_by(GeomType.{t}, reverse=True)", rest, 1.8, f"type:not:{t}"))
    return out


def _nearer_end(pos: int, count: int) -> list[tuple[str, str, int]]:
    """The index of position ``pos`` (of ``count``) from the nearer end: ``[-k]`` from the
    top, ``[k - 1]`` from the bottom (k = 1 is the end itself); empty when deeper than
    ``MAX_NTH``."""
    k_top, k_bottom = count - pos, pos + 1
    if k_top <= k_bottom:
        return [(f"[-{k_top}]", "top", k_top)] if k_top <= MAX_NTH else []
    return [(f"[{pos}]", "bottom", k_bottom)] if k_bottom <= MAX_NTH else []


def picks(
    elems: list[Elem],
    universe: tuple[int, ...],
    target: frozenset[int],
    dirs: list[tuple[str, Vec3, float]],
    kind: str,
) -> tuple[list[Step], list[Step]]:
    """(exact picks, group picks that are supersets of ``target`` — to narrow further)."""
    exact: list[Step] = []
    wider: list[Step] = []
    for key in _keys(elems, list(universe), target, dirs, kind):
        keyed = []
        for i in universe:
            k = key.value(elems[i])
            if k is None:
                break
            keyed.append((k, i))
        else:
            groups = rounded_groups(keyed)
            m = len(groups)
            for pos, g in enumerate(groups):
                ends = _nearer_end(pos, m)
                gset = frozenset(g)
                if gset == target:
                    for idx, side, k in ends:
                        exact.append(
                            Step(
                                f".group_by({key.text}){idx}",
                                tuple(g),
                                1.1 + key.score + 0.4 * (k - 1),
                                f"pick:{key.text}:{side}:{k}",
                            )
                        )
                elif gset > target:
                    for idx, side, k in ends:
                        wider.append(
                            Step(
                                f".group_by({key.text}){idx}",
                                tuple(g),
                                1.1 + key.score + 0.4 * (k - 1),
                                f"pick:{key.text}:{side}:{k}",
                            )
                        )
            if len(target) == 1:
                (t,) = target
                pos = group_position(groups, target)
                if pos is not None:  # a unique key: sort_by picks it deterministically
                    order = [i for _, i in sorted(keyed, key=lambda kv: kv[0])]
                    p = order.index(t)
                    n = len(order)
                    for idx, side, k in _nearer_end(p, n):
                        exact.append(
                            Step(
                                f".sort_by({key.text}){idx}",
                                (t,),
                                1.0 + key.score + 0.4 * (k - 1),
                                f"pick:{key.text}:{side}:{k}",
                            )
                        )
    return exact, wider


def candidates(elems: list[Elem], target: frozenset[int], kind: str) -> list[Candidate]:
    """All exact candidates for ``target`` (indices into ``elems``), best first."""
    base = f".{METHOD[kind]}()"
    dirs = _directions(elems, target)
    out: list[Candidate] = []
    starts: list[tuple[str, tuple[int, ...], float, str]] = [
        ("", tuple(range(len(elems))), 0.0, "")
    ]
    for f in filters(elems, dirs, kind):
        fset = frozenset(f.members)
        if fset == target:
            out.append(Candidate(base + f.text, target, f.score, f.family))
        elif fset > target:
            starts.append((f.text, f.members, f.score + 0.3, f.family))
    starts = starts[:1] + sorted(starts[1:], key=lambda s: s[2])[:MAX_FILTER_STARTS]

    def walk(prefix: str, universe: tuple[int, ...], score: float, family: str, depth: int):
        exact, wider = picks(elems, universe, target, dirs, kind)
        for s in exact:
            op = "chain" if prefix else "atom"
            out.append(
                Candidate(base + prefix + s.text, target, score + s.score, _fam(family, s), op)
            )
        if depth <= 1:
            return
        narrower = [s for s in wider if len(s.members) < len(universe)]
        for s in sorted(narrower, key=lambda s: s.score)[:MAX_WIDER]:
            walk(prefix + s.text, s.members, score + s.score + 0.3, _fam(family, s), depth - 1)

    for text, members, score, family in starts:
        walk(text, members, score, family, MAX_DEPTH[kind] - (1 if text else 0))
    return prune(finalize(out, target), PER_OP)


def _fam(family: str, step: Step) -> str:
    """The family of a chain: its steps' families, order-free (``group_by(X)[-1]
    .sort_by(Z)[-1]`` and ``group_by(Z)[-1].sort_by(X)[-1]`` are one idea)."""
    parts = [*family.split("&"), step.family] if family else [step.family]
    return "&".join(sorted(parts))


# ---- the library side -------------------------------------------------------------------


def selector_base(obj: Any, kind: str) -> list[Any]:
    """``obj.faces()`` / ``.edges()`` / ``.vertices()`` — topology order
    (``TopExp.MapShapes``; ``.edges()`` drops degenerated edges)."""
    return list(getattr(obj, METHOD[kind])())


index_base = selector_base


def describe(shape: Any, kind: str) -> Elem:
    c = shape.center()
    center = (c.X, c.Y, c.Z)
    if kind == "vertex":
        return Elem(center)
    gtype = shape.geom_type.name
    direction: Vec3 | None = None
    radius: float | None = None
    try:
        if kind == "face":
            size = shape.area
            if shape.is_planar:
                n = shape.normal_at()
                direction = (n.X, n.Y, n.Z)
        else:
            size = shape.length
            if gtype == "LINE":
                t = shape.tangent_at(0)
                direction = (t.X, t.Y, t.Z)
            elif gtype == "CIRCLE":
                radius = shape.radius
    except Exception:  # an odd face / edge: no direction, no size
        size = None
    return Elem(center, gtype, direction, size, radius)


_MEMO_CLASSES: dict[type, type] = {}


def _memo_class(cls: type) -> type:
    """A subclass of a build123d ``Face`` / ``Edge`` whose ``area`` / ``length`` /
    ``radius`` come from the model (``SortBy`` keys read these properties; a property
    cannot be shadowed per instance)."""
    sub = _MEMO_CLASSES.get(cls)
    if sub is None:

        def cached(name: str) -> property:
            fallback = getattr(cls, name, None)

            def get(self: Any) -> Any:
                value = self.__dict__.get("_hint_" + name)
                if value is None and isinstance(fallback, property) and fallback.fget:
                    return fallback.fget(self)
                return value

            return property(get)

        attrs = {n: cached(n) for n in ("area", "length", "radius") if hasattr(cls, n)}
        sub = type(cls.__name__, (cls,), attrs)
        _MEMO_CLASSES[cls] = sub
    return sub


def memoize(shape: Any, elem: Elem) -> Any:
    """Let ``sort_by`` / ``group_by`` / ``filter_by`` reuse the centre, size and radius we
    computed (pure functions of the shape; the library recomputes them for every element
    of every call). ``shape`` is our own wrapper, never one of the user's objects."""
    from build123d import Face, Vector  # pyright: ignore[reportMissingImports]

    center = Vector(*elem.center)
    original = type(shape).center

    def cached_center(*args: Any, **kwargs: Any) -> Any:
        if args or kwargs:
            return original(shape, *args, **kwargs)
        return center

    shape.center = cached_center
    if elem.size is not None:
        shape.__class__ = _memo_class(type(shape))
        size_name = "_hint_area" if isinstance(shape, Face) else "_hint_length"
        shape.__dict__[size_name] = elem.size
        if elem.radius is not None:
            shape.__dict__["_hint_radius"] = elem.radius
    return shape


_BASE = re.compile(r"\.(?:faces|edges|vertices)\(\)")
_NAMES = {"_L", "Axis", "GeomType", "SortBy"}
_ATTRS = {"filter_by", "sort_by", "group_by", "X", "Y", "Z"} | set(GEOM_TYPES) | set(SORT_BY)
_NODES = (
    ast.Expression,
    ast.Call,
    ast.Attribute,
    ast.Name,
    ast.Load,
    ast.Subscript,
    ast.Constant,
    ast.UnaryOp,
    ast.USub,
    ast.Tuple,
    ast.keyword,
)


def _checked(code: str) -> ast.Expression:
    """``code`` as an expression on ``_L`` - only our own vocabulary (it is evaluated)."""
    m = _BASE.match(code)
    if m is None:
        raise ValueError(f"not a build123d selector chain: {code}")
    tree = ast.parse("_L" + code[m.end() :], mode="eval")
    for node in ast.walk(tree):
        ok = isinstance(node, _NODES)
        if isinstance(node, ast.Name):
            ok = node.id in _NAMES
        elif isinstance(node, ast.Attribute):
            ok = node.attr in _ATTRS
        elif isinstance(node, ast.keyword):
            ok = node.arg == "reverse"
        elif isinstance(node, ast.Constant):
            ok = isinstance(node.value, int | float | bool)
        if not ok:
            raise ValueError(f"unexpected {type(node).__name__} in {code}")
    return tree


def evaluate(code: str, proxies: list[Any]) -> list[Any]:
    """Evaluate ``code`` with build123d's own ``ShapeList`` on the memoized elements."""
    import build123d as bd  # pyright: ignore[reportMissingImports]

    tree = _checked(code)
    namespace = {
        "_L": bd.ShapeList(proxies),
        "Axis": bd.Axis,
        "GeomType": bd.GeomType,
        "SortBy": bd.SortBy,
    }
    result = eval(compile(tree, "<hint>", "eval"), {"__builtins__": {}}, namespace)
    if isinstance(result, list):
        return list(result)
    return [result]


def index_form(obj: Any, kind: str, indices: Iterable[int]) -> str:
    method = METHOD[kind]
    return ", ".join(f".{method}()[{i}]" for i in indices)
