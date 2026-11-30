"""Selector hints in CadQuery's string selector syntax.

The grammar (``cadquery/selectors.py``, CadQuery 2.x) used here:

* ``>D`` / ``<D`` — the cluster of elements whose centre is farthest / nearest along ``D``
  (all elements; centres within 1e-4 form one cluster, chained from the cluster's first
  key);
* ``>D[n]`` / ``<D[n]`` — the n-th cluster of the planar faces / linear edges **parallel**
  to ``D`` (``>``: ascending, so ``[-1]`` is the farthest, ``[-2]`` the next; ``<``:
  descending, ``[-1]`` is the nearest);
* ``>>D[n]`` / ``<<D[n]`` — the n-th cluster of all elements (no parallel filter);
* ``|D`` parallel, ``#D`` perpendicular, ``+D`` / ``-D`` pointing along / against ``D``
  (planar faces by their normal, linear edges by their tangent; cross product / angle
  tolerance 1e-4);
* ``%TYPE`` — the geometry type (``PLANE``, ``CYLINDER``, ``LINE``, ``CIRCLE`` …);
* ``D`` is ``X`` / ``Y`` / ``Z`` or a vector ``(x,y,z)``;
* ``and`` / ``or`` / ``exc`` / ``not`` and parentheses.

Hints are chained selector calls relative to the shown object: ``.faces(">Z")``,
``.edges("|Z and >X")``, ``.faces("%CYLINDER").faces(">Z")``. The same code works on a
``Workplane`` and on a ``Shape`` (``Shape.faces(selector)``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from .hints_model import (
    PRINCIPAL,
    Candidate,
    Elem,
    Vec3,
    angle,
    cq_clusters,
    cross,
    dot,
    finalize,
    fmt_number,
    norm,
    pick_directions,
    prune,
    type_score,
)

METHOD = {"face": "faces", "edge": "edges", "vertex": "vertices"}
TOL = 1e-4  # CadQuery's selector tolerance

# limits that keep a pick interactive on big models
MAX_SUPERSETS = 40
MAX_NTH = 3
MAX_CHAIN_FILTERS = 12


@dataclass(frozen=True, slots=True)
class Atom:
    text: str
    members: frozenset[int]
    score: float
    family: str
    positional: bool
    op: str = "atom"


def _dir_text(name: str | None, v: Vec3) -> str:
    if name is not None:
        return name
    return "(" + ",".join(fmt_number(c) for c in v) + ")"


def _directions(elems: list[Elem], target: frozenset[int]) -> list[tuple[str, Vec3, float]]:
    """(text, vector, extra score) — X, Y, Z and the picked elements' own slanted
    directions."""
    out: list[tuple[str, Vec3, float]] = [(n, v, 0.0) for n, v in PRINCIPAL.items()]
    for v in pick_directions(elems, target):
        out.append((_dir_text(None, v), v, 0.6))
    return out


def _parallel(v: Vec3, d: Vec3 | None) -> bool:
    return d is not None and norm(cross(v, d)) < TOL


def _containing(clusters: list[list[int]], target: frozenset[int]) -> int | None:
    """The index of the cluster that holds all of ``target`` (None: spread over several)."""
    for i, c in enumerate(clusters):
        if target.issubset(c):
            return i
    return None


def _nth_atom(
    clusters: list[list[int]],
    target: frozenset[int],
    ops: tuple[str, str],
    dtext: str,
    base: float,
    family: str,
) -> Atom | None:
    """``>D[-k]`` / ``<D[-k]`` (k counted from the nearer end) for the cluster holding
    ``target``."""
    pos = _containing(clusters, target)
    if pos is None:
        return None
    k_top = len(clusters) - pos  # 1 = the farthest
    k_bottom = pos + 1  # 1 = the nearest
    if k_top <= k_bottom:
        op, k, side = ops[0], k_top, "top"
    else:
        op, k, side = ops[1], k_bottom, "bottom"
    if k > MAX_NTH:
        return None
    # ">Z[-1]" is a variant of ">Z" (the farthest): one family
    if k == 1:
        fam = f"ext:{'>' if side == 'top' else '<'}{dtext}"
    else:
        fam = f"{family}:{dtext}:{side}:{k}"
    return Atom(f"{op}{dtext}[-{k}]", frozenset(clusters[pos]), base + 0.3 * (k - 1), fam, True)


def positional_atoms(
    elems: list[Elem],
    universe: list[int],
    target: frozenset[int],
    dirs: list[tuple[str, Vec3, float]],
    kind: str,
) -> list[Atom]:
    """``>D``, ``<D``, ``>>D[n]``, ``>D[n]`` evaluated on ``universe`` (the n-th forms only
    for the cluster that holds the target)."""
    out: list[Atom] = []
    for dtext, v, extra in dirs:
        keyed = [(dot(elems[i].center, v), i) for i in universe]
        clusters = cq_clusters(keyed, TOL)
        if not clusters:
            continue
        out.append(Atom(f">{dtext}", frozenset(clusters[-1]), 1.0 + extra, f"ext:>{dtext}", True))
        out.append(Atom(f"<{dtext}", frozenset(clusters[0]), 1.0 + extra, f"ext:<{dtext}", True))
        pos = _containing(clusters, target)
        if pos is not None and 0 < pos < len(clusters) - 1:
            a = _nth_atom(clusters, target, (">>", "<<"), dtext, 1.8 + extra, "cnth")
            if a is not None:
                out.append(a)
        if kind != "vertex":
            par = [(k, i) for k, i in keyed if _parallel(v, elems[i].direction)]
            a = _nth_atom(cq_clusters(par, TOL), target, (">", "<"), dtext, 1.5 + extra, "pnth")
            if a is not None:
                out.append(a)
    return out


def filter_atoms(
    elems: list[Elem], universe: list[int], dirs: list[tuple[str, Vec3, float]], kind: str
) -> list[Atom]:
    """``|D``, ``#D``, ``+D``, ``-D``, ``%TYPE`` (not for vertices)."""
    if kind == "vertex":
        return []
    out: list[Atom] = []
    for dtext, v, extra in dirs:
        par, perp, plus, minus = [], [], [], []
        for i in universe:
            d = elems[i].direction
            if d is None:
                continue
            if norm(cross(v, d)) < TOL:
                par.append(i)
            a = angle(v, d)
            if abs(a - math.pi / 2) < TOL:
                perp.append(i)
            if a < TOL:
                plus.append(i)
            if angle((-v[0], -v[1], -v[2]), d) < TOL:
                minus.append(i)
        out.append(Atom(f"|{dtext}", frozenset(par), 1.2 + extra, f"par:{dtext}", False))
        out.append(Atom(f"#{dtext}", frozenset(perp), 1.3 + extra, f"perp:{dtext}", False))
        if kind == "face":
            out.append(Atom(f"+{dtext}", frozenset(plus), 1.1 + extra, f"+{dtext}", False))
            out.append(Atom(f"-{dtext}", frozenset(minus), 1.1 + extra, f"-{dtext}", False))
    types: dict[str, list[int]] = {}
    for i in universe:
        if elems[i].gtype:
            types.setdefault(elems[i].gtype, []).append(i)
    for t, members in types.items():
        out.append(Atom(f"%{t}", frozenset(members), type_score(t), f"type:{t}", False))
    return out


def _wrap(text: str) -> str:
    return f"({text})" if " " in text else text


def _combine(op: str, parts: list[Atom], target: frozenset[int], cost: float) -> Atom:
    return Atom(
        f" {op} ".join(p.text for p in parts),
        target,
        sum(p.score for p in parts) + cost,
        "&".join(p.family for p in parts),
        any(p.positional for p in parts),
        op,
    )


def _order(a: Atom) -> tuple[float, int, str]:
    """``>Z or <Z`` rather than ``<Z or >Z``."""
    return (a.score, 0 if a.text.startswith(">") else 1, a.text)


def _expressions(
    atoms: list[Atom], target: frozenset[int], universe: frozenset[int], triples: bool
) -> list[Atom]:
    """Exact single atoms and ``and`` / ``exc`` / ``not`` / ``or`` combinations of them,
    evaluated on ``universe``."""
    out = [a for a in atoms if a.members == target]
    by_members: dict[frozenset[int], Atom] = {}
    for a in sorted(atoms, key=lambda a: (a.score, a.text), reverse=True):
        if a.members:
            by_members[a.members] = a  # the best (lowest score) wins
    supersets = sorted((a for a in atoms if a.members > target), key=lambda a: (a.score, a.text))
    supersets = supersets[:MAX_SUPERSETS]
    for a, b in combinations(supersets, 2):
        if a.members & b.members == target:
            out.append(_combine("and", [a, b], target, 0.5))
    if triples and not out:
        for a, b, c in combinations(supersets[:25], 3):
            if a.members & b.members & c.members == target:
                out.append(_combine("and", [a, b, c], target, 1.0))
    for a in supersets:
        b = by_members.get(a.members - target)
        if b is not None:
            out.append(_combine("exc", [a, b], target, 1.0))
    rest = universe - target
    b = by_members.get(rest) if rest else None
    if b is not None:
        out.append(
            Atom(f"not {_wrap(b.text)}", target, b.score + 1.5, f"not:{b.family}", False, "not")
        )
    if len(target) > 1:
        for a in sorted((a for a in atoms if a.members and a.members < target), key=_order):
            b = by_members.get(target - a.members)
            if b is not None and _order(a) < _order(b):
                out.append(_combine("or", [a, b], target, 0.5))
    return out


def candidates(elems: list[Elem], target: frozenset[int], kind: str) -> list[Candidate]:
    """The exact candidates for ``target`` (indices into ``elems``), best first."""
    method = METHOD[kind]
    universe = list(range(len(elems)))
    dirs = _directions(elems, target)
    atoms = positional_atoms(elems, universe, target, dirs, kind)
    atoms += filter_atoms(elems, universe, dirs, kind)
    out: list[Candidate] = []
    for e in _expressions(atoms, target, frozenset(universe), triples=True):
        out.append(Candidate(f'.{method}("{e.text}")', target, e.score, e.family, e.op))
    # chains: a filter first, then a selector among what it kept
    if kind != "vertex":
        filters = sorted(
            (a for a in atoms if not a.positional and a.members > target),
            key=lambda a: (a.score, a.text),
        )[:MAX_CHAIN_FILTERS]
        for f in filters:
            sub = sorted(f.members)
            sub_atoms = positional_atoms(elems, sub, target, dirs, kind)
            sub_atoms += [a for a in filter_atoms(elems, sub, dirs, kind) if a.members != f.members]
            for e in _expressions(sub_atoms, target, f.members, triples=False):
                out.append(
                    Candidate(
                        f'.{method}("{f.text}").{method}("{e.text}")',
                        target,
                        f.score + e.score + 0.7,
                        f"{f.family}&{e.family}",
                        "chain",
                    )
                )
    best = prune(finalize(out, target))
    if best or len(target) == 1:
        return best
    # several picked elements with no common selector: one selector per element, or-ed
    parts: list[Candidate] = []
    for i in sorted(target):
        simple = [c for c in candidates(elems, frozenset([i]), kind) if c.op != "chain"]
        if not simple:
            return []
        parts.append(simple[0])
    texts = [_wrap(_selector_text(p.code)) for p in parts]
    code = f'.{method}("{" or ".join(texts)}")'
    return [Candidate(code, target, sum(p.score for p in parts) + 0.5 * len(parts), "", "or")]


def _selector_text(code: str) -> str:
    m = re.fullmatch(r'\.\w+\("(.*)"\)', code)
    return m.group(1) if m else code


# ---- the library side -------------------------------------------------------------------


def _is_workplane(obj: Any) -> bool:
    return hasattr(obj, "vals") and hasattr(obj, "objects")


def selector_base(obj: Any, kind: str) -> list[Any]:
    """The list a selector of ``kind`` filters, in the library's order: a Workplane's
    ``.faces()`` stack (distinct elements of all objects on the stack), a Shape's
    ``_entities`` (``TopExp.MapShapes`` order; a Shape's ``.edges()`` keeps degenerated
    edges, a Workplane's does not)."""
    if _is_workplane(obj):
        return list(getattr(obj, METHOD[kind])().vals())
    import cadquery as cq  # pyright: ignore[reportMissingImports]

    if not isinstance(obj, cq.Shape):
        raise TypeError(f"not a CadQuery object: {type(obj).__name__}")
    shape_type = {"face": "Face", "edge": "Edge", "vertex": "Vertex"}[kind]
    return [cq.Shape.cast(s) for s in obj._entities(shape_type)]


def index_base(obj: Any, kind: str) -> list[Any]:
    """The list :func:`index_form` indexes: ``.faces()`` of a Workplane, ``.Faces()`` /
    ``.Edges()`` / ``.Vertices()`` of a Shape."""
    if _is_workplane(obj):
        return list(getattr(obj, METHOD[kind])().vals())
    return list(getattr(obj, {"face": "Faces", "edge": "Edges", "vertex": "Vertices"}[kind])())


def describe(shape: Any, kind: str) -> Elem:
    """The model record of one CadQuery face / edge / vertex."""
    c = shape.Center()
    center = (c.x, c.y, c.z)
    if kind == "vertex":
        return Elem(center)
    gtype = shape.geomType()
    direction: Vec3 | None = None
    try:
        if kind == "face" and gtype == "PLANE":
            n = shape.normalAt(None)
            direction = (n.x, n.y, n.z)
        elif kind == "edge" and gtype == "LINE":
            t = shape.tangentAt()
            direction = (t.x, t.y, t.z)
    except Exception:  # a degenerated edge, a face without a usable normal
        direction = None
    return Elem(center, gtype, direction)


def memoize(shape: Any, elem: Elem) -> Any:
    """Let the library's selectors reuse the centre we already computed (``Center`` is a
    pure function of the shape; the selectors call it for every element)."""
    import cadquery as cq  # pyright: ignore[reportMissingImports]

    center = cq.Vector(*elem.center)
    shape.Center = lambda: center
    return shape


_STEP = re.compile(r'\.(?:faces|edges|vertices)\("([^"]*)"\)')
_CHAIN = re.compile(r'(?:\.(?:faces|edges|vertices)\("[^"]*"\))+')


def evaluate(code: str, proxies: list[Any]) -> list[Any]:
    """Run ``code`` (chained ``.faces("…")`` calls) through CadQuery's own selector classes
    on the memoized elements."""
    from cadquery.selectors import StringSyntaxSelector  # pyright: ignore[reportMissingImports]

    if _CHAIN.fullmatch(code) is None:
        raise ValueError(f"not a selector chain: {code}")
    steps = _STEP.findall(code)
    current: list[Any] = list(proxies)
    for text in steps:
        current = list(StringSyntaxSelector(text).filter(current))
    return current


def index_form(obj: Any, kind: str, indices: Iterable[int]) -> str:
    idx = list(indices)
    if _is_workplane(obj):
        method = METHOD[kind]
        if len(idx) == 1:
            return f".{method}()[{idx[0]}]"
        return f".{method}()[[{', '.join(map(str, idx))}]]"
    method = {"face": "Faces", "edge": "Edges", "vertex": "Vertices"}[kind]
    return ", ".join(f".{method}()[{i}]" for i in idx)
