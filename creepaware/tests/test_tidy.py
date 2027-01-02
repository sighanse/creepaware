"""Tests for tidy.py (pure: small made-up boards, no pcbnew)."""

import math
import random
from itertools import pairwise

import pytest

from creepaware._internal.board_model import Board, Obstacle, Pad, Route
from creepaware._internal.exact_check import check, track_break
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt, Shape, capsule_gap, distance, ends_of
from creepaware._internal.grid import Fill
from creepaware._internal.router_settings import Settings
from creepaware._internal.sigroute import Router
from creepaware._internal.tidy import Tidy, _cells, _Ground, _Line, _Net, _route_cost, _split, cost, shapes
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


def crowded(rng: random.Random, nets: str = "ABCDEF") -> Router:
    """Return a board of 30 mm with a track or two of each net and two pads of HV, which keeps 4 mm; none checked."""
    def at() -> Pt:
        return rng.uniform(2, 28), rng.uniform(2, 28)

    router = Router(board([pad("HV", *at()), pad("HV", *at(), frozenset({1}))], size=30.0), FlatRules())
    for net in nets:
        x, y = at()
        tracks = [(rng.randrange(2), Capsule(x, y, x + rng.uniform(-3, 3), y + rng.uniform(-3, 3), HALF))
                  for _ in range(rng.randint(1, 2))]
        router.commit(Route(net, tracks, [Circle(x, y, 0.4)]))
    return router


@pytest.mark.parametrize("seed", range(8))
def test_a_piece_fits_where_the_exact_check_finds_nothing(seed: int) -> None:
    """What is looked at round a line is all that can matter to it: pads, and the tracks and vias of every other net."""
    rng, close = random.Random(seed), 0  # noqa: S311 (test boards)
    router = crowded(rng)
    b, own = router.board, Route("N", line((1, 1), (2, 1)))
    net = _Net(router, own, _Ground(router))
    for _ in range(300):
        layer, x, y = rng.randrange(2), rng.uniform(1, 29), rng.uniform(1, 29)
        piece = Capsule(x, y, x + rng.uniform(-1, 1), y + rng.uniform(-1, 1), HALF)
        work = _Line(net, layer, HALF, [], {})
        work.near = net.around(layer, (min(piece.x1, piece.x2) - HALF, min(piece.y1, piece.y2) - HALF,
                                       max(piece.x1, piece.x2) + HALF, max(piece.y1, piece.y2) + HALF))
        fits = not any(track_break(FlatRules(), "N", layer, piece, ob, b) for ob in every(router))
        assert work._clear(piece) == fits
        close += not fits
    assert close > 20


def every(router: Router) -> list[Obstacle]:
    """Return all the copper there is: the board's own and that of each route."""
    return [*router.board.obstacles, *(Obstacle(n, frozenset({layer}), c, "track") for n, r in router.routes.items()
                                       for layer, c in r.tracks),
            *(Obstacle(n, BOTH, v, "via") for n, r in router.routes.items() for v in r.vias)]


@pytest.mark.parametrize("seed", range(8))
def test_every_route_near_enough_to_matter_is_named(seed: int) -> None:
    """A route can only be tidied as last time when none of these has changed since, so none may be missing."""
    rng = random.Random(seed)  # noqa: S311 (test boards)
    router = crowded(rng, "ABCDEFGHIJKL")
    ground, near, far = _Ground(router), 0, 0
    for _ in range(40):
        x, y = rng.uniform(2, 28), rng.uniform(2, 28)
        new = Route("N", line((x, y), (x + rng.uniform(-3, 3), y), (x, y + rng.uniform(-3, 3))))
        named = {id(r) for r in ground.round(new)}
        for other in router.routes.values():
            shapes_of: list[Shape] = [*(d for _k, d in other.tracks), *other.vias]
            gap = min(capsule_gap(c, shape) for _l, c in new.tracks for shape in shapes_of)
            if gap < ground.reach("N") - HALF:
                near += 1
                assert id(other) in named
            far += id(other) not in named
    assert near > 20
    assert far > 20


def test_reach_is_the_largest_distance_to_anything() -> None:
    """To HV, which has a pad only, and without it to the vias of other nets."""
    for net, most in (("HV", 4.0), ("B", 0.25)):
        router = Router(board([pad("A", 5, 5), pad(net, 15, 5)]), FlatRules())
        assert _Ground(router).reach("A") == pytest.approx(most + HALF)


def test_a_route_that_changed_is_filed_anew() -> None:
    """The copper looked at is that of the routes as they are now."""
    router = Router(board([pad("A", 5, 5)]), FlatRules())
    ground = _Ground(router)
    for y in (3.0, 9.0):
        router.commit(Route("A", line((5, y), (8, y))))
        ((box, _copper),) = ground.routes()
        assert box == pytest.approx((5 - HALF, y - HALF, 8 + HALF, y + HALF))


def test_what_was_found_is_used_again_until_a_route_near_it_changes() -> None:
    """A net is tidied afresh once the track that was in its way has moved."""
    router = Router(board([pad("A", 2, 10), pad("A", 18, 10), pad("B", 6, 2), pad("B", 14, 2)]), FlatRules())
    detour = Route("A", line((2, 10), (7, 15), (9, 15), (9.2, 15.2), (12.8, 15.2), (18, 10)))
    router.commit(Route("B", line((8, 2), (8, 12), (12, 12), (12, 2))))
    work = Tidy(router, ["A"])
    first = work.straighten(detour)
    assert first is not None
    assert max(c.y1 for _l, c in first.tracks) > 12
    assert work.straighten(detour) is first
    router.commit(Route("B", line((8, 2), (12, 2))))
    second = work.straighten(detour)
    assert second is not None
    assert [(c.y1, c.y2) for _l, c in second.tracks] == [(10, 10)]


def test_tracks_are_cut_where_another_of_their_layer_ends() -> None:
    """A fork in the middle of a track makes two pieces of it, one on the other layer doesn't; doubles go."""
    down = (1, Capsule(6, 0, 6, 5, HALF))
    whole = line((0, 0), (10, 0))
    assert len(_split([*whole, *line((4, 0), (4, 5)), down], [])) == 4
    assert len(_split([*whole, down], [])) == 2
    assert len(_split([*whole, *whole], [])) == 1
    assert [(c.x1, c.x2) for _l, c in _split(whole, [(3, 0), (5, 1)])] == [(0, 3), (3, 10)]


def test_a_ring_beside_a_line_that_is_tidied_stays() -> None:
    """The ring has no place to start from, and is no less the net's copper for that."""
    ring = line((5, 5), (8, 5), (8, 8), (5, 8), (5, 5))
    b = board([pad("A", 2, 14), pad("A", 18, 14)])
    new = straightened(b, Route("A", [*ring, *line((2, 14), (8, 14), (8.2, 14.2), (17, 14.2), (18, 14))]))
    assert len(new.tracks) == 5
    assert {frozenset(ends_of(c)) for _l, c in ring} < {frozenset(ends_of(c)) for _l, c in new.tracks}


def test_a_change_is_worth_what_the_whole_line_saves() -> None:
    """Only the part that changes is priced, and its bends at both ends with it, the forks there too."""
    rng = random.Random(1)  # noqa: S311 (test lines)
    router = Router(board([]), FlatRules())
    net, seen = _Net(router, Route("A"), _Ground(router)), 0
    for _ in range(40):
        way = tuple((rng.uniform(1, 19), rng.uniform(1, 19)) for _ in range(rng.randint(2, 6)))
        work = _Line(net, 0, HALF, [], {way[0]: [rng.uniform(0, 8), 3.0], way[-1]: [1.0]})
        for gain, new, part in work._changes(way):
            assert (new[0], new[-1]) == (way[0], way[-1])
            assert part == new[new.index(part[0]):][:len(part)]
            assert gain == pytest.approx(work._cost(way) - work._cost(new))
            seen += 1
        straight = [n for _g, n, _p in work._changes(way) if set(n) & set(way) == {way[0], way[-1]}]
        assert straight or len(way) == 2, "the whole line can go at once"
    assert seen > 100


def test_bends_at_a_fork_count() -> None:
    """A line that leaves a fork straight on from one of the others has no bend there; the smallest one counts."""
    router = Router(board([]), FlatRules())
    net, turn = _Net(router, Route("A"), _Ground(router)), router.settings.turn_cost
    way = ((5.0, 5.0), (9.0, 5.0))
    for forks, bends in (({}, 0), ({way[0]: [4.0]}, 0), ({way[0]: [4.0, 2.0]}, 0), ({way[0]: [2.0, 1.0]}, 2),
                         ({way[1]: [0.0]}, 0), ({way[1]: [2.0]}, 2), ({way[0]: [3.0], way[1]: [1.0]}, 2)):
        assert _Line(net, 0, HALF, [], forks)._cost(way) == pytest.approx(4 + bends * turn), forks


def test_directions_at_a_fork() -> None:
    """Those in which other lines of the layer leave it, from either of their ends; none where a pad or via stays."""
    router = Router(board([pad("A", 9, 9)]), FlatRules())
    net = _Net(router, Route("A"), _Ground(router))
    lines = [(0, HALF, ((5.0, 5.0), (9.0, 5.0), (9.0, 9.0))), (0, HALF, ((5.0, 1.0), (5.0, 5.0))),
             (1, HALF, ((5.0, 5.0), (1.0, 5.0)))]
    assert net.forks(lines, 0, (5.0, 5.0)) == pytest.approx([0, 6])
    assert net.forks(lines, 1, (5.0, 5.0)) == pytest.approx([4])
    assert net.forks(lines, 0, (9.0, 9.0)) == []


def test_what_a_route_costs() -> None:
    """Length by layer, 45 degrees at a time for bends, vias; where three tracks meet there is no bend."""
    router = Router(rimmed([]), FlatRules(), Settings(edge_room=2.0))
    use = router.settings
    low = [(1, c) for _l, c in line((5, 10), (5, 15), (9, 15))]
    assert _route_cost(router, Route("A", low, [Circle(5, 10, 0.4)])) == pytest.approx(
        9 * use.layer_cost[1] + 2 * use.turn_cost + use.via_cost)
    fork = [*line((5, 10), (9, 10), (9, 14)), *line((9, 10), (12, 10))]
    assert _route_cost(router, Route("A", fork)) == pytest.approx(11)
    assert _route_cost(router, Route("A", line((5, 1), (9, 1)))) == pytest.approx(4 + 4 * use.edge_cost)


def test_room_at_the_edge_has_a_price_by_the_part_of_a_track_in_it() -> None:
    """Nothing beyond the room, all of it inside, a share for a track that leaves it; the track's edge counts."""
    router = Router(rimmed([]), FlatRules(), Settings(edge_room=2.0, cell=0.1))
    use = router.settings
    price = {y: router.edge_price("A", (5, y), (15, y)) for y in (1.0, 2.05, 2.25)}
    assert price == pytest.approx({1.0: 10 * use.edge_cost, 2.05: 10 * use.edge_cost, 2.25: 0.0})
    assert router.edge_price("A", (5, 0.15), (5, 8.15)) == pytest.approx(2 * use.edge_cost, rel=0.1)
    assert router.edge_price("A", (5, 1), (5, 1)) == 0
    dear = router.dear("A")
    assert dear is not None
    assert max(dear) == pytest.approx(use.edge_cost * use.cell)
    assert Router(rimmed([]), FlatRules(), Settings(edge_room=0.0)).dear("A") is None
    assert Router(board([]), FlatRules(), Settings(edge_room=2.0)).dear("A") is None


def test_cells_of_a_track_have_no_gap() -> None:
    """From the cell of one end to that of the other, each beside the last one, on the track's layer."""
    router = Router(board([]), FlatRules())
    grid, a, b = router.grid, (3.0, 4.0), (9.3, 7.7)
    cells = _cells(router, [(1, Capsule(*a, *b, HALF))])
    assert {layer for layer, _c in cells} == {1}
    assert (cells[0][1], cells[-1][1]) == (grid.nearest(*a), grid.nearest(*b))
    for (_k, one), (_l, two) in pairwise(cells):
        assert max(abs(one % grid.nx - two % grid.nx), abs(one // grid.nx - two // grid.nx)) == 1
    assert all(distance(Capsule(*a, *b, 0.0), *grid.centre(c)) < grid.cell for _l, c in cells)


def jogged(*nets: tuple[str, float]) -> tuple[Router, dict[str, Route]]:
    """Return a board with two pads for each net at a height, and its route with a jog."""
    router = Router(board([pad(net, x, y) for net, y in nets for x in (2, 18)]), FlatRules())
    jogs = {net: Route(net, line((2, y), (8, y), (8.2, y + 0.2), (16, y + 0.2), (16.2, y), (18, y)), joined={k, k + 1})
            for k, (net, y) in zip(range(0, 99, 2), nets, strict=False)}
    for route in jogs.values():
        router.commit(route)
    return router, jogs


def test_two_changes_that_do_harm_are_both_taken_back() -> None:
    """What is made again after the first is still known as a change, so the second can be taken back too."""
    router, jogs = jogged(("A", 3), ("B", 6), ("C", 9), ("D", 12), ("E", 15))
    Tidy(router, jogs).run(lambda: all(router.routes[n] is jogs[n] for n in "BD"))
    assert all(router.routes[n] is jogs[n] for n in "BD")
    assert {len(router.routes[n].tracks) for n in "ACE"} == {1}


def test_a_change_that_needs_the_one_taken_back_goes_with_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """B could only be straightened after A was: with A's old route back, B keeps its own."""
    router = Router(board([pad("A", 2, 5), pad("A", 18, 5), pad("B", 2, 9), pad("B", 18, 9)]), FlatRules())
    old = {"A": Route("A", line((2, 5), (6, 9), (14, 9), (18, 5)), joined={0, 1}),
           "B": Route("B", [*line((2, 9), (4, 11), (16, 11)), *line((16, 11), (18, 9))], joined={2, 3})}
    for route in old.values():
        router.commit(route)
    work = Tidy(router, old)
    monkeypatch.setattr(work, "settle", lambda _old: None)   # only the lines are made straight
    work.run(lambda: router.routes["A"] is old["A"])
    assert router.routes["A"] is old["A"]
    assert check(router.board, router.routes.values(), FlatRules()) == []
