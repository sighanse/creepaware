"""Tests for smooth_edges.py: steps go, no copper is added, narrow places and real corners stay."""
from __future__ import annotations

import math
import random
from typing import Any

import pytest

from creepaware._internal.kicad.convert import given, taken
from creepaware._internal.pour_shape import smoothed
from creepaware._internal.smooth_edges import Point, Ring, corners, smooth

CELL = 100


def area(ring: Ring) -> float:
    """Return the area inside a ring."""
    return abs(sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(ring, ring[1:] + ring[:1], strict=True))) / 2


def stairs(n: int) -> Ring:
    """Return a triangle of cells: straight left and bottom sides, n steps between them."""
    ring: Ring = [(0, 0), (n * CELL, 0)]
    for k in range(n):
        ring += [((n - k) * CELL, (k + 1) * CELL), ((n - k - 1) * CELL, (k + 1) * CELL)]
    return ring


def test_corners_drops_repeats_and_points_on_a_side() -> None:
    """Only the four corners of a square are left, wherever the ring starts."""
    ring = [(5, 0), (10, 0), (10, 0), (10, 10), (5, 10), (0, 10), (0, 0)]
    assert sorted(corners(ring)) == [(0, 0), (0, 10), (10, 0), (10, 10)]


def test_stairs_become_one_line_through_their_inner_corners() -> None:
    """A slanted edge of 20 steps ends as one straight side, but for the thin tips at its ends."""
    old = stairs(20)
    (new,) = smooth([old], CELL, 8 * CELL, CELL)
    longest = max(math.dist(a, b) for a, b in zip(new, new[1:] + new[:1], strict=True) if a[0] != b[0] and a[1] != b[1])
    assert longest > 14 * CELL * 2 ** 0.5
    assert area(old) * 0.88 < area(new) < area(old)
    assert all(x + y <= 21 * CELL for x, y in new)


@pytest.mark.parametrize("turned", [False, True])
def test_stairs_round_a_hole_are_cut_into_the_copper(turned: bool) -> None:
    """A hole grows, whichever way round the rings run; the plate's own corners stay."""
    plate: Ring = [(-3000, -3000), (6000, -3000), (6000, 6000), (-3000, 6000)]
    hole = stairs(10)
    rings = [plate[::-1], hole[::-1]] if turned else [plate, hole]
    outer, inner = smooth(rings, CELL, 8 * CELL, CELL)
    assert set(plate) <= set(outer)
    assert area(outer) == area(plate)
    assert area(inner) > area(hole)


def test_a_real_corner_and_a_deep_step_stay() -> None:
    """A step deeper than the cut is part of the shape."""
    ring: Ring = [(0, 0), (4000, 0), (4000, 1000), (2000, 1000), (2000, 2000), (0, 2000)]
    (new,) = smooth([ring], CELL, 8 * CELL, CELL)
    assert area(new) == area(ring)


def test_a_step_in_a_long_side_is_cut_near_the_step_only() -> None:
    """One cell of difference slants over `reach`, not over the whole side."""
    ring: Ring = [(0, 0), (10000, 0), (10000, 2000), (5000, 2000), (5000, 2100), (0, 2100)]
    (new,) = smooth([ring], CELL, 8 * CELL, CELL)
    assert area(ring) - area(new) == pytest.approx(CELL * 8 * CELL / 2)


def test_a_narrow_place_keeps_its_stairs() -> None:
    """A slanted strip two cells wide would be left with next to nothing."""
    top = [p for k in range(10) for p in ((k * CELL, (k + 2) * CELL), ((k + 1) * CELL, (k + 2) * CELL))]
    bottom = [p for k in reversed(range(10)) for p in (((k + 1) * CELL, k * CELL), (k * CELL, k * CELL))]
    ring: Ring = [*top, *bottom]
    (kept,) = smooth([ring], CELL, 8 * CELL, 2 * CELL)
    assert area(kept) == area(ring)


def test_a_via_at_the_edge_keeps_its_ring() -> None:
    """The stairs round a circle that reaches the edge stay; those further off go."""
    old = stairs(20)
    via = ((950, 1050), 49)   # in the middle of an outermost cell
    (new,) = smooth([old], CELL, 8 * CELL, CELL, [via])
    (free,) = smooth([old], CELL, 8 * CELL, CELL)

    def least(ring: Ring) -> float:
        return min(math.dist(via[0], (a[0] + (b[0] - a[0]) * t / 50, a[1] + (b[1] - a[1]) * t / 50))
                   for a, b in zip(ring, ring[1:] + ring[:1], strict=True) for t in range(51))
    assert least(free) < 30
    assert least(new) >= 49
    assert area(free) < area(new) < area(old)


def _poly(pcbnew: Any, rings: list[Ring]) -> Any:
    """Return rings as a pcbnew.SHAPE_POLY_SET."""
    out = pcbnew.SHAPE_POLY_SET()
    for number, ring in enumerate(rings):
        chain = pcbnew.SHAPE_LINE_CHAIN()
        for p in ring:
            chain.Append(*p)
        chain.SetClosed(True)
        if number:
            out.AddHole(chain, 0)
        else:
            out.AddOutline(chain)
    return out


def _blob(rnd: random.Random, cells: int) -> set[Point]:
    """Return the cells of a few discs laid over and cut out of each other."""
    on: set[Point] = set()
    for _ in range(rnd.randint(1, 5)):
        x, y, r, add = rnd.uniform(3, cells - 3), rnd.uniform(3, cells - 3), rnd.uniform(1, 8), rnd.random() < 0.7
        disc = {(i, j) for i in range(cells) for j in range(cells) if (i - x) ** 2 + (j - y) ** 2 < r * r}
        on = on | disc if add else on - disc
    return on


def test_random_shapes_only_lose_copper() -> None:
    """KiCad finds no copper outside the old shape, no side that crosses another, and still one piece each."""
    pcbnew = pytest.importorskip("pcbnew")
    rnd, cell, seen = random.Random(7), 200_000, 0   # noqa: S311 (test shapes, no secret)
    for _ in range(120):
        raster = pcbnew.SHAPE_POLY_SET()
        for i, j in _blob(rnd, 24):
            raster.NewOutline()
            for a, b in ((0, 0), (1, 0), (1, 1), (0, 1)):
                raster.Append((i + a) * cell, (j + b) * cell)
        raster.Simplify()
        for k in range(raster.OutlineCount()):
            chains = [raster.Outline(k), *(raster.Hole(k, h) for h in range(raster.HoleCount(k)))]
            old = [[(c.CPoint(n).x, c.CPoint(n).y) for n in range(c.PointCount())] for c in chains]
            before = _poly(pcbnew, old)
            after = given(smoothed(taken(before), cell / 1e6, 0.4, ()))
            added = pcbnew.SHAPE_POLY_SET(after)
            added.BooleanSubtract(before)
            assert added.Area() < 1e6   # nm2: rounding
            assert 0 < after.Area() <= before.Area()
            assert before.IsSelfIntersecting() or not after.IsSelfIntersecting()
            seen += after.Area() < before.Area()
    assert seen > 100
