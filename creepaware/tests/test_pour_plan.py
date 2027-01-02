"""Tests for pour_plan.py (pure: small made-up boards, no pcbnew)."""
from __future__ import annotations

import math
import random

import pytest

from creepaware._internal.board_model import Obstacle
from creepaware._internal.geometry import Capsule, Circle, Polygon, distance
from creepaware._internal.pour_plan import (
    PAD_GAP,
    Places,
    anchored,
    grown,
    label,
    plan,
    stitches,
    tie,
    via_spacing,
    whole,
)
from creepaware._internal.router_settings import Settings
from creepaware._internal.sigroute import Router
from creepaware.tests.test_sigroute import BOTH, TOP, FlatRules, board, pad, square

NX = 13
OUTLINE = square(10, 10, 10)


def random_cells(seed: int, share: float) -> bytes:
    """Return a grid of NX columns and 11 rows with about this share of its cells 1."""
    rng = random.Random(seed)  # noqa: S311 (test shapes)
    return bytes(rng.random() < share for _ in range(NX * 11))


def flooded(cells: bytes) -> set[frozenset[int]]:
    """Return the pieces of cells the simple way: from each cell to its eight neighbours."""
    left, out = {c for c, on in enumerate(cells) if on}, set()
    while left:
        todo, piece = [left.pop()], set()
        while todo:
            c = todo.pop()
            piece.add(c)
            near = {o for o in left if abs(o // NX - c // NX) <= 1 and abs(o % NX - c % NX) <= 1}
            left -= near
            todo += near
        out.add(frozenset(piece))
    return out


@pytest.mark.parametrize("share", [0.2, 0.4, 0.6, 0.9])
def test_label_finds_the_pieces_a_flood_finds(share: float) -> None:
    """Every cell has the number of its piece, and the sizes fit."""
    for seed in range(60):
        cells = random_cells(seed, share)
        pieces, sizes = label(cells, NX)
        found: dict[int, set[int]] = {}
        for c, n in enumerate(pieces):
            if n >= 0:
                found.setdefault(n, set()).add(c)
        assert {frozenset(p) for p in found.values()} == flooded(cells)
        assert [len(found[n]) for n in range(len(sizes))] == sizes


@pytest.mark.parametrize("radius", [0.0, 0.7, 1.4, 2.6])
def test_whole_keeps_cells_with_copper_all_round(radius: float) -> None:
    """A disc round a kept cell touches only cells that are 1, at the grid's edges too."""
    for seed in range(20):
        cells = random_cells(seed, 0.9)
        rows = len(cells) // NX
        for c, kept in enumerate(whole(cells, NX, radius)):
            j, i = divmod(c, NX)
            touched = [(x, y) for y in range(j - 4, j + 5) for x in range(i - 4, i + 5)
                       if (x, y) == (i, j)
                       or math.hypot(max(abs(x - i) - 0.5, 0), max(abs(y - j) - 0.5, 0)) < radius]
            assert kept == all(0 <= x < NX and 0 <= y < rows and cells[y * NX + x] for x, y in touched)


def test_stitches_are_one_per_square() -> None:
    """A full grid gets the middle cell of every square."""
    assert stitches(bytes([1]) * 81, 9, 3) == [j * 9 + i for j in (1, 4, 7) for i in (1, 4, 7)]


def test_tie_joins_each_piece_and_keeps_the_least_distance() -> None:
    """Two pieces on top over one below get a via each, and old vias count."""
    top = bytes([1, 1, 1, 0, 1, 1, 1] * 3)
    full = bytes([1]) * 21
    found = tie([top, full], full, full, 7, (20.0, 2.0), [])
    assert {c % 7 < 3 for c in found} == {True, False}
    assert len(found) == 2
    (only,) = tie([top, full], full, full, 7, (20.0, 2.0), [8])   # the left piece has one already
    assert only % 7 > 3


def test_anchored_drops_copper_that_reaches_no_pad() -> None:
    """A piece without pad goes with its via, unless a via ties it to one with a pad; a tiny one goes anyway."""
    top, bottom = bytes([1, 1, 0, 1, 1, 0, 1]), bytes([1, 1, 1, 1, 0, 0, 0])
    kept, vias = anchored([top, bottom], 7, 2, [1, 3], [([0], [])])
    assert kept == [bytes([1, 1, 0, 1, 1, 0, 0]), bottom]
    assert vias == [1, 3]
    kept, vias = anchored([top, bottom], 7, 2, [], [([0], [])])
    assert kept == [bytes([1, 1, 0, 0, 0, 0, 0]), bytes(7)]


@pytest.mark.parametrize("apart", [1.0, 2.5, 4.0])
def test_near_finds_what_measuring_every_cell_finds(apart: float) -> None:
    """Whichever of its squares a cell lies in, one nearer than apart is found, and one at apart isn't near."""
    for seed in range(30):
        taken = [c for c, on in enumerate(random_cells(seed, 0.04)) if on]
        places = Places(NX, 4.0)
        for c in taken:
            places.add(c)
        for c in range(NX * 11):
            assert places.near(c, apart) == any(math.dist(divmod(c, NX), divmod(o, NX)) < apart for o in taken)


def test_vias_keep_the_least_distance_everywhere() -> None:
    """On broken copper, where vias for single pieces are added, no two stand closer, old ones included."""
    for seed in range(40):
        top, bottom, neat = (random_cells(3 * seed + k, 0.7) for k in range(3))
        old = [20, 100]
        found = tie([top, bottom], bytes([1]) * len(top), neat, NX, (3.0, 2.2), old)
        assert all(top[c] and bottom[c] for c in found)
        every = [divmod(c, NX) for c in old + found]
        assert min(math.dist(a, b) for k, a in enumerate(every[2:], 2) for b in every[:k]) >= 2.2


def test_a_pad_through_the_board_joins_both_sides() -> None:
    """A pad holds its piece on top and the one below; that one's via holds another on top. The rest goes."""
    top, bottom = bytes([1, 1, 0, 0, 1, 1, 0]), bytes([1, 0, 1, 1, 1, 0, 1])
    kept, vias = anchored([top, bottom], 7, 1, [4], [([0], [3])])
    assert kept == [top, bytes([0, 0, 1, 1, 1, 0, 0])]
    assert vias == [4]


def test_a_via_goes_with_its_copper() -> None:
    """Two pieces over each other that reach no pad go, and the via between them too."""
    both_sides = bytes([1, 1, 0, 1, 1])
    assert anchored([both_sides] * 2, 5, 1, [1, 4], [([0], [])]) == ([bytes([1, 1, 0, 0, 0])] * 2, [1])


def test_a_tiny_piece_below_goes_too() -> None:
    """The size of a piece at the bottom is its own, not that of one on top."""
    kept, _vias = anchored([bytes([1] * 5), bytes([1, 1, 1, 0, 1])], 5, 2, [], [([], [4]), ([], [0])])
    assert kept == [bytes(5), bytes([1, 1, 1, 0, 0])]


def poured(extra: list[Obstacle], rings: list[Polygon] | None = None,
           pitch: float = 4.0) -> tuple[Router, list[tuple[float, float]], list[tuple[float, float]]]:
    """Return a router for a board with a ground pad, and where its pour has copper on top and vias."""
    router = Router(board([pad("GND", 4, 4, BOTH, tht=True)], extra), FlatRules(), Settings(cell=0.2))
    planned = plan(router, "GND", rings or [OUTLINE], pitch)
    assert planned.missed == []
    centre = router.grid.centre
    return router, [centre(c) for c, on in enumerate(planned.cells[0]) if on], [centre(c) for c in planned.vias]


def test_copper_and_vias_keep_their_distances() -> None:
    """Cells keep half a neck more than the gap; via rings keep the gap, and stay off the net's own pad."""
    wall, small = Capsule(12, 2, 12, 15, 0.5), Circle(6, 14, 0.4)
    router, copper, vias = poured([Obstacle("HV", TOP, wall, "track"), Obstacle("A", BOTH, small, "via")])
    assert min(distance(wall, *p) for p in copper) >= 4.0 + 0.15
    assert min(distance(small, *p) for p in copper) >= 0.25 + 0.15
    assert min(distance(wall, *p) for p in vias) >= 4.0 + 0.4
    assert min(distance(square(4, 4), *p) for p in vias) >= 0.4 + PAD_GAP
    assert len(vias) > 8
    least = min(math.dist(a, b) for k, a in enumerate(vias) for b in vias[:k])
    assert least >= max(2.0, via_spacing(router, "GND")) - 1e-9


def test_a_cut_out_gets_no_copper() -> None:
    """Cells in a cut-out aren't on the board, whatever the rules say."""
    _router, copper, vias = poured([], [OUTLINE, square(14, 14, 2)])
    assert min(distance(square(14, 14, 2), *p) for p in copper + vias) >= 0


def test_vias_keep_a_hole_rule_between_two_of_one_net() -> None:
    """A rule for holes of one net sets how near two stitching vias may stand."""
    class Holes(FlatRules):
        """A via's hole keeps 3 mm off copper of its net."""

        def via_keep(self, net: str, obstacle: Obstacle) -> float:
            """Return the distance between a via's middle and copper or a hole of its own net."""
            del net
            return 3.2 if obstacle.kind in ("via", "hole") else 0.0

    plain, held = (Router(board([pad("GND", 4, 4)]), rules, Settings(cell=0.2)) for rules in (FlatRules(), Holes()))
    assert via_spacing(plain, "GND") == pytest.approx(0.8)
    assert via_spacing(held, "GND") >= 3.2


def test_grown_squares_stay_inside_the_neck() -> None:
    """A cell's square made wider doesn't reach past a round track end over its middle."""
    router = Router(board([pad("GND", 4, 4)]), FlatRules(), Settings(cell=0.2))
    assert math.hypot(*[router.grid.cell / 2 + grown(router, "GND")] * 2) <= 0.15 + 1e-9


def test_vias_already_there_count() -> None:
    """New vias keep their distance from one of the net that was there before."""
    there = Circle(13.0, 13.0, 0.4)
    _router, _copper, vias = poured([Obstacle("GND", BOTH, there, "via")])
    assert min(math.dist((13.0, 13.0), at) for at in vias) >= 2.0 - 0.2   # half the pitch, less a cell


@pytest.mark.parametrize(("net", "stays"), [("GND", True), ("A", False)])
def test_copper_behind_a_wall_needs_something_of_its_net(net: str, *, stays: bool) -> None:
    """A wall of another net parts the board: behind it copper stays only if a track of the pour's net is there."""
    wall = Obstacle("B", BOTH, Capsule(12, -5, 12, 25, 0.5), "track")
    _router, copper, _vias = poured([wall, Obstacle(net, TOP, Capsule(15, 8, 15, 12, 0.15), "track")])
    assert any(x > 13 for x, _y in copper) == stays
    assert any(x < 11 for x, _y in copper)


def test_vias_close_together_keep_off_their_own_pad() -> None:
    """With vias nearly ring to ring, some would stand at the pad's edge: they leave room for its thermal spokes."""
    router, _copper, vias = poured([], pitch=1.0)
    near = min(distance(square(4, 4), *p) for p in vias)
    assert 0.4 + PAD_GAP - 1e-9 <= near < 0.4 + PAD_GAP + router.grid.cell
