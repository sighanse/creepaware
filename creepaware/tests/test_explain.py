"""Tests for explain.py: each cause on a small made-up board (pure, no pcbnew), with its sums checked by hand."""
from __future__ import annotations

import math
from itertools import pairwise
from typing import Any

import pytest

from creepaware._internal import explain
from creepaware._internal.board_model import Board, Obstacle, Route
from creepaware._internal.geometry import Capsule, Circle, Polygon, Shape
from creepaware._internal.router_settings import DEFAULTS, Settings
from creepaware._internal.sigroute import Router
from creepaware.tests.test_sigroute import BOTH, FlatRules, board, pad


def wall(y0: float, y1: float) -> Obstacle:
    """Return fixed copper of net W across the way from left to right, on both layers, 1 mm wide with flat ends."""
    return Obstacle("W", BOTH, Polygon(((9.5, y0), (10.5, y0), (10.5, y1), (9.5, y1))), "track")


def split(gap: float) -> Board:
    """Return a board with a pad of net A on each side of a wall with one opening of gap mm at y = 10."""
    return board([pad("A", 3, 10), pad("A", 17, 10)], [wall(-1, 10 - gap / 2), wall(10 + gap / 2, 21)])


def ask(b: Board, settings: Settings = DEFAULTS, fast: bool = True) -> explain.Reason:
    """Route net A, which must stay open, and return the one reason."""
    router = Router(b, FlatRules(), settings)
    if not fast:
        router.close.fast = None
    route = router.run(["A"])["A"]
    assert len(route.open) == 1
    [reason], left_out = explain.explain(router, {"A": route.open})
    assert left_out == 0
    return reason


@pytest.mark.parametrize("fast", [True, False])
def test_too_narrow_gives_the_sum(fast: bool) -> None:
    """A 0.5 mm opening for a 0.3 mm track that keeps 0.25 mm each side: 0.8 mm needed, 0.3 mm missing."""
    reason = ask(split(0.5), fast=fast)
    assert reason.cause == "too_narrow"
    [spot] = reason.spots
    assert (spot.mover, spot.between) == ("track", ("a track (net W)", "a track (net W)"))
    assert [spot.room, spot.need, spot.short] == pytest.approx([0.5, 0.8, 0.3])
    assert [spot.x, spot.y] == pytest.approx([10, 10], abs=0.8)
    assert "a track (net W) and another part of that name are 0.500 mm apart" in reason.text()
    assert "a 0.3 mm track between them needs 0.25 + 0.3 + 0.25 = 0.800 mm" in reason.text()
    assert "move a track" in reason.advice[-1]


def test_grid_too_coarse_and_the_step_it_names_works() -> None:
    """An opening the rules allow but the grid misses; the grid step the advice names then finds it."""
    b = split(1.0)
    reason = ask(b, Settings(cell=0.4))
    assert reason.cause == "grid_too_coarse"
    step = float(reason.advice[0].split()[1])
    assert explain.FINEST <= step < 0.4
    assert not Router(b, FlatRules(), Settings(cell=step)).run(["A"])["A"].open


def test_a_gap_no_grid_finds_asks_for_room() -> None:
    """With 0.02 mm to spare no grid step is named."""
    assert "a little more room" in ask(split(0.82)).advice[0]


def test_a_pad_too_close_to_one_thing_does_not_blame_a_wide_gap() -> None:
    """All of a pad lies within 4.15 mm of HV copper on its left; HV copper far to the right has nothing to do with it.

    The two are 11.9 mm apart and 8.3 mm is needed, so there is room between them, only not at the pad.
    """
    def hv(x0: float, x1: float) -> Obstacle:
        return Obstacle("HV", BOTH, Polygon(((x0, 5), (x1, 5), (x1, 15), (x0, 15))), "zone")

    reason = ask(board([pad("A", 10, 10), pad("A", 12.5, 1), pad("A", 12.5, 18)], [hv(5.6, 6.6), hv(18.5, 19.5)]))
    assert reason.cause == "too_narrow"
    [spot] = reason.spots
    assert len(spot.between) == 1
    assert spot.need == pytest.approx(4.15)
    assert 0.15 - 1e-6 <= spot.short <= 0.5
    assert not any("--cell" in a for a in reason.advice)


def test_pads_of_one_part_are_not_to_be_moved_apart() -> None:
    """Two pads of a part stand where they stand; those of two parts can be moved."""
    def advice(*between: str) -> str:
        spot = explain.Spot("via", 0, 1.0, 1.0, between, 3.0, 5.0, 1.0, (2.0, 2.0), ("a", "b"))
        return explain._advice(Router(split(0.7), FlatRules()), "A", "too_narrow", [spot])[-1]

    assert "both are pads of U4," in advice("pad U4.5 (net L)", "pad U4.15 (net GND)")
    assert advice("pad U4.5 (net L)", "pad R4.1 (net GND)").startswith("move pad U4.5 (net L) and pad R4.1")
    assert advice("pad U4.5 (net L)", "a track (net GND)").startswith("move pad U4.5")


def test_crossing() -> None:
    """A wall with no opening has to be crossed."""
    reason = ask(board([pad("A", 3, 10), pad("A", 17, 10)], [wall(-1, 21)]))
    assert reason.cause == "crossing"
    assert reason.spots[0].between == ("a track (net W)",)


def test_a_thinner_track_is_offered_only_down_to_the_minimum() -> None:
    """A 0.7 mm opening leaves 0.2 mm for the track: offered if the board allows it, called too thin if not."""
    class Least(FlatRules):
        """Rules that know the thinnest track they allow."""

        def __init__(self, least: float) -> None:
            """Set the minimum."""
            self.least = least

        def least_width(self, net: str) -> float:
            """Return the minimum."""
            del net
            return self.least

    for least, words in ((0.1, "--neck 'A="), (0.25, "under the 0.25 mm minimum")):
        router = Router(split(0.7), Least(least))
        router.run(["A"])
        [reason], _ = explain.explain(router, {"A": router.routes["A"].open})
        assert words in reason.advice[0]


def test_other_tracks_are_named_with_their_place_and_everything_is_put_back() -> None:
    """Net B's tracks shut the way on both layers: B is named where the way meets it, and the routes stay the same."""
    b = board([pad("A", 3, 10), pad("A", 17, 10), pad("B", 10, 1), pad("B", 10, 19)])
    router = Router(b, FlatRules())
    line = Capsule(10, 0, 10, 20, 0.15)
    router.commit(router.route_net("A")[0])
    router.commit(Route("B", [(0, line), (1, line)], joined={2, 3}))
    router.commit(router.route_net("A")[0])   # now shut off
    router.routes = {"A": router.routes["A"], "B": router.routes["B"]}
    prof = router.profile("A")
    before = dict(router.routes), [bytes(o) for o in (*prof.occ, prof.vocc)]
    [reason], _ = explain.explain(router, {"A": router.routes["A"].open})
    assert (reason.cause, reason.spots) == ("other_tracks", ())
    [way] = reason.nets_in_way
    assert (way.net, way.side) == ("B", "top")
    assert abs(way.x - 10) < 1
    assert before == (dict(router.routes), [bytes(o) for o in (*prof.occ, prof.vocc)])
    assert list(router.routes) == ["A", "B"]
    assert set(router.profiles) == set(router.profile_of.values())


def test_free_now_and_search_limit() -> None:
    """An open net with a clear way is told apart from one whose search gives up."""
    b = board([pad("A", 3, 10), pad("A", 17, 10)])
    router = Router(b, FlatRules())
    router.commit(Route("A", joined={0}, open=[1]))
    [reason], _ = explain.explain(router, {"A": [1]})
    assert reason.cause == "free_now"
    assert ask(b, Settings(max_expand=3)).cause == "search_limit"


def test_pads_with_the_same_reason_share_one_and_the_rest_is_counted() -> None:
    """Two pads behind the same wall make one entry; pads over the limit are reported as left out."""
    b = board([pad("A", 3, 10), pad("A", 17, 8), pad("A", 17, 12)], [wall(-1, 9.75), wall(10.25, 21)])
    router = Router(b, FlatRules())
    router.commit(Route("A", joined={0}, open=[1, 2]))
    [reason], left_out = explain.explain(router, {"A": [1, 2]})
    assert len(reason.pads) == 2
    assert left_out == 0
    [reason], left_out = explain.explain(router, {"A": [1, 2]}, most=1)
    assert (len(reason.pads), left_out) == (1, 1)


def test_the_report_holds_plain_values() -> None:
    """data() has the figures and the text, ready for JSON."""
    data: dict[str, Any] = ask(split(0.5)).data()
    assert (data["cause"], data["nets_in_way"]) == ("too_narrow", [])
    [spot] = data["spots"]
    assert {k: spot[k] for k in ("room_mm", "needed_mm", "missing_mm", "size_mm", "gaps_mm")} == {
        "room_mm": 0.5, "needed_mm": 0.8, "missing_mm": 0.3, "size_mm": 0.3, "gaps_mm": [0.25, 0.25]}


def test_apart() -> None:
    """The gap between shapes, any two kinds; 0 where one lies in the other."""
    shapes: list[Shape] = [Circle(0, 0, 1), Capsule(0, -1, 0, 1, 1),
                           Polygon(((-1, -1), (1, -1), (1, 1), (-1, 1)))]
    far: list[Shape] = [Circle(5, 0, 1), Capsule(5, -1, 5, 1, 1),
                        Polygon(((4, -1), (6, -1), (6, 1), (4, 1)))]
    def apart(a: Shape, b: Shape) -> float:
        return explain._apart(a, b, 2.5, 0, 4.0)

    assert all(apart(a, b) == pytest.approx(3) for a in shapes for b in far)
    small = Polygon(((-.1, -.1), (.1, -.1), (.1, .1), (-.1, .1)))
    assert all(apart(small, s) == 0 == apart(s, small) for s in shapes)
    assert all(apart(a, b) == 0 for a, b in pairwise([*shapes, shapes[0]]))


def test_two_pours_are_measured_where_the_track_is() -> None:
    """Pours that are close to each other elsewhere say nothing of the room at this place."""
    low = Polygon(((0, 0), (50, 0), (50, 1), (0, 1)))
    high = Polygon(((0, 5), (45, 5), (45, 1.1), (50, 1.1), (50, 6), (0, 6)))
    assert explain._apart(low, high, 5, 3, 6.0) == pytest.approx(4)
    assert explain._apart(low, high, 47, 1.05, 6.0) == pytest.approx(0.1)
    assert explain._apart(low, high, 5, 3, 1.0) == math.inf
