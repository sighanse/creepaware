"""Tests for tidy.py (pure: small made-up boards, no pcbnew)."""

import math
import random
from itertools import pairwise

import pytest

from creepaware._internal.board_model import Board, Obstacle, Pad, Route
from creepaware._internal.exact_check import check
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt, Shape, distance, ends_of
from creepaware._internal.grid import Fill
from creepaware._internal.router_settings import Settings
from creepaware._internal.sigroute import Router
from creepaware._internal.tidy import Tidy, cost, shapes
from creepaware.tests.test_sigroute import BOTH, TOP, FlatRules, board, pad

HALF = 0.15   # mm, half a track of FlatRules


def line(*points: Pt) -> list[tuple[int, Capsule]]:
    """Return tracks on the top layer from point to point."""
    return [(0, Capsule(*a, *b, HALF)) for a, b in pairwise(points)]


def straightened(b: Board, route: Route, *others: Route) -> Route:
    """Return a route after straighten() alone, on a board with other routes."""
    router = Router(b, FlatRules())
    for r in (route, *others):
        router.commit(r)
    work = Tidy(router, [route.net])
    router.take_off(route.net)
    new = work.straighten(route) or route
    assert check(b, [new, *others], FlatRules()) == []
    return new


def groups(b: Board, route: Route) -> set[frozenset[int]]:
    """Return the net's pads grouped by what joins them: an end, or a pad's or via's middle, on the other copper."""
    nodes: list[tuple[frozenset[int], Shape, list[Pt]]] = [
        (p.layers, p.shape, [(p.x, p.y)]) for p in b.pads if p.net == route.net]
    count = len(nodes)
    nodes += [(frozenset({layer}), c, ends_of(c)) for layer, c in route.tracks]
    nodes += [(BOTH, v, ends_of(v)) for v in route.vias]
    root = list(range(len(nodes)))

    def find(k: int) -> int:
        while root[k] != k:
            k = root[k]
        return k

    for i, (layers, one, ends) in enumerate(nodes):
        for k, (others, two, far) in enumerate(nodes[:i]):
            if layers & others and (any(distance(two, *p) <= 0 for p in ends)
                                    or any(distance(one, *p) <= 0 for p in far)):
                root[find(i)] = find(k)
    return {frozenset(k for k in range(count) if find(k) == r) for r in {find(k) for k in range(count)}}


@pytest.mark.parametrize("to", [(5, 2), (2, 5), (-5, 2), (-2, -5), (4, 4), (0, 3), (-3, 0)])
def test_shapes_join_the_ends_at_multiples_of_45_degrees(to: Pt) -> None:
    """Each shape is as short as such a line can be, and stays in the box between its ends."""
    dx, dy = abs(to[0]), abs(to[1])
    for shape in shapes((0, 0), to):
        assert (shape[0], shape[-1]) == ((0, 0), to)
        assert sum(math.dist(a, b) for a, b in pairwise(shape)) == pytest.approx(
            max(dx, dy) + (math.sqrt(2) - 1) * min(dx, dy))
        for (ax, ay), (bx, by) in pairwise(shape):
            assert min(abs(ax - bx), abs(ay - by), abs(abs(ax - bx) - abs(ay - by))) < 1e-9
        assert all(min(0, to[0]) <= x <= max(0, to[0]) and min(0, to[1]) <= y <= max(0, to[1]) for x, y in shape)


def test_cost_counts_length_bends_and_odd_angles() -> None:
    """A right angle counts as two steps of 45 degrees, an odd angle as extra length."""
    assert cost(((0, 0), (3, 0), (3, 4)), 0.4) == pytest.approx(7 + 2 * 0.4)
    assert cost(((0, 0), (4, 3)), 0.4) == pytest.approx(5 + 1)


def test_a_jog_goes_and_an_odd_end_becomes_a_slant() -> None:
    """A line with a small step and an odd last bit ends up with one bend."""
    b = board([pad("A", 2, 10), pad("A", 18, 10.5)])
    new = straightened(b, Route("A", line((2, 10), (8, 10), (8.2, 10.2), (17, 10.2), (18, 10.5))))
    assert len(new.tracks) == 2
    assert groups(b, new) == {frozenset({0, 1})}


def test_a_detour_stays_where_something_is_in_the_way() -> None:
    """The line round a high-voltage pad keeps its 4 mm."""
    b = board([pad("A", 2, 10), pad("A", 18, 10), pad("HV", 10, 10)])
    route = Route("A", line((2, 10), (7, 15), (13, 15), (18, 10)))
    assert straightened(b, route).tracks[1][1].y1 >= 10 + 4.6


def test_a_pad_the_line_runs_over_stays_joined() -> None:
    """A pad joined by a track over it, between two others: a straight line would miss it."""
    b = board([pad("A", 2, 10), pad("A", 10, 14), pad("A", 18, 10)])
    new = straightened(b, Route("A", line((2, 10), (5.9, 13.9), (14.1, 13.9), (18, 10))))
    assert groups(b, new) == {frozenset({0, 1, 2})}


def test_a_fork_and_a_via_stay_where_they_are() -> None:
    """A branch that starts in the middle of a track, and one that changes layer, stay joined."""
    b = board([pad("A", 2, 10), pad("A", 18, 10), pad("A", 10, 3), pad("A", 14, 17, frozenset({1}))])
    down = [(1, Capsule(14, 10.2, 14, 17, HALF))]
    route = Route("A", [*line((2, 10), (5, 10), (5.2, 10.2), (17, 10.2), (18, 10)), *line((10, 10.2), (10, 3)), *down],
                  [Circle(14, 10.2, 0.4)])
    new = straightened(b, route)
    assert new.vias == route.vias
    assert groups(b, new) == groups(b, route) == {frozenset({0, 1, 2, 3})}


def test_a_ring_without_a_fixed_place_stays() -> None:
    """Nothing says where such a ring could be cut."""
    ring = Route("A", line((5, 5), (8, 5), (8, 8), (5, 8), (5, 5)))
    b = board([pad("A", 15, 15), pad("A", 18, 15)])
    assert straightened(b, ring) is ring


def test_a_width_change_stays() -> None:
    """A thin neck keeps its width and its place."""
    b = board([pad("A", 2, 10), pad("A", 18, 10)])
    thin = (0, Capsule(8, 10, 12, 10, 0.1))
    new = straightened(b, Route("A", [*line((2, 10), (8, 10)), thin, *line((12, 10), (18, 10))]))
    assert thin in new.tracks


def test_only_the_change_that_does_harm_is_taken_back() -> None:
    """Three nets with a jog each: the one that must not change keeps its route, the others are tidied."""
    pads = [pad(net, x, y) for net, y in (("A", 4), ("B", 9), ("C", 14)) for x in (2, 18)]
    router = Router(board(pads), FlatRules(), Settings())
    jogs = {net: Route(net, line((2, y), (8, y), (8.2, y + 0.2), (16, y + 0.2), (16.2, y), (18, y)), joined={k, k + 1})
            for net, y, k in (("A", 4, 0), ("B", 9, 2), ("C", 14, 4))}
    for route in jogs.values():
        router.commit(route)
    Tidy(router, jogs).run(lambda: router.routes["B"] is jogs["B"])
    assert router.routes["B"] is jogs["B"]
    assert {len(router.routes[net].tracks) for net in "AC"} == {1}


def test_all_is_taken_back_where_any_change_does_harm() -> None:
    """A condition that only the board as it was fulfils leaves it as it was."""
    router = Router(board([pad("A", 2, 4), pad("A", 18, 4)]), FlatRules())
    route = Route("A", line((2, 4), (8, 4), (8.2, 4.2), (16, 4.2), (16.2, 4), (18, 4)), joined={0, 1})
    router.commit(route)
    Tidy(router, ["A"]).run(lambda: router.routes["A"] is route)
    assert router.routes["A"] is route


@pytest.mark.parametrize("seed", range(25))
def test_random_boards_keep_every_connection_and_distance(seed: int) -> None:
    """Tidying never opens a connection, breaks a distance, or makes a net's way dearer."""
    rng = random.Random(seed)  # noqa: S311 (test boards)
    pads: list[Pad] = []
    while len(pads) < 24:
        x, y = rng.uniform(1.5, 28.5), rng.uniform(1.5, 28.5)
        if all(math.dist((x, y), (p.x, p.y)) > 2.6 for p in pads):
            tht = rng.random() < 0.3
            pads.append(pad("ABCDEF"[len(pads) % 6], x, y, BOTH if tht else TOP, tht))
    slot = Obstacle("", BOTH, Polygon(((14, 8), (15, 8), (15, 20), (14, 20))), "edge")
    b = board(pads, [slot] if seed % 2 else [], size=30.0)
    if seed % 2:
        b.pads[:] = [p for p in b.pads if not (12.5 < p.x < 16.5 and 6.5 < p.y < 21.5)]
        b.obstacles[:] = [Obstacle(p.net, p.layers, p.shape, "pad", p.ref, i) for i, p in enumerate(b.pads)] + [slot]
    router = Router(b, FlatRules())
    router.negotiate("ABCDEF", 8)
    before = dict(router.routes)
    Tidy(router, before).run(lambda: True)
    assert check(b, router.routes.values(), FlatRules()) == []
    for net, old in before.items():
        new = router.routes[net]
        assert len(new.open) <= len(old.open)
        if len(new.open) == len(old.open):
            assert len(groups(b, new)) <= len(groups(b, old))
    tracks = [sum(len(r.tracks) for r in routes.values()) for routes in (before, router.routes)]
    assert tracks[1] < tracks[0]


def rimmed(pads: list[Pad], walls: list[Obstacle] | None = None) -> Board:
    """Return a board whose upper side is known as its edge."""
    b = board(pads, walls)
    b.rim = [Capsule(0, 0, 20, 0, 0.0)]
    return b


def highest(b: Board, settings: Settings) -> float:
    """Return how near to the upper edge the tracks of net A come, routed and tidied."""
    router = Router(b, FlatRules(), settings)
    router.run(["A"])
    Tidy(router, ["A"]).run(lambda: True)
    assert not router.routes["A"].open
    assert check(b, router.routes.values(), FlatRules()) == []
    return min(min(c.y1, c.y2) - c.r for _layer, c in router.routes["A"].tracks)


def test_room_at_the_edge_is_kept_where_another_way_is_not_much_longer() -> None:
    """A track past a block goes round its inner side, a bit longer, when the room at the edge has a price."""
    block = Obstacle("X", BOTH, Polygon(((8, 2), (12, 2), (12, 6), (8, 6))), "pad")
    b = rimmed([pad("A", 3, 3), pad("A", 17, 3)], [block])
    assert highest(b, Settings()) < 2
    assert highest(b, Settings(edge_room=2.0)) >= 2


def test_room_at_the_edge_is_given_up_where_it_is_the_only_way() -> None:
    """The price never leaves a net open."""
    wall = Obstacle("X", BOTH, Polygon(((8, 2), (12, 2), (12, 20), (8, 20))), "pad")
    assert highest(rimmed([pad("A", 3, 3), pad("A", 17, 3)], [wall]), Settings(edge_room=2.0)) < 2


def test_a_few_cells_make_the_same_mask_as_a_whole_layer() -> None:
    """Fill.cells() marks the bits that bits() would."""
    fill = Fill(7, [bytes(35), bytes(35)], bytes(35), ())
    for cells in ([0], [6, 7], [34], [3, 13, 20, 27]):
        assert fill.cells(cells, 35) == fill.bits(bytes(i in cells for i in range(35)))
