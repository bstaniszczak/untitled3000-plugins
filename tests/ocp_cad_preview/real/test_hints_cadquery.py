"""Selector hints on real CadQuery models (run with a Python that has CadQuery; skipped
otherwise). Every returned hint is evaluated again here by CadQuery on the shown object
and must select exactly the picked elements; the index form too."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

cq = pytest.importorskip("cadquery")

from ocp_cad_preview.backend import hints  # noqa: E402

KINDS = {"face": "faces", "edge": "edges", "vertex": "vertices"}


def elements(obj: Any, kind: str) -> list[Any]:
    """The elements as the index form counts them."""
    if isinstance(obj, cq.Workplane):
        return getattr(obj, KINDS[kind])().vals()
    return getattr(obj, KINDS[kind].capitalize())()


def as_list(result: Any) -> list[Any]:
    if isinstance(result, cq.Workplane):
        return result.vals()
    if isinstance(result, list | tuple):
        return [x for r in result for x in as_list(r)]
    if result.ShapeType() == "Compound":
        return list(result)
    return [result]


def same_set(got: list[Any], picked: list[Any]) -> bool:
    return len(got) == len(picked) and all(any(g.isSame(p) for g in got) for p in picked)


def check(
    obj: Any, kind: str, pick: Callable[[list[Any]], list[Any]], *, shapes: Any = None
) -> list[str]:
    """Pick, ask for hints, re-evaluate every hint and the index form with CadQuery."""
    picked = pick(elements(obj, kind))
    assert picked, "the test picked nothing"
    found = hints.selector_hints(obj, "cadquery", kind, shapes or [p.wrapped for p in picked])
    for h in found:
        assert h["library"] == "cadquery"
        assert h["count"] == len(picked)
        got = as_list(eval("obj" + h["code"]))
        assert same_set(got, picked), (h["code"], len(got))
    indices = hints.element_indices(obj, "cadquery", kind, [p.wrapped for p in picked])
    assert None not in indices
    form = hints.index_form(obj, "cadquery", kind, indices)  # type: ignore[arg-type]
    parts = [form] if "[[" in form else form.split(", ")  # several suffixes: a Shape's lists
    got = as_list([eval("obj" + part) for part in parts])
    assert same_set(got, picked), form
    return [h["code"] for h in found]


def top(axis: str = "z") -> Callable[[list[Any]], list[Any]]:
    return lambda items: [max(items, key=lambda s: getattr(s.Center(), axis))]


def bottom(axis: str = "z") -> Callable[[list[Any]], list[Any]]:
    return lambda items: [min(items, key=lambda s: getattr(s.Center(), axis))]


@pytest.fixture(autouse=True)
def fresh_cache() -> None:
    hints.clear_cache()


@pytest.fixture(scope="module")
def box() -> Any:
    return cq.Workplane().box(10, 20, 30)


@pytest.fixture(scope="module")
def plate() -> Any:
    """A plate with a hole and filleted vertical edges."""
    return cq.Workplane().box(20, 20, 5).faces(">Z").workplane().hole(4).edges("|Z").fillet(1)


def test_box_top_bottom_sides(box: Any) -> None:
    assert check(box, "face", top())[0] == '.faces(">Z")'
    assert check(box, "face", bottom())[0] == '.faces("<Z")'
    assert check(box, "face", top("x"))[0] == '.faces(">X")'
    assert check(box, "face", bottom("y"))[0] == '.faces("<Y")'


def test_box_opposite_faces(box: Any) -> None:
    got = check(box, "face", lambda fs: [*top()(fs), *bottom()(fs)])
    assert got[0] == '.faces("|Z")'
    assert '.faces(">Z or <Z")' in got


def test_box_edges_and_vertices(box: Any) -> None:
    got = check(box, "edge", lambda es: [e for e in es if e.Center().z > 14 and e.Center().x > 4])
    assert got[0] == '.edges(">X and >Z")'
    assert check(box, "edge", lambda es: [e for e in es if e.tangentAt().z > 0.5])[0] == (
        '.edges("|Z")'
    )
    corner = check(box, "vertex", lambda vs: [v for v in vs if min(v.toTuple()) > 0])
    assert corner == ['.vertices(">X and >Y and >Z")']


def test_cylinder_caps_and_side() -> None:
    cyl = cq.Workplane().cylinder(10, 3)
    assert check(cyl, "face", top())[0] == '.faces(">Z")'
    assert check(cyl, "face", bottom())[0] == '.faces("<Z")'
    assert check(cyl, "face", lambda fs: [f for f in fs if f.geomType() == "CYLINDER"])[0] == (
        '.faces("%CYLINDER")'
    )
    assert check(cyl, "edge", top())[0] == '.edges(">Z")'


def test_fillets_and_hole(plate: Any) -> None:
    fillets = [f for f in elements(plate, "face") if f.geomType() == "CYLINDER" and f.Area() < 30]
    assert len(fillets) == 4
    assert check(plate, "face", lambda fs: fillets[:1])
    assert check(plate, "face", lambda fs: fillets)
    assert check(
        plate, "face", lambda fs: [f for f in fs if f.geomType() == "CYLINDER" and f.Area() > 30]
    )
    assert check(
        plate,
        "edge",
        lambda es: [
            e for e in es if e.geomType() == "CIRCLE" and e.radius() > 1.5 and e.Center().z > 0
        ],
    )
    # the filleted vertical edges' arcs at the top
    arcs = check(
        plate,
        "edge",
        lambda es: [
            e for e in es if e.geomType() == "CIRCLE" and e.radius() < 1.5 and e.Center().z > 0
        ],
    )
    assert arcs


def test_a_face_only_the_index_selects() -> None:
    """The wall of a hole in the middle of a 7 x 7 grid: no direction, no type, no short n-th
    selector picks it alone — no hints, the index form still works."""
    grid = cq.Workplane().box(70, 70, 5).faces(">Z").workplane().rarray(10, 10, 7, 7).hole(2)
    walls = [f for f in elements(grid, "face") if f.geomType() == "CYLINDER"]
    middle = min(walls, key=lambda f: abs(f.Center().x) + abs(f.Center().y))
    assert check(grid, "face", lambda fs: [middle]) == []


def test_nth_and_slanted_faces() -> None:
    steps = (
        cq.Workplane().box(30, 30, 10).faces(">Z").workplane().rect(20, 20).extrude(5)
        .faces(">Z").workplane().rect(10, 10).extrude(5)
    )  # fmt: skip
    ups = sorted(
        (f for f in elements(steps, "face") if f.normalAt().z > 0.5), key=lambda f: f.Center().z
    )
    assert '.faces(">Z[-2]")' in check(steps, "face", lambda fs: ups[1:2])
    chamfered = cq.Workplane().box(10, 10, 10).edges(">Z and >X").chamfer(3)
    slanted = check(chamfered, "face", lambda fs: [f for f in fs if 0.5 < f.normalAt().x < 0.9])
    assert '.faces(">(1,0,1)")' in slanted


def test_several_unrelated_faces(box: Any) -> None:
    got = check(box, "face", lambda fs: [*top()(fs), *top("x")(fs)])
    assert got == ['.faces(">X or >Z")']


def test_a_shape_not_a_workplane(box: Any) -> None:
    solid = box.val()
    assert check(solid, "face", top())[0] == '.faces(">Z")'
    assert check(solid, "face", lambda fs: [*top()(fs), *top("x")(fs)])


def test_a_located_copy_of_the_shown_object(box: Any) -> None:
    """Picks of a moved copy (an assembly part shown at its location) map back by
    IsPartner; the hint is relative to the shown object."""
    moved = box.val().moved(cq.Location(cq.Vector(100, 0, 0)))
    shown_top = top()(elements(box, "face"))
    copy_top = [f for f in moved.Faces() if f.wrapped.IsPartner(shown_top[0].wrapped)]
    got = check(box, "face", lambda fs: shown_top, shapes=[f.wrapped for f in copy_top])
    assert got[0] == '.faces(">Z")'


def test_not_part_of_the_object(box: Any) -> None:
    other = cq.Workplane().sphere(3).faces().vals()[0]
    assert hints.selector_hints(box, "cadquery", "face", [other.wrapped]) == []


def test_interactive_on_a_big_model() -> None:
    """About 2000 faces: describing the model is done once (cached), a pick is fast."""
    w = cq.Workplane().box(500, 500, 10).faces(">Z").workplane().rarray(12, 12, 40, 40).hole(4)
    w = w.edges("|Z").fillet(0.5)
    faces = elements(w, "face")
    assert len(faces) > 1500
    hints.warm(w, "cadquery", ("face",))
    start = time.perf_counter()
    got = check(w, "face", top())
    elapsed = time.perf_counter() - start
    assert got[0] == '.faces(">Z")'
    assert elapsed < 1.0, elapsed  # ~0.05 s on a desktop; generous for CI runners
