"""Tests for close_places.py: every place too close is told, once, with the way between the two nets."""
from __future__ import annotations

import itertools
import math
import random

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import (  # noqa: E402
    areas,
    close_places,
    picture,
    surface,
)
from creepaware._internal import board_copper as bc  # noqa: E402 (after the skip)
from creepaware._internal import gap_check as gc  # noqa: E402
from creepaware._internal import kicad_rules as kr  # noqa: E402
from creepaware._internal.kicad.convert import taken  # noqa: E402
from creepaware.tests.test_gap_check import OX, OY, add_part, board_with, creepages, cut, slot  # noqa: E402

MM = 1_000_000


def rules(kind: str, need: float) -> kr.RuleBook:
    """Return a rule that asks need (mm) of creepage or clearance between any two nets."""
    text = f'(version 1)(rule "far" (condition "A.NetName != B.NetName") (constraint {kind} (min {need:.3f}mm)))'
    return kr.RuleBook({"Default": kr.NetClass("Default")}, [], rules=kr.parse_rules(text))


def long(g: gc.Gap, thick: float = 1.6) -> float:
    """Return the length of a gap's way, down a wall where it changes sides."""
    return sum(math.hypot(x2 - x1, y2 - y1, 0 if one == two else thick)
               for (x1, y1, one), (x2, y2, two) in itertools.pairwise(g.path))


def rounds(at: list[tuple[float, float, float]]) -> areas.Area:
    """Return round pieces of copper (x, y, radius in mm) as one shape."""
    out = pcbnew.SHAPE_POLY_SET()
    for x, y, r in at:
        out.NewOutline()
        for k in range(360):
            turn = math.radians(k)
            out.Append(round((x + r * math.cos(turn)) * MM), round((y + r * math.sin(turn)) * MM))
    return taken(out)


@pytest.mark.parametrize("seed", range(12))
def test_every_two_pads_too_close_are_a_place(seed: int) -> None:
    """Between separate round pads the places can be counted another way: one for every two nearer than asked."""
    rng = random.Random(seed)  # noqa: S311 (test boards)
    pads: list[tuple[float, float, float]] = []
    for _ in range(60):
        pad = rng.uniform(5, 55), rng.uniform(5, 35), rng.uniform(0.5, 2)
        if all(math.dist(pad[:2], p[:2]) > pad[2] + p[2] + 0.5 for p in pads):
            pads.append(pad)
    need, one, two = rng.uniform(2, 7), pads[::2], pads[1::2]
    real = sorted(math.dist(a[:2], b[:2]) - a[2] - b[2] for a in one for b in two)
    shape, ground = rounds(one), surface.Surface(areas.rectangle(0, 0, 60 * MM, 40 * MM), 1.6, 1.0)
    spots = bc.meet(shape, rounds(two), need - bc.ROUND).pieces()
    found = sorted(close_places.measured(ground, shape, spots, need, need, (0, 0)), key=lambda p: p.gap)
    edge = 0.02   # mm, so near to what is asked either answer will do
    assert sum(d < need - edge for d in real) <= len(found) <= sum(d < need + edge for d in real)
    assert [p.gap for p in found] == pytest.approx(real[:len(found)], abs=0.03)
    for p in found:
        (x1, y1, _), (x2, y2, _) = p.path
        assert math.dist((x1, y1), (x2, y2)) / MM == pytest.approx(p.gap, abs=0.03)


def test_two_pads_beside_one_track_are_two_places() -> None:
    """The track is one piece of copper, and so is the net of the pads: both places are told, each at its pad."""
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 90, 50))
    add_part(board, "R1", ("GND", 43, 47), ("GND", 43.5, 53))
    found = sorted(creepages(board, rules("creepage", 6)), key=lambda g: g.gap)
    assert [round(g.y - OY) for g in found] == [47, 53]
    assert found[1].gap - found[0].gap == pytest.approx(0.5, abs=0.03)


def test_copper_side_by_side_is_one_place() -> None:
    """Two tracks 10 mm long and 3 mm apart are too close all along: that is one thing to mend."""
    found, = creepages(board_with(("LINE", "F", 40, 50), ("GND", "F", 44, 50)), rules("creepage", 6))
    assert long(found) == pytest.approx(3, abs=0.03)
    assert {side for _x, _y, side in found.path} == {"top"}


def test_both_ends_of_a_slot_are_told() -> None:
    """The slot is too short at either end, a little more at one: longer at that end only, it would still fail."""
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 47, 50))
    cut(board, (42.5, 44), (44.5, 44), (44.5, 56.4), (42.5, 56.4))
    found = sorted(creepages(board, rules("creepage", 9)), key=lambda g: g.gap)
    assert [len(g.path) > 2 for g in found] == [True, True]
    assert found[0].path[1][1] - OY < 50 < found[1].path[1][1] - OY
    for g in found:
        assert long(g) == pytest.approx(g.gap, abs=0.01)
    problem = picture.of_gap(found[0], "Too close")
    assert picture.draw(board, "x", [problem], []).count("<polyline") == 2, "a line and its light border"


def test_the_edge_and_an_opening_are_two_ways_to_the_other_side() -> None:
    """Over the edge or through the slot beside it: with one of them mended the other is left."""
    for kind, need in (("creepage", 7.0), ("clearance", 7.0)):
        board = board_with(("LINE", "F", 2.5, 50), ("GND", "B", 2.5, 50))
        cut(board, (5, 45), (7, 45), (7, 55), (5, 55))
        found = [g for g in gc.check(board, rules(kind, need)) if g.kind == kind]
        assert sorted(round(g.gap, 1) for g in found) == [5.6, 5.6]
        assert sorted(round(g.path[1][0] - OX) for g in found) == [0, 5]
        for g in found:
            assert (g.net, g.other) == ("GND", "LINE")
            assert [side for _x, _y, side in g.path] == ["bottom", "bottom", "top", "top"], "from net to other"
            assert long(g) == pytest.approx(g.gap, abs=0.03)


def test_a_near_place_does_not_hide_one_at_a_slot() -> None:
    """One pad has nothing between it and the track, the other one is reached round the slot's end."""
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 90, 50))
    add_part(board, "R1", ("GND", 46, 42), ("GND", 46, 47))
    slot(board, 2, 1)
    found = creepages(board, rules("creepage", 9))
    assert {len(g.path) > 2 for g in found} == {True, False}


@pytest.mark.parametrize("asked", [9, 2])
def test_far_places_are_looked_for_one_by_one(asked: float) -> None:
    """Looking further than what is asked tells every place too close, but of those that are fine only the nearest."""
    pads = rounds([(10, 10, 1), (10, 20, 1)])
    ground = surface.Surface(areas.rectangle(0, 0, 40 * MM, 40 * MM), 1.6, 1.0)
    line = areas.rectangle(15 * MM, 5 * MM, 16 * MM, 25 * MM)
    found = list(close_places.measured(ground, pads, [line], 9, asked, (0, 0)))
    assert [p.gap for p in found] == pytest.approx([4] * (2 if asked == 9 else 1), abs=0.03)
