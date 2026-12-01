"""The selector-hint generator's shared helpers (no OCP): clustering with each library's
semantics, direction spelling, ranking. The generators: ``test_hints_generate_*.py``; the
real libraries: ``real/test_hints_*.py``."""

from __future__ import annotations

from ocp_cad_preview.backend.hints_model import (
    Candidate,
    Elem,
    cq_clusters,
    finalize,
    fmt_number,
    nice_direction,
    pick_directions,
    principal_name,
    prune,
    rounded_groups,
)

from .box_model import codes


def test_cq_clusters_chain_from_the_first_key_of_a_cluster() -> None:
    keyed = [(0.0, 0), (0.00008, 1), (0.00016, 2), (5.0, 3)]
    assert cq_clusters(keyed, 1e-4) == [[0, 1], [2], [3]]
    assert cq_clusters([], 1e-4) == []


def test_rounded_groups_sort_ascending_by_the_rounded_key() -> None:
    keyed = [(2.0, 0), (1.0000001, 1), (1.0, 2), (-3.0, 3)]
    assert rounded_groups(keyed) == [[3], [1, 2], [0]]


def test_nice_direction_prefers_small_integers() -> None:
    s = 2**-0.5
    assert nice_direction((s, 0.0, s)) == (1.0, 0.0, 1.0)
    assert nice_direction((0.0, -0.6, 0.8)) == (0.0, -3.0, 4.0)
    odd = nice_direction((0.123, 0.456, 0.789))
    assert all(len(str(c).split(".")[-1]) <= 6 for c in odd)


def test_fmt_number_never_uses_exponents() -> None:
    assert [fmt_number(x) for x in (1.0, -0.5, 1e-7, 0.25)] == ["1", "-0.5", "0", "0.25"]


def test_principal_name_ignores_the_sense() -> None:
    assert principal_name((0, 0, -2)) == "Z"
    assert principal_name((1, 1, 0)) is None


def test_pick_directions_lists_only_slanted_ones() -> None:
    elems = [Elem((0, 0, 0), "PLANE", (0, 0, 1)), Elem((0, 0, 0), "PLANE", (1, 0, 1))]
    assert pick_directions(elems, frozenset([0, 1])) == [(1.0, 0.0, 1.0)]


def test_finalize_keeps_one_per_family_and_drops_redundant_combinations() -> None:
    t = frozenset([1])
    ranked = finalize(
        [
            Candidate("a", t, 1.0, "ext:>Z"),
            Candidate("a2", t, 1.5, "ext:>Z"),
            Candidate("b", t, 2.0, "ext:>Z&par:Z"),
            Candidate("c", t, 2.0, "par:X"),
            Candidate("d", frozenset([1, 2]), 0.5, "x"),
        ],
        t,
    )
    assert codes(ranked) == ["a", "c"]


def test_prune_limits_combinations_and_far_worse_hints() -> None:
    t = frozenset([1])
    ranked = [
        Candidate("a", t, 1.0),
        Candidate("o1", t, 1.5, op="or"),
        Candidate("o2", t, 1.6, op="or"),
        Candidate("far", t, 9.0),
    ]
    assert codes(prune(ranked)) == ["a", "o1"]
