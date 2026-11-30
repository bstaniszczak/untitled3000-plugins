"""A hand-made model of a 10 x 20 x 30 box centred at the origin, as both libraries'
selectors see it (the selector-hint generator's pure tests)."""

from __future__ import annotations

from ocp_cad_preview.backend.hints_model import Candidate, Elem

X, Y, Z = 5.0, 10.0, 15.0
BOX_FACES = [
    Elem((-X, 0, 0), "PLANE", (-1, 0, 0), 600),
    Elem((X, 0, 0), "PLANE", (1, 0, 0), 600),
    Elem((0, -Y, 0), "PLANE", (0, -1, 0), 300),
    Elem((0, Y, 0), "PLANE", (0, 1, 0), 300),
    Elem((0, 0, -Z), "PLANE", (0, 0, -1), 200),
    Elem((0, 0, Z), "PLANE", (0, 0, 1), 200),
]
BOX_EDGES = [Elem((sx * X, sy * Y, 0), "LINE", (0, 0, 1), 30) for sx in (-1, 1) for sy in (-1, 1)]
BOX_EDGES += [Elem((sx * X, 0, sz * Z), "LINE", (0, 1, 0), 20) for sx in (-1, 1) for sz in (-1, 1)]
BOX_EDGES += [Elem((0, sy * Y, sz * Z), "LINE", (1, 0, 0), 10) for sy in (-1, 1) for sz in (-1, 1)]
BOX_VERTICES = [
    Elem((sx * X, sy * Y, sz * Z)) for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)
]


def index_of(elems: list[Elem], center: tuple[float, float, float]) -> int:
    return next(i for i, e in enumerate(elems) if e.center == center)


TOP = index_of(BOX_FACES, (0, 0, Z))
BOTTOM = index_of(BOX_FACES, (0, 0, -Z))


def codes(cands: list[Candidate]) -> list[str]:
    return [c.code for c in cands]
