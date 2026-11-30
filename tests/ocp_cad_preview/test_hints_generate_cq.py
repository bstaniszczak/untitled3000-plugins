"""CadQuery selector candidates on hand-made models (no OCP) and the index forms."""

from __future__ import annotations

from typing import ClassVar

from ocp_cad_preview.backend import hints_cadquery as cq
from ocp_cad_preview.backend.hints_model import Elem

from .box_model import BOTTOM, BOX_EDGES, BOX_FACES, BOX_VERTICES, TOP, X, Y, Z, codes, index_of


def test_cq_box_top_face() -> None:
    got = codes(cq.candidates(BOX_FACES, frozenset([TOP]), "face"))
    assert got[0] == '.faces(">Z")'
    assert '.faces("+Z")' in got


def test_cq_box_top_and_bottom() -> None:
    got = codes(cq.candidates(BOX_FACES, frozenset([TOP, BOTTOM]), "face"))
    assert got[0] == '.faces("|Z")'
    assert '.faces(">Z or <Z")' in got


def test_cq_box_edge_and_corner() -> None:
    edge = index_of(BOX_EDGES, (X, 0, Z))
    assert codes(cq.candidates(BOX_EDGES, frozenset([edge]), "edge"))[0] == '.edges(">X and >Z")'
    corner = index_of(BOX_VERTICES, (X, Y, Z))
    got = codes(cq.candidates(BOX_VERTICES, frozenset([corner]), "vertex"))
    assert got == ['.vertices(">X and >Y and >Z")']


def test_cq_vertical_edges() -> None:
    vertical = frozenset(i for i, e in enumerate(BOX_EDGES) if e.direction == (0, 0, 1))
    assert codes(cq.candidates(BOX_EDGES, vertical, "edge"))[0] == '.edges("|Z")'


def test_cq_nth_cluster_of_parallel_faces() -> None:
    # three horizontal plates stacked: the middle one is >Z[-2]
    faces = [Elem((0, 0, z), "PLANE", (0, 0, 1)) for z in (0.0, 1.0, 2.0)]
    faces.append(Elem((0, 0, 1.5), "CYLINDER"))
    assert '.faces(">Z[-2]")' in codes(cq.candidates(faces, frozenset([1]), "face"))


def test_cq_slanted_face_uses_its_own_normal() -> None:
    faces = [*BOX_FACES, Elem((4, 0, 14), "PLANE", (2**-0.5, 0, 2**-0.5))]
    got = codes(cq.candidates(faces, frozenset([6]), "face"))
    assert '.faces(">(1,0,1)")' in got


def test_cq_or_of_single_selectors_when_nothing_common() -> None:
    # the top face and the +X face of the box: no single selector, or-ed ones
    got = codes(cq.candidates(BOX_FACES, frozenset([TOP, 1]), "face"))
    assert got == ['.faces(">X or >Z")']


def test_cq_no_hint_for_an_anonymous_face_in_the_middle() -> None:
    faces = [Elem((float(x), 0, 0), "CYLINDER") for x in range(9)]
    assert cq.candidates(faces, frozenset([4]), "face") == []


def test_cq_index_forms() -> None:
    class Workplane:  # duck-typed: a Workplane has vals() and objects
        objects: ClassVar[list] = []

        def vals(self) -> list:
            return []

    assert cq.index_form(Workplane(), "face", [7]) == ".faces()[7]"
    assert cq.index_form(Workplane(), "edge", [3, 7]) == ".edges()[[3, 7]]"
    assert cq.index_form(object(), "face", [7]) == ".Faces()[7]"
    assert cq.index_form(object(), "vertex", [1, 2]) == ".Vertices()[1], .Vertices()[2]"
