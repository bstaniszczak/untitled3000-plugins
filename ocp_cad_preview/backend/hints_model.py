"""Library-neutral geometry model of the selector-hint generator (standard library only).

The hint generator works in two steps:

1. **Model**: every face / edge / vertex of the shown object becomes an :class:`Elem` (the
   numbers the library's own selectors look at: the centre, the geometry type, the
   direction of a planar face / linear edge, size, radius). The per-library modules
   (``hints_cadquery``, ``hints_build123d``) enumerate candidate selectors and evaluate
   them on this model with the *library's* semantics (CadQuery's chained clustering
   tolerance, build123d's rounded group keys …) — cheap, hundreds of candidates per pick.
2. **Verification**: the best candidates are evaluated by the library itself on the
   object's sub-shapes; only those whose result is exactly the picked set are returned.

This module holds the shared pieces: the records, vector helpers, clustering and the
formatting of directions. It never imports OCP.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Vec3 = tuple[float, float, float]

PRINCIPAL: dict[str, Vec3] = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}

MAX_HINTS = 5


@dataclass(frozen=True, slots=True)
class Elem:
    """One face / edge / vertex as the library's selectors see it.

    ``direction``: the vector the library's direction filters test — the normal of a planar
    face, the tangent of a linear edge; None for anything else (curved faces / edges,
    vertices). ``size``: area of a face, length of an edge. ``radius``: of a circular edge
    (None otherwise).
    """

    center: Vec3
    gtype: str = ""
    direction: Vec3 | None = None
    size: float | None = None
    radius: float | None = None


@dataclass(frozen=True, slots=True)
class Candidate:
    """A selector candidate: ``code`` (relative to the shown object), the element indices it
    selects on the model, a complexity ``score`` (lower = simpler / more robust) and a
    ``family`` (candidates of one family are variants of one idea; only the best is kept)
    and the combinator ``op`` that made it.
    """

    code: str
    members: frozenset[int]
    score: float
    family: str = ""
    op: str = "atom"  # "atom" | "and" | "or" | "exc" | "not" | "chain"


# ---- vectors ----------------------------------------------------------------------------


def dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def norm(a: Vec3) -> float:
    return math.sqrt(dot(a, a))


def normalized(a: Vec3) -> Vec3:
    n = norm(a)
    if n == 0.0:
        return a
    return (a[0] / n, a[1] / n, a[2] / n)


def angle(a: Vec3, b: Vec3) -> float:
    """The angle between two vectors (0 … pi)."""
    return math.atan2(norm(cross(a, b)), dot(a, b))


def principal_name(v: Vec3, tol: float = 1e-9) -> str | None:
    """``"X"`` / ``"Y"`` / ``"Z"`` when ``v`` is parallel to a principal axis (either sense)."""
    u = normalized(v)
    for name, axis in PRINCIPAL.items():
        if norm(cross(u, axis)) < tol:
            return name
    return None


def nice_direction(v: Vec3) -> Vec3:
    """A short spelling of the direction of ``v``: a small integer triple when ``v`` is
    (within 1e-9 rad) parallel to one, e.g. ``(1, 0, 1)``; otherwise the unit vector rounded
    to 6 decimals. The result points the same way as ``v``.
    """
    u = normalized(v)
    biggest = max(abs(c) for c in u)
    if biggest == 0.0:
        return u
    for scale in range(1, 11):
        # the largest component becomes `scale`
        k = scale / biggest
        c = (float(round(u[0] * k)), float(round(u[1] * k)), float(round(u[2] * k)))
        if norm(c) > 0.0 and angle(c, u) < 1e-9:
            return c
    return (round(u[0], 6), round(u[1], 6), round(u[2], 6))


def fmt_number(x: float) -> str:
    """``1.0`` → ``"1"``, ``-0.5`` → ``"-0.5"``, never exponent notation."""
    if x == int(x):
        return str(int(x))
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def fmt_vec(v: Vec3) -> str:
    return "(" + ", ".join(fmt_number(c) for c in v) + ")"


# ---- clustering -------------------------------------------------------------------------


def cq_clusters(keyed: list[tuple[float, int]], tol: float = 1e-4) -> list[list[int]]:
    """CadQuery's ``_NthSelector.cluster``: sort by key (stable), start a new cluster when a
    key is more than ``tol`` above the *first* key of the current cluster."""
    if not keyed:
        return []
    ordered = sorted(keyed, key=lambda kv: kv[0])
    clusters: list[list[int]] = [[]]
    start = ordered[0][0]
    for key, idx in ordered:
        if abs(key - start) <= tol:
            clusters[-1].append(idx)
        else:
            clusters.append([idx])
            start = key
    return clusters


def rounded_groups(keyed: list[tuple[float, int]], digits: int = 6) -> list[list[int]]:
    """build123d's ``GroupBy`` for numeric keys: ``round(key, digits)``, sorted ascending,
    equal rounded keys form one group."""
    groups: list[list[int]] = []
    last: float | None = None
    for key, idx in sorted(((round(k, digits), i) for k, i in keyed), key=lambda kv: kv[0]):
        if last is None or key != last:
            groups.append([idx])
            last = key
        else:
            groups[-1].append(idx)
    return groups


def group_position(groups: list[list[int]], members: frozenset[int]) -> int | None:
    """The index of the group that is exactly ``members`` (None when there is none)."""
    for i, g in enumerate(groups):
        if len(g) == len(members) and members.issuperset(g):
            return i
    return None


def type_score(gtype: str) -> float:
    """A geometry-type filter is the natural selector for a curved element (the cylinder
    of a hole) and a weak one for a plane / line (most elements are)."""
    return 1.3 if gtype in ("PLANE", "LINE") else 0.9


def pick_directions(elems: list[Elem], picked: frozenset[int], limit: int = 3) -> list[Vec3]:
    """Non-principal directions of the picked elements (a slanted face's normal, a slanted
    edge's tangent) — extra axes worth trying besides X / Y / Z."""
    out: list[Vec3] = []
    for i in sorted(picked):
        d = elems[i].direction
        if d is None or principal_name(d) is not None:
            continue
        nd = nice_direction(d)
        if all(norm(cross(normalized(nd), normalized(o))) > 1e-9 for o in out):
            out.append(nd)
        if len(out) >= limit:
            break
    return out


def finalize(candidates: list[Candidate], target: frozenset[int]) -> list[Candidate]:
    """Exact matches only, best score first, one per code and per family. A family is
    ``"a&b"`` for a combination of the ideas ``a`` and ``b``: once ``a`` (or ``a&b``) is
    kept, the combinations that contain all of its ideas are redundant and dropped."""
    seen_codes: set[str] = set()
    kept: list[frozenset[str]] = []
    out: list[Candidate] = []
    for c in sorted(candidates, key=lambda c: (c.score, len(c.code), c.code)):
        if c.members != target or c.code in seen_codes:
            continue
        if c.family:
            parts = frozenset(c.family.split("&"))
            if any(k <= parts for k in kept):
                continue
            kept.append(parts)
        seen_codes.add(c.code)
        out.append(c)
    return out


# how many hints of one combinator a pick shows (combinations crowd out the plain ones)
PER_OP = {"atom": MAX_HINTS, "and": 2, "or": 1, "exc": 1, "not": 1, "chain": 2}
SCORE_MARGIN = 1.8  # hints much more complex than the best one are noise


def prune(ranked: list[Candidate], per_op: dict[str, int] | None = None) -> list[Candidate]:
    """Keep the hints close to the best one, a few per combinator."""
    if not ranked:
        return []
    per_op = PER_OP if per_op is None else per_op
    limit = ranked[0].score + SCORE_MARGIN
    used: dict[str, int] = {}
    out: list[Candidate] = []
    for c in ranked:
        if c.score > limit:
            break
        if used.get(c.op, 0) >= per_op.get(c.op, 1):
            continue
        used[c.op] = used.get(c.op, 0) + 1
        out.append(c)
    return out
