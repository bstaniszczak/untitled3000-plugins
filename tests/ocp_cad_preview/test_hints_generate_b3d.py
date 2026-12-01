"""build123d selector candidates on hand-made models (no OCP), the index form and the
check of the code that is evaluated."""

from __future__ import annotations

import pytest

from ocp_cad_preview.backend import hints_build123d as b3d
from ocp_cad_preview.backend.hints_model import Elem

from .box_model import BOTTOM, BOX_EDGES, BOX_FACES, BOX_VERTICES, TOP, X, Y, Z, codes, index_of


def test_b3d_box_top_face() -> None:
    got = codes(b3d.candidates(BOX_FACES, frozenset([TOP]), "face"))
    assert got[0] == ".faces().sort_by(Axis.Z)[-1]"


def test_b3d_box_top_and_bottom() -> None:
    got = codes(b3d.candidates(BOX_FACES, frozenset([TOP, BOTTOM]), "face"))
    assert got[0] == ".faces().filter_by(Axis.Z)"


def test_b3d_box_edge_and_corner() -> None:
    edge = index_of(BOX_EDGES, (X, 0, Z))
    got = codes(b3d.candidates(BOX_EDGES, frozenset([edge]), "edge"))
    assert got[0] in (
        ".edges().group_by(Axis.X)[-1].sort_by(Axis.Z)[-1]",
        ".edges().group_by(Axis.Z)[-1].sort_by(Axis.X)[-1]",
    )
    corner = index_of(BOX_VERTICES, (X, Y, Z))
    got = codes(b3d.candidates(BOX_VERTICES, frozenset([corner]), "vertex"))
    assert len(got) == 1  # the six orders of one idea are one hint
    assert got[0].startswith(".vertices().group_by(")


def test_b3d_ties_never_give_sort_by() -> None:
    # two faces at the same height: sort_by(Axis.Z)[-1] would pick one arbitrarily
    faces = [
        Elem((0, 0, 1), "PLANE", (0, 0, 1)),
        Elem((5, 0, 1), "PLANE", (0, 0, 1)),
        Elem((0, 0, 0), "PLANE", (0, 0, -1)),
    ]
    got = codes(b3d.candidates(faces, frozenset([0]), "face"))
    assert not any(c.startswith(".faces().sort_by(Axis.Z)") for c in got)
    assert ".faces().group_by(Axis.Z)[-1]" in codes(
        b3d.candidates(faces, frozenset([0, 1]), "face")
    )


def test_b3d_radius_of_circles() -> None:
    edges = [
        Elem((0, 0, 0), "CIRCLE", None, 6.28, 1.0),
        Elem((0, 0, 0), "CIRCLE", None, 12.56, 2.0),
        Elem((0, 0, 0), "LINE", (1, 0, 0), 5.0),
    ]
    got = codes(b3d.candidates(edges, frozenset([1]), "edge"))
    assert any("SortBy.RADIUS" in c or "SortBy.LENGTH" in c for c in got)


def test_b3d_index_form() -> None:
    assert b3d.index_form(object(), "face", [7]) == ".faces()[7]"
    assert b3d.index_form(object(), "edge", [1, 2]) == ".edges()[1], .edges()[2]"


@pytest.mark.parametrize(
    "code",
    [
        ".faces().sort_by(Axis.Z)[-1]",
        ".edges().filter_by(GeomType.CIRCLE, reverse=True).group_by(SortBy.RADIUS)[0]",
        ".faces().sort_by(Axis((0, 0, 0), (1, 0, -1.5)))[-1]",
    ],
)
def test_b3d_code_check_accepts_our_vocabulary(code: str) -> None:
    b3d._checked(code)


@pytest.mark.parametrize(
    "code",
    [
        ".faces().__class__",
        ".faces().sort_by(__import__('os'))",
        ".faces().sort_by(lambda f: 1)",
        "x.faces()",
        ".faces().filter_by(Axis.Z, key=1)",
        ".faces().sort_by('Z')",
    ],
)
def test_b3d_code_check_rejects_anything_else(code: str) -> None:
    with pytest.raises((ValueError, SyntaxError)):
        b3d._checked(code)
