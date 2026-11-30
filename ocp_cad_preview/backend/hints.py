"""Selector hints for picked faces / edges / vertices (the backend's ``pick`` method).

A double click on a face in the 3D preview should tell the user how to select exactly that
face in the script: ``.faces(">Z")`` (CadQuery) or ``.faces().sort_by(Axis.Z)[-1]``
(build123d). :func:`selector_hints` returns such expressions — **only verified ones**: each
is evaluated by the library on the shown object and kept only when its result is exactly
the picked set (same elements by ``IsSame``, same count, nothing extra). :func:`index_form`
gives the index expression that always works but breaks when the model changes.

How (see ``hints_model``): the object's elements are described once (centre, geometry
type, direction, size — cached per object), the per-library modules enumerate candidates
on that model with the library's semantics, and the best ones are then run through the
library's own selector code on the object's elements (their centres memoized, everything
else computed by the library). Verification stops after :data:`VERIFY_BUDGET` seconds
once at least one hint is verified.

Codes are suffixes of the shown object's expression (``result`` + ``.faces(">Z")``).
``index_form`` for several elements of a library without multi-indexing (build123d, a
CadQuery ``Shape``) is several suffixes separated by ``", "``.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from . import hints_build123d, hints_cadquery
from .hints_model import MAX_HINTS, Elem

KINDS = ("face", "edge", "vertex")
VERIFY_BUDGET = 0.15  # seconds
MAX_VERIFY = 24  # candidates evaluated at most per pick
CACHE_SIZE = 8

_LIBS: dict[str, Any] = {"cadquery": hints_cadquery, "build123d": hints_build123d}


def _lib(library: str) -> Any:
    try:
        return _LIBS[library]
    except KeyError:
        raise ValueError(f"unknown library: {library!r}") from None


def _check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown kind: {kind!r}")


def _wrapped(shape: Any) -> Any:
    """The ``TopoDS_Shape`` of a library wrapper or of a bare OCP shape."""
    return getattr(shape, "wrapped", shape)


def _signature(obj: Any) -> Any:
    """Changes when the object's geometry changes (a builder / object edited in the
    console keeps its identity)."""
    try:
        if hasattr(obj, "vals") and hasattr(obj, "objects"):  # a CadQuery Workplane
            return tuple(hash(_wrapped(v)) for v in obj.vals() if hasattr(v, "wrapped"))
        return hash(_wrapped(obj))
    except Exception:
        return None


class _ShapeIndex:
    """``TopoDS_Shape`` → position in a list (``IsSame``: same TShape and location,
    orientation ignored), with an ``IsPartner`` fallback (a located copy of the object)."""

    def __init__(self, shapes: list[Any]) -> None:
        self._shapes = [_wrapped(s) for s in shapes]
        self._buckets: dict[int, list[int]] = {}
        for i, s in enumerate(self._shapes):
            self._buckets.setdefault(hash(s), []).append(i)

    def find(self, shape: Any) -> int | None:
        s = _wrapped(shape)
        for i in self._buckets.get(hash(s), ()):
            if self._shapes[i].IsSame(s):
                return i
        for test in ("IsSame", "IsPartner"):  # a hash that differs by orientation; a copy
            for i, mine in enumerate(self._shapes):
                if getattr(mine, test)(s):
                    return i
        return None


@dataclass
class _Entry:
    obj: Any
    signature: Any
    proxies: list[Any]
    elems: list[Elem]
    index: _ShapeIndex
    ids: dict[int, int] = field(default_factory=dict)
    index_lookup: _ShapeIndex | None = None


_cache: OrderedDict[tuple[int, str, str], _Entry] = OrderedDict()


def clear_cache() -> None:
    """Forget the described objects (call when a run replaces the shown objects)."""
    _cache.clear()


def _entry(obj: Any, library: str, kind: str) -> _Entry:
    key = (id(obj), library, kind)
    sig = _signature(obj)
    entry = _cache.get(key)
    if entry is not None and entry.obj is obj and entry.signature == sig:
        _cache.move_to_end(key)
        return entry
    lib = _lib(library)
    base = lib.selector_base(obj, kind)
    elems = [lib.describe(s, kind) for s in base]
    proxies = [lib.memoize(s, e) for s, e in zip(base, elems, strict=True)]
    entry = _Entry(obj, sig, proxies, elems, _ShapeIndex(base))
    entry.ids = {id(p): i for i, p in enumerate(proxies)}
    _cache[key] = entry
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return entry


def warm(obj: Any, library: str, kinds: tuple[str, ...] = KINDS) -> None:
    """Describe ``obj`` ahead of the first pick (optional; the first pick does it too)."""
    for kind in kinds:
        _entry(obj, library, kind)


def _result_indices(entry: _Entry, result: list[Any]) -> list[int] | None:
    out: list[int] = []
    for r in result:
        i = entry.ids.get(id(r))
        if i is None:
            i = entry.index.find(r)  # a new wrapper of one of our elements
            if i is None:
                return None
        out.append(i)
    return out


def verify(entry: _Entry, library: str, code: str, target: frozenset[int]) -> bool:
    """Is ``code``, evaluated by the library, exactly ``target``?"""
    try:
        result = _lib(library).evaluate(code, entry.proxies)
    except Exception:
        return False
    found = _result_indices(entry, result)
    return found is not None and len(found) == len(target) and frozenset(found) == target


def selector_hints(obj: Any, library: str, kind: str, shapes: list[Any]) -> list[dict]:
    """Verified selector expressions for the picked ``shapes`` (OCP sub-shapes of ``obj``
    or library wrappers of them), simplest first: ``[{code, library, count}]``. Empty when
    nothing verifies or a shape is not part of ``obj``."""
    _check_kind(kind)
    if not shapes:
        return []
    lib = _lib(library)
    entry = _entry(obj, library, kind)
    picked: list[int] = []
    for s in shapes:
        i = entry.index.find(s)
        if i is None:
            return []
        picked.append(i)
    target = frozenset(picked)
    start = time.perf_counter()
    out: list[dict] = []
    slowest = 0.0  # the library's evaluation time grows with the model: predict the next one
    for tried, cand in enumerate(lib.candidates(entry.elems, target, kind)):
        if len(out) >= MAX_HINTS or tried >= MAX_VERIFY:
            break
        before = time.perf_counter()
        if out and before - start + slowest > VERIFY_BUDGET:
            break
        if verify(entry, library, cand.code, target):
            out.append({"code": cand.code, "library": library, "count": len(target)})
        slowest = max(slowest, time.perf_counter() - before)
    return out


def element_indices(obj: Any, library: str, kind: str, shapes: list[Any]) -> list[int | None]:
    """Positions of ``shapes`` in the list :func:`index_form` indexes (None: not found)."""
    _check_kind(kind)
    entry = _entry(obj, library, kind)
    if entry.index_lookup is None:
        entry.index_lookup = _ShapeIndex(_lib(library).index_base(obj, kind))
    return [entry.index_lookup.find(s) for s in shapes]


def index_form(obj: Any, library: str, kind: str, indices: list[int]) -> str:
    """The index expression of ``indices`` (positions in ``.faces()`` / ``.edges()`` /
    ``.vertices()`` of ``obj``; a CadQuery ``Shape``: ``.Faces()`` …): CadQuery
    ``.faces()[7]`` / ``.faces()[[3, 7]]``, build123d ``.faces()[7]``."""
    _check_kind(kind)
    return _lib(library).index_form(obj, kind, indices)
