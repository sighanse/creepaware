"""Tests for surface.py: ways worked out by hand (more in test_gap_check.py, test_random_gaps.py and test_walls.py)."""
from __future__ import annotations

import math

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import surface  # noqa: E402 (after the skip)
from creepaware._internal.kicad import shapes  # noqa: E402

MM = 1_000_000
THICK = 1.6


def box(x0: float, y0: float, x1: float, y1: float) -> shapes.Area:
    """Return a rectangle, in mm."""
    return shapes.rectangle(*(round(v * MM) for v in (x0, y0, x1, y1)))


def board(*cuts: tuple[float, float, float, float]) -> surface.Surface:
    """Return a board of 40 x 20 mm with rectangular cut-outs."""
    area = box(0, 0, 40, 20)
    for cut in cuts:
        area = area.less(box(*cut))
    return surface.Surface(area, THICK, 1.0)


def test_over_the_edge_and_where() -> None:
    """Straight down the edge: 1 + 1.6 + 1 mm, crossing it beside the copper."""
    way = board().way(box(1, 8, 3, 9), box(1, 8, 3, 9), 6, through=True)
    assert way is not None
    place = way.at
    assert way.mm == pytest.approx(3.6, abs=0.01)
    assert place is not None
    assert place[0] == 0
    assert 8 * MM <= place[1] <= 9 * MM


@pytest.mark.parametrize(("a", "b"), [((0, 1, 0.2, 1.2), (1, 0, 1.2, 0.2)), ((38.8, 0, 39, 0.2), (39.8, 1, 40, 1.2)),
                                      ((0, 18.8, 0.2, 19), (1, 19.8, 1.2, 20)),
                                      ((38.8, 19.8, 39, 20), (39.8, 18.8, 40, 19))])
def test_past_every_corner_of_the_outline(a: tuple[float, ...], b: tuple[float, ...]) -> None:
    """The edge has no start: copper at the edge 1 mm either side of a corner is hypot(1.6, 2) mm apart, at all four."""
    for one, two in ((a, b), (b, a)):
        way = board().way(box(*one), box(*two), 6, through=True)
        assert way is not None
        assert way[0] == pytest.approx(math.hypot(THICK, 2), abs=0.02)


def test_one_wall_does_not_lead_to_another() -> None:
    """Copper at the edge and copper at a slot 6 mm in: down the edge and along the other side, or through the slot."""
    way = board((6, 5, 8, 15)).way(box(0, 9, 0.2, 11), box(5.8, 9, 6, 11), 9, through=True)
    assert way is not None
    assert way[0] == pytest.approx(5.8 + THICK, abs=0.02)
    assert board((6, 5, 8, 15)).way(box(0, 9, 0.2, 11), box(5.8, 9, 6, 11), 7.3, through=True) is None


def test_round_two_slots() -> None:
    """A way that bends at the corners of two cut-outs, the second reached from the first."""
    slots = (10, 4, 12, 20), (18, 0, 20, 16)   # open at the bottom, and at the top
    way = board(*slots).way(box(5, 9, 6, 11), box(24, 9, 25, 11), 40)
    assert way is not None
    down, across, up = math.hypot(4, 5) + 2, math.hypot(6, 12), 2 + math.hypot(4, 5)
    assert down + across + up - 0.7 < way[0] < down + across + up   # four corners, each rounded as a cutter leaves it
    assert way[1] == pytest.approx((24e6, 11e6), abs=1e4)   # nm, where it ends
    assert board(*slots).way(box(5, 9, 6, 11), box(24, 9, 25, 11), 20) is None


def test_round_a_corner_and_then_down_another_slots_wall() -> None:
    """Under the tip of one cut-out, then slanting down the side of a second one that lies on the straight line."""
    cuts = (7, 0, 8.5, 10), (12, 10, 16, 13)
    bend = math.hypot(2, 1) + 1.5   # from the copper to the tip, and under it
    want = bend + 3.5 + math.hypot(THICK, 4) + 2
    down_at_the_tip = math.hypot(2, 1) + math.hypot(THICK, 1.5) + 9.5
    for turned in (False, True):
        ends = box(4, 8, 5, 9), box(18, 9.9, 19, 10)
        way = board(*cuts).way(*(ends[::-1] if turned else ends), 20, through=True)
        assert way is not None
        assert want - 0.2 < way[0] < want + 0.01 < down_at_the_tip - 0.2
        assert way[1] is not None
        assert way[1][1] == pytest.approx(10 * MM, abs=0.05 * MM)
        assert 11.9 * MM < way[1][0] < 16.1 * MM


def test_a_free_line_needs_no_search() -> None:
    """A straight free way is just its length, and copper that overlaps is 0 mm apart, however far."""
    plain = board((30, 5, 32, 15))
    assert plain.way(box(1, 1, 5, 5), box(4, 4, 8, 8), 6) == surface.Way(0.0, None)
    assert plain.way(box(1, 1, 19, 19), box(9, 9, 11, 11), 3) == surface.Way(0.0, None)
    way = plain.way(box(1, 1, 5, 5), box(8, 9, 9, 10), 6)
    assert way is not None
    assert way[0] == pytest.approx(5.0, abs=1e-4)
