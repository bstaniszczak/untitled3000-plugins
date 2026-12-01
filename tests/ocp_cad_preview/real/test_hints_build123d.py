"""Selector hints on real build123d models (run with a Python that has build123d; skipped
otherwise). Every returned hint is evaluated again here by build123d on the shown object
and must select exactly the picked elements; the index form too."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

bd = pytest.importorskip("build123d")

from ocp_cad_preview.backend import hints  # noqa: E402

KINDS = {"face": "faces", "edge": "edges", "vertex": "vertices"}
NAMES = {"Axis": bd.Axis, "GeomType": bd.GeomType, "SortBy": bd.SortBy}


def elements(obj: Any, kind: str) -> list[Any]:
    return list(getattr(obj, KINDS[kind])())


def as_list(result: Any) -> list[Any]:
    if isinstance(result, list | tuple):
        return [x for r in result for x in as_list(r)]
    return [result]


def same_set(got: list[Any], picked: list[Any]) -> bool:
    return len(got) == len(picked) and all(any(g.is_same(p) for g in got) for p in picked)


def run(obj: Any, code: str) -> Any:
    return eval("obj" + code, {**NAMES, "obj": obj})


def check(obj: Any, kind: str, pick: Callable[[list[Any]], list[Any]]) -> list[str]:
    """Pick, ask for hints, re-evaluate every hint and the index form with build123d."""
    picked = pick(elements(obj, kind))
    assert picked, "the test picked nothing"
    found = hints.selector_hints(obj, "build123d", kind, [p.wrapped for p in picked])
    for h in found:
        assert h["library"] == "build123d"
        assert h["count"] == len(picked)
        got = as_list(run(obj, h["code"]))
        assert same_set(got, picked), (h["code"], len(got))
    indices = hints.element_indices(obj, "build123d", kind, [p.wrapped for p in picked])
    assert None not in indices
    form = hints.index_form(obj, "build123d", kind, indices)  # type: ignore[arg-type]
    got = as_list([run(obj, part) for part in form.split(", ")])
    assert same_set(got, picked), form
    return [h["code"] for h in found]


def top(axis: str = "Z") -> Callable[[list[Any]], list[Any]]:
    return lambda items: [max(items, key=lambda s: getattr(s.center(), axis))]


def bottom(axis: str = "Z") -> Callable[[list[Any]], list[Any]]:
    return lambda items: [min(items, key=lambda s: getattr(s.center(), axis))]


@pytest.fixture(autouse=True)
def fresh_cache() -> None:
    hints.clear_cache()


@pytest.fixture(scope="module")
def box() -> Any:
    return bd.Box(10, 20, 30)


@pytest.fixture(scope="module")
def plate() -> Any:
    """A plate with a hole and filleted vertical edges."""
    p = bd.Box(20, 20, 5) - bd.Cylinder(2, 5)
    return bd.fillet(p.edges().filter_by(bd.Axis.Z), 1)


def test_box_top_bottom_sides(box: Any) -> None:
    assert check(box, "face", top())[0] == ".faces().sort_by(Axis.Z)[-1]"
    assert check(box, "face", bottom())[0] == ".faces().sort_by(Axis.Z)[0]"
    assert check(box, "face", top("X"))[0] == ".faces().sort_by(Axis.X)[-1]"
    assert check(box, "face", bottom("Y"))[0] == ".faces().sort_by(Axis.Y)[0]"


def test_box_opposite_faces(box: Any) -> None:
    got = check(box, "face", lambda fs: [*top()(fs), *bottom()(fs)])
    assert got[0] == ".faces().filter_by(Axis.Z)"


def test_box_edges_and_vertices(box: Any) -> None:
    got = check(box, "edge", lambda es: [e for e in es if e.center().Z > 14 and e.center().X > 4])
    assert got[0] in (
        ".edges().group_by(Axis.X)[-1].sort_by(Axis.Z)[-1]",
        ".edges().group_by(Axis.Z)[-1].sort_by(Axis.X)[-1]",
    )
    vertical = check(box, "edge", lambda es: [e for e in es if abs(e.tangent_at(0).Z) > 0.5])
    assert vertical[0] == ".edges().filter_by(Axis.Z)"
    corner = check(box, "vertex", lambda vs: [v for v in vs if min(v.X, v.Y, v.Z) > 0])
    assert len(corner) == 1
    top_ring = check(box, "edge", lambda es: [e for e in es if e.center().Z > 14])
    assert top_ring[0] == ".edges().group_by(Axis.Z)[-1]"


def test_cylinder_caps_and_side() -> None:
    cyl = bd.Cylinder(3, 10)
    assert check(cyl, "face", top())[0] == ".faces().sort_by(Axis.Z)[-1]"
    assert check(cyl, "face", bottom())[0] == ".faces().sort_by(Axis.Z)[0]"
    side = check(cyl, "face", lambda fs: [f for f in fs if f.geom_type == bd.GeomType.CYLINDER])
    assert side[0] == ".faces().filter_by(GeomType.CYLINDER)"
    assert check(cyl, "edge", top())[0] == ".edges().sort_by(Axis.Z)[-1]"


def test_fillets_and_hole(plate: Any) -> None:
    cylinders = [f for f in elements(plate, "face") if f.geom_type == bd.GeomType.CYLINDER]
    fillets = [f for f in cylinders if f.area < 30]
    assert len(fillets) == 4
    assert check(plate, "face", lambda fs: fillets[:1])
    assert check(plate, "face", lambda fs: fillets)
    assert check(plate, "face", lambda fs: [f for f in cylinders if f.area > 30])
    hole_top = check(
        plate,
        "edge",
        lambda es: [
            e
            for e in es
            if e.geom_type == bd.GeomType.CIRCLE and e.radius > 1.5 and e.center().Z > 0
        ],
    )
    assert hole_top


def test_a_face_only_the_index_selects() -> None:
    plate = bd.Box(70, 70, 5) - [
        bd.Pos(x, y) * bd.Cylinder(1, 5) for x in range(-30, 31, 10) for y in range(-30, 31, 10)
    ]
    walls = [f for f in elements(plate, "face") if f.geom_type == bd.GeomType.CYLINDER]
    middle = min(
        walls, key=lambda f: abs(f.center(bd.CenterOf.MASS).X) + abs(f.center(bd.CenterOf.MASS).Y)
    )
    assert check(plate, "face", lambda fs: [middle]) == []


def test_nth_and_slanted_faces() -> None:
    steps = bd.Box(30, 30, 10) + bd.Pos(0, 0, 7.5) * bd.Box(20, 20, 5)
    steps += bd.Pos(0, 0, 12.5) * bd.Box(10, 10, 5)
    ups = sorted(
        (f for f in elements(steps, "face") if f.normal_at().Z > 0.5), key=lambda f: f.center().Z
    )
    assert check(steps, "face", lambda fs: ups[1:2])
    cube = bd.Box(10, 10, 10)
    chamfered = bd.chamfer(cube.edges().group_by(bd.Axis.Z)[-1].sort_by(bd.Axis.X)[-1], 3)
    slanted = check(chamfered, "face", lambda fs: [f for f in fs if 0.5 < f.normal_at().X < 0.9])
    assert ".faces().sort_by(Axis((0, 0, 0), (1, 0, 1)))[-1]" in slanted


def test_sketch_edges() -> None:
    with bd.BuildSketch() as sk:
        bd.Rectangle(10, 5)
        bd.Circle(1, mode=bd.Mode.SUBTRACT)
    s = sk.sketch
    circle = check(s, "edge", lambda es: [e for e in es if e.geom_type == bd.GeomType.CIRCLE])
    assert circle[0] == ".edges().filter_by(GeomType.CIRCLE)"
    assert check(s, "edge", top("Y"))[0] == ".edges().sort_by(Axis.Y)[-1]"


def test_a_compound_of_two_parts() -> None:
    two = bd.Compound([bd.Box(1, 1, 1), bd.Pos(5, 0, 0) * bd.Box(1, 1, 2)])
    assert check(two, "face", top())[0] == ".faces().sort_by(Axis.Z)[-1]"


def test_not_part_of_the_object(box: Any) -> None:
    other = bd.Sphere(3).faces()[0]
    assert hints.selector_hints(box, "build123d", "face", [other.wrapped]) == []


def test_interactive_on_a_big_model() -> None:
    """About 2000 faces: describing the model is done once (cached), a pick is fast."""
    plate = bd.Box(500, 500, 10) - [
        bd.Pos(x, y) * bd.Cylinder(2, 10)
        for x in range(-225, 226, 25)
        for y in range(-225, 226, 25)
    ]
    plate += [
        bd.Pos(x + 12, y + 12, 7) * bd.Box(4, 4, 4)
        for x in range(-237, 226, 25)
        for y in range(-237, 226, 25)
    ]
    faces = elements(plate, "face")
    assert len(faces) > 1500
    hints.warm(plate, "build123d", ("face",))
    start = time.perf_counter()
    got = check(plate, "face", bottom())
    elapsed = time.perf_counter() - start
    assert got[0] == ".faces().sort_by(Axis.Z)[0]"
    assert elapsed < 1.5, elapsed  # ~0.1 s on a desktop; generous for CI runners
