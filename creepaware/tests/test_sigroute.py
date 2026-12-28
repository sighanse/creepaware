"""Tests for sigroute.py (pure: small made-up boards, no pcbnew)."""

import dataclasses
import math
import random
from itertools import pairwise

import pytest

from creepaware._internal import path_copper
from creepaware._internal.blocked_cells import EXPAND_LEAST, EXPAND_PER_CELL
from creepaware._internal.board_model import LAYERS, Board, Buckets, Obstacle, Pad, Route, islands
from creepaware._internal.exact_check import check, track_break
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt, Shape, arc_points, bbox, capsule_gap, distance
from creepaware._internal.grid import DIRS, FREE, MULTI, Fill, Grid, blank, mark_cells
from creepaware._internal.necks import Necked, widen
from creepaware._internal.path_copper import END_STEPS, JOIN
from creepaware._internal.path_search import Search
from creepaware._internal.router_settings import DEFAULTS, Settings
from creepaware._internal.sigroute import Router, stretch

TOP, BOTH = frozenset({0}), frozenset({0, 1})


class FlatRules:
    """Every net 0.3 mm wide, vias 0.8 / 0.4, a 0.25 mm gap to other nets, 4 mm to net "HV"."""

    def width(self, net: str) -> float:
        """Return the track width."""
        del net
        return 0.3

    def via(self, net: str) -> tuple[float, float]:
        """Return the via size."""
        del net
        return 0.8, 0.4

    def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return half the mover plus the gap (none to the net's own copper)."""
        half = 0.15 if mover == "track" else 0.4
        if obstacle.kind in ("edge", "keepout"):
            return half + (0.5 if obstacle.kind == "edge" else 0.0)
        if obstacle.net == net:
            return 0.0
        return half + (4.0 if "HV" in (net, obstacle.net) else 0.25)


def square(x: float, y: float, half: float = 0.6) -> Polygon:
    """Return a square pad outline centred on (x, y)."""
    return Polygon(((x - half, y - half), (x + half, y - half), (x + half, y + half), (x - half, y + half)))


def board(pads: list[Pad], extra: list[Obstacle] | None = None, size: float = 20.0) -> Board:
    """Return a board of size x size mm with the pads (also as obstacles) and extra obstacles."""
    obs = [Obstacle(p.net, p.layers, p.shape, "pad", p.ref, i) for i, p in enumerate(pads)]
    return Board((0.0, 0.0, size, size), obs + (extra or []), pads)


def pad(net: str, x: float, y: float, layers: frozenset[int] = TOP, tht: bool = False) -> Pad:
    """Return a 1.2 mm square pad."""
    return Pad(net, layers, square(x, y), x, y, f"P{x:g}_{y:g}", tht)


def test_distance_shapes() -> None:
    """Distances are negative inside, zero on the edge and the plain gap outside."""
    assert distance(Circle(0, 0, 1), 3, 0) == pytest.approx(2)
    assert distance(Capsule(0, 0, 4, 0, 0.5), 2, 1) == pytest.approx(0.5)
    sq = square(0, 0, 1)
    assert distance(sq, 0, 0) == pytest.approx(-1)
    assert distance(sq, 3, 0) == pytest.approx(2)
    assert capsule_gap(Capsule(-5, 3, 5, 3, 0.1), sq) == pytest.approx(1.9)


def test_two_pads_join_with_merged_straight_track() -> None:
    """Two pads on a free board join with a short run of merged segments, no vias."""
    b = board([pad("A", 3, 10), pad("A", 17, 10)])
    routes = Router(b, FlatRules()).run(["A"])
    r = routes["A"]
    assert r.joined == {0, 1}
    assert not r.open
    assert not r.vias
    length = sum(math.hypot(c.x2 - c.x1, c.y2 - c.y1) for _, c in r.tracks)
    assert length == pytest.approx(14, abs=0.6)
    assert len(r.tracks) <= 4
    assert check(b, routes.values(), FlatRules()) == []


class WideRules(FlatRules):
    """Tracks as wide as the pads, 1 mm to other nets."""

    def width(self, net: str) -> float:
        """Return the track width."""
        del net
        return 1.2

    def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return half the mover plus the gap (none to the net's own copper)."""
        half = 0.6 if mover == "track" else 0.4
        return 0.0 if obstacle.net == net else half + 1.0


@pytest.mark.parametrize("fast", [True, False])
def test_a_wide_track_stops_where_it_enters_a_pad_close_to_another(fast: bool) -> None:
    """Pads 0.9 mm apart: a track to the centre would be that close to the other pad, so it ends short, in the pad."""
    pads = [pad("A", 5, 10), pad("A", 15, 6), pad("B", 5, 12.1), pad("B", 15, 16)]
    b, rules = board(pads), WideRules()
    router = Router(b, rules)
    if not fast:
        router.close.fast = None
    routes = router.run(["A", "B"])
    assert all(not r.open for r in routes.values())
    assert check(b, routes.values(), rules) == []
    ends = {net: {(x, y) for _, c in r.tracks for x, y in ((c.x1, c.y1), (c.x2, c.y2))} for net, r in routes.items()}
    for i, p in enumerate(pads):
        assert ((p.x, p.y) in ends[p.net]) == (i in (1, 3)), "only a pad with room gets its track to the centre"
        assert min(distance(p.shape, *e) for e in ends[p.net]) <= -JOIN


def test_a_track_ends_as_deep_in_a_pad_as_fits() -> None:
    """The centre where it fits, else half the track's width in; where less fits, the deepest place that does."""
    p, end, half = pad("A", 5, 5), (3.0, 5.0), 0.15   # the pad's side is at x = 4.4
    assert path_copper._deepest(p, end, half, lambda _at: True) == (5, 5)
    x, y = path_copper._deepest(p, end, half, lambda at: at[0] < 4.9)
    assert y == 5
    assert 4.55 <= x < 4.55 + 2 / END_STEPS + 1e-9
    x, _ = path_copper._deepest(p, end, half, lambda at: at[0] < 4.5)
    assert 4.5 - 2 / END_STEPS - 1e-9 <= x < 4.5, "less than half the width in: as far as it goes"
    assert path_copper._deepest(p, end, half, lambda _at: False) == (5, 5), "nothing fits: left for the check to report"


@pytest.mark.parametrize("strict", [True, False])
def test_the_last_piece_to_a_pads_centre_keeps_off_other_tracks(strict: bool) -> None:
    """A track of another net beside a pad: the piece from the last cell to the centre stops short of it."""
    big = Pad("A", TOP, square(10, 10, 2.0), 10.0, 10.0, "J1")
    b, rules = board([big, pad("A", 3, 8.1), pad("B", 3, 10.45), pad("B", 7, 10.45)]), FlatRules()
    router = Router(b, rules)
    router.commit(Route("B", [(0, Capsule(3, 10.45, 9.9, 10.45, 0.15))], joined={2, 3}))
    cell = router.grid.nearest(8.3, 8.1)
    route = Route("A")
    router.to_copper("A", [(0, cell)], route, strict=strict)
    obstacle = Obstacle("B", TOP, Capsule(3, 10.45, 9.9, 10.45, 0.15), "track")
    short = [c for la, c in route.tracks if track_break(rules, "A", la, c, obstacle, b)]
    assert bool(short) != strict


@pytest.mark.parametrize("fast", [True, False])
def test_a_pad_under_the_end_of_a_wide_track_counts_as_joined(fast: bool) -> None:
    """Pins 1.27 mm apart, 3 mm tracks: the track to one pin covers the next pin of its net, as at a current sensor."""
    class Wide(FlatRules):
        def width(self, net: str) -> float:   # noqa: ARG002  every net is as wide
            return 3.0

        def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
            return 0.0 if obstacle.net == net else (1.5 if mover == "track" else 0.4) + 0.2

    def pin(net: str, y: float) -> Pad:
        shape = Polygon(((14.0, y - 0.3), (16.0, y - 0.3), (16.0, y + 0.3), (14.0, y + 0.3)))
        return Pad(net, TOP, shape, 15.0, y)

    pins = [pin("A", 8.095), pin("A", 9.365), pin("B", 10.635), pin("B", 11.905)]
    b = board([pad("A", 4, 5), *pins, pad("B", 4, 15)])
    router = Router(b, Wide())
    if not fast:
        router.close.fast = None
    routes = router.run(["A", "B"])
    assert check(b, routes.values(), Wide()) == []
    for net, route in routes.items():
        mine = [i for i, p in enumerate(b.pads) if p.net == net]
        assert (route.open, route.joined) == ([], set(mine))
        assert any(distance(t, 15.0, b.pads[i].y) <= 0 for i in mine for _layer, t in route.tracks)


def test_a_track_beside_the_copper_of_an_offset_pad_does_not_join_it() -> None:
    """A pad is known by its place, which may lie off its copper; a hole there is copper all the same."""
    beside = Pad("A", TOP, square(10, 14), 10.0, 10.0, "J1")
    router = Router(board([beside, dataclasses.replace(beside, tht=True), pad("A", 10, 10)]), FlatRules())
    route = Route("A", tracks=[(0, Capsule(4, 10, 16, 10, 0.5))])
    assert [router._covered(route, i) for i in range(3)] == [False, True, True]


class SupplyRules(FlatRules):
    """Net "V" 1.0 mm wide, the others 0.3 mm."""

    def width(self, net: str) -> float:
        """Return the track width."""
        return 1.0 if net == "V" else 0.3

    def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return FlatRules' answer for the wider track."""
        keep = super().inflate(net, obstacle, mover)
        return keep + 0.35 if keep and net == "V" and mover == "track" else keep


def test_a_neck_is_thin_only_where_the_full_width_does_not_fit() -> None:
    """A wall of pads with 1.2 mm between them: 1 mm plus two gaps of 0.25 mm don't fit, 0.4 mm do."""
    wall = [pad("X", 10, y, BOTH) for y in (0.6, 3, 5.4, 7.8, 10.2, 12.6, 15, 17.4, 19.4)]
    b, rules = board([pad("V", 3, 9, BOTH), pad("V", 17, 9, BOTH), *wall]), SupplyRules()
    assert Router(b, rules, Settings(cell=0.1)).run(["V"])["V"].open
    router = Router(b, Necked(rules, {"V": 0.4}), Settings(cell=0.1))
    assert not router.run(["V"])["V"].open
    [(net, thin)] = widen(router, rules, ["V"]).items()
    route = router.routes[net]
    lengths = {w: sum(math.hypot(c.x2 - c.x1, c.y2 - c.y1) for _, c in route.tracks if c.r == w / 2)
               for w in (0.4, 1.0)}
    assert 1.0 < thin < 5.0
    assert lengths[0.4] == pytest.approx(thin)
    assert lengths[1.0] > 9.0
    assert check(b, [route], rules) == []


def test_necked_rules_change_only_the_track_width() -> None:
    """The gap stays, vias stay, other nets stay, and a neck is never wider than the net's own track."""
    rules = SupplyRules()
    thin = Necked(rules, {"V": 0.4, "A": 2.0})
    other = Obstacle("X", TOP, Circle(0, 0, 1), "pad")
    assert (thin.width("V"), thin.width("A"), thin.width("B")) == (0.4, 0.3, 0.3)
    assert thin.inflate("V", other, "track") - 0.2 == pytest.approx(rules.inflate("V", other, "track") - 0.5)
    assert thin.inflate("V", other, "via") == rules.inflate("V", other, "via")
    assert thin.inflate("V", Obstacle("V", TOP, Circle(0, 0, 1), "pad"), "track") == 0
    assert thin.via("V") == rules.via("V")


def test_the_search_limit_grows_with_the_grid() -> None:
    """Small grids keep the old limit, big ones get more; a limit that is set stays."""
    assert Router(board([], size=20), FlatRules()).limit == EXPAND_LEAST
    big = Router(board([], size=100), FlatRules(), Settings(cell=0.1))
    assert big.limit == EXPAND_PER_CELL * big.grid.n > EXPAND_LEAST
    assert Router(board([], size=20), FlatRules(), Settings(max_expand=7)).limit == 7


def test_detour_keeps_the_gap_to_a_high_voltage_pad() -> None:
    """A track bends round an HV pad in its way and keeps the 4 mm gap (exact check)."""
    b = board([pad("A", 2, 10), pad("A", 18, 10), pad("HV", 10, 10)])
    routes = Router(b, FlatRules()).run(["A"])
    assert not routes["A"].open
    assert check(b, routes.values(), FlatRules()) == []
    near = min(capsule_gap(c, square(10, 10)) for _, c in routes["A"].tracks)
    assert near >= 4.0 - 1e-6


def test_costs_come_from_the_settings() -> None:
    """The bottom layer made cheap draws a track down there; made dear, or by default, it stays on top."""
    pads = [pad("A", 3, 10, BOTH, tht=True), pad("A", 17, 10, BOTH, tht=True)]
    for settings, layer in ((Settings(layer_cost=(3.0, 1.0)), 1), (DEFAULTS, 0)):
        route = Router(board(pads), FlatRules(), settings).run(["A"])["A"]
        assert {on for on, _ in route.tracks} == {layer}


@pytest.mark.parametrize(("name", "value"), [
    ("cell", 0.0), ("cell", math.nan), ("layer_cost", (1.0, 0.0)), ("layer_cost", (1.0,)), ("via_cost", -1.0),
    ("turn_cost", math.inf), ("price_growth", 0.5), ("max_expand", 0), ("start_tries", 0), ("rounds", -1)])
def test_settings_no_search_can_use_are_refused(name: str, value: object) -> None:
    """A wrong setting is named at once, not met as an endless or empty search."""
    with pytest.raises(ValueError, match=name):
        Settings(**{name: value})   # type: ignore[arg-type]


def test_wall_on_top_forces_a_via() -> None:
    """A wall across the top layer is crossed on the bottom layer through two vias."""
    wall = Obstacle("W", TOP, Polygon(((9, 0), (11, 0), (11, 20), (9, 20))), "pad")
    b = board([pad("A", 3, 10), pad("A", 17, 10)], [wall])
    routes = Router(b, FlatRules()).run(["A"])
    r = routes["A"]
    assert not r.open
    assert len(r.vias) == 2
    assert any(layer == 1 for layer, _ in r.tracks)
    assert check(b, routes.values(), FlatRules()) == []


def test_through_hole_pad_changes_layer_without_a_via() -> None:
    """A path may change layer inside a through-hole pad of its own net, with no via there."""
    wall = Obstacle("W", TOP, Polygon(((12, 0), (14, 0), (14, 20), (12, 20))), "pad")
    tht = pad("A", 8, 10, BOTH, tht=True)
    b = board([pad("A", 3, 10), tht, pad("A", 17, 10, frozenset({1}))], [wall])
    routes = Router(b, FlatRules()).run(["A"])
    r = routes["A"]
    assert not r.open
    assert not r.vias
    assert check(b, routes.values(), FlatRules()) == []


def test_boxed_in_pad_is_reported_open() -> None:
    """A pad walled in on both layers by a keep-out ring stays open, the rest of the net still joins."""
    ring = [Obstacle("", BOTH, Capsule(*a, *c, 0.2), "keepout")
            for a, c in (((13, 7), (17, 7)), ((17, 7), (17, 13)), ((17, 13), (13, 13)), ((13, 13), (13, 7)))]
    b = board([pad("A", 3, 10), pad("A", 3, 16), pad("A", 15, 10)], ring)
    routes = Router(b, FlatRules()).run(["A"])
    assert routes["A"].open == [2]
    assert routes["A"].joined == {0, 1}


def test_sealed_pad_is_proved_unreachable_without_a_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """The flood fill proves the walled-in pad unreachable, so A* never runs; an open pad still routes."""
    ring = [Obstacle("", BOTH, Capsule(*a, *c, 0.2), "keepout")
            for a, c in (((13, 7), (17, 7)), ((17, 7), (17, 13)), ((17, 13), (13, 13)), ((13, 13), (13, 7)))]
    b = board([pad("A", 3, 10), pad("A", 15, 10), pad("A", 3, 16)], ring)
    router = Router(b, FlatRules())
    router.close.fast = None   # the Python search: the C one needs no proof, giving up costs it milliseconds
    expanded: list[int] = []
    real = Search.expand

    def counting(self: Search, state: int, g: float, came: int) -> None:
        expanded.append(state)
        real(self, state, g, came)

    monkeypatch.setattr(Search, "expand", counting)
    tree = {layer: set(cells) for layer, cells in router.pad_cells(0, "A").items()}
    assert router.search("A", tree, 1) is None
    assert expanded == []
    assert router.search("A", tree, 2) is not None


def test_multi_pad_net_grows_one_tree() -> None:
    """Four pads of one net all join, with fewer track runs than four separate pad-to-pad links."""
    b = board([pad("A", 3, 3), pad("A", 17, 3), pad("A", 3, 17), pad("A", 17, 17)])
    routes = Router(b, FlatRules()).run(["A"])
    assert routes["A"].joined == {0, 1, 2, 3}
    assert check(b, routes.values(), FlatRules()) == []


def test_two_nets_keep_their_gap() -> None:
    """Two nets routed across each other's way keep their gap, one goes round or under the other."""
    b = board([pad("A", 3, 10), pad("A", 17, 10), pad("B", 10, 3), pad("B", 10, 17)])
    routes = Router(b, FlatRules()).run(["A", "B"])
    assert not routes["A"].open
    assert not routes["B"].open
    assert check(b, routes.values(), FlatRules()) == []


def test_nets_with_the_same_rules_share_one_profile() -> None:
    """Same-rule nets share a grid profile, yet each still keeps its gap to the other's pads; HV gets its own."""
    b = board([pad("A", 3, 10), pad("A", 17, 10), pad("B", 10, 3), pad("B", 10, 17), pad("HV", 3, 3),
               pad("HV", 3, 17)], size=24.0)
    router = Router(b, FlatRules())
    assert router.profile("A") is router.profile("B")
    assert router.profile("HV") is not router.profile("A")
    routes = router.run(["A", "B", "HV"])
    assert all(not r.open for r in routes.values())
    assert check(b, routes.values(), FlatRules()) == []


def rect(x0: float, y0: float, x1: float, y1: float, layers: frozenset[int] = BOTH) -> Obstacle:
    """Return a rectangular keep-out."""
    return Obstacle("", layers, Polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1))), "keepout")


class AreaRules(FlatRules):
    """FlatRules that know the rule areas."""

    def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return half the mover's size for what the area keeps out, else 0."""
        if obstacle.kind in ("no_tracks", "no_vias", "no_pour"):
            barred = {"no_tracks": "track", "no_vias": "via"}.get(obstacle.kind) == mover
            return super().inflate(net, dataclasses.replace(obstacle, kind="keepout"), mover) if barred else 0.0
        return super().inflate(net, obstacle, mover)


@pytest.mark.parametrize("fast", [True, False], ids=["C", "Python"])
@pytest.mark.parametrize(("kind", "free"), [("no_tracks", (0, 1, 1)), ("no_vias", (1, 0, 1)), ("no_pour", (1, 1, 0)),
                                            ("keepout", (0, 0, 0))])
def test_an_area_bars_only_what_it_forbids(kind: str, free: tuple[int, int, int], fast: bool) -> None:
    """Whether a track, a via and a pour may stand in its middle; beside it, and on the other layer, all may."""
    area = dataclasses.replace(rect(6, 6, 14, 14, TOP), kind=kind)
    router = Router(board([pad("A", 3, 3), pad("A", 17, 17)], [area]), AreaRules())
    if not fast:
        router.close.fast = None
    mid, beside = (router.grid.nearest(x, 10) for x in (10, 3))
    (tracks, vias), (pour, stitch) = router.passable("A"), router.plane_cells("A")
    assert (tracks[0][mid], vias[mid], pour[0][mid]) == free
    assert (tracks[0][beside], vias[beside], pour[0][beside]) == (1, 1, 1)
    assert (tracks[1][mid], pour[1][mid]) == (1, 1)
    assert stitch == vias


def test_each_of_several_areas_without_pours_is_kept() -> None:
    """Every one bars the pour, also when it is asked twice: the cells kept for one never stand for another."""
    areas = [dataclasses.replace(rect(x, 6, x + 1, 14), kind="no_pour") for x in (4, 7, 10, 13)]
    router = Router(board([pad("A", 2, 3), pad("A", 17, 17)], areas), AreaRules())
    for _ in range(2):
        pour, _stitch = router.pour_cells("A")
        assert [pour[0][router.grid.nearest(x + 0.5, 10)] for x in (4, 7, 10, 13)] == [0, 0, 0, 0]


def test_a_pour_joins_pads_through_an_area_without_tracks_only() -> None:
    """A band without tracks across the board parts the tracks' sides, not the pour's; one without pours does."""
    pads = [pad("A", 3, 10, TOP), pad("A", 17, 10, TOP)]
    for kind, groups in (("no_tracks", 1), ("no_pour", 2)):
        band = dataclasses.replace(rect(9, 0, 11, 20), kind=kind)
        assert len(Router(board(pads, [band]), AreaRules()).plane_islands("A")) == groups, kind


def test_rip_up_frees_the_gap_another_net_blocks() -> None:
    """A route that blocks both gaps in a wall is ripped, the blocked net routes, the ripped one goes round.

    Top layer only; a wall at y = 10 with two one-track gaps. B already runs up through one gap and down through
    the other (committed by hand), so A, which must cross the wall, has no way. Retrying A rips B, routes A and
    routes B again below the wall: every pad joins and the exact check is clean.
    """
    walls = [rect(0, 0, 24, 20, frozenset({1})), rect(0, 9.8, 9.6, 10.2), rect(10.4, 9.8, 19.6, 10.2),
             rect(20.4, 9.8, 24, 10.2)]
    pads = [pad("A", 10, 5), pad("A", 10, 15), pad("B", 3, 15), pad("B", 21, 15)]
    b = Board((0, 0, 24, 20), [*board(pads).obstacles, *walls], pads)
    router = Router(b, FlatRules())
    pts = [(3, 15), (3, 12), (10, 12), (10, 8), (20, 8), (20, 12), (21, 12), (21, 15)]
    router.profile("B")
    router.commit(Route("B", [(0, Capsule(*p, *q, 0.15)) for p, q in pairwise(pts)],
                        joined={2, 3}))
    routes = router.run(["A"])
    assert routes["A"].joined == {0, 1}
    assert routes["B"].joined == {2, 3}
    assert router.rips == {"A": 1, "B": 1}
    assert check(b, routes.values(), FlatRules()) == []


def test_rip_up_without_gain_is_undone() -> None:
    """When ripping can't help (a pad boxed in), the routes stay exactly as they were."""
    ring = [rect(12.8, 6.8, 17.2, 7.2), rect(12.8, 12.8, 17.2, 13.2), rect(12.8, 6.8, 13.2, 13.2),
            rect(16.8, 6.8, 17.2, 13.2)]
    b = board([pad("A", 3, 10), pad("A", 15, 10), pad("B", 3, 3), pad("B", 10, 3)], ring)
    router = Router(b, FlatRules())
    routes = router.run(["A", "B"])
    assert routes["A"].open == [1]
    assert routes["B"].joined == {2, 3}
    assert check(b, routes.values(), FlatRules()) == []


def test_check_reports_a_track_too_close() -> None:
    """check() names a track that comes closer to another net than the gap."""
    b = board([pad("A", 3, 10), pad("B", 10, 10.5)])
    bad = Route("A", tracks=[(0, Capsule(3, 10, 17, 10, 0.15))])
    problems = check(b, [bad], FlatRules())
    assert problems
    assert "from pad B" in problems[0]


def test_grid_cells_within_and_marks() -> None:
    """cells_within finds the cells near a shape; a second owner turns a cell MULTI."""
    g = Grid((0, 0, 4, 4), 1.0)
    cells = g.cells_within(Circle(2, 2, 0.1), 0.8)
    assert sorted(cells) == [5, 6, 9, 10]
    marks = blank(g.n)
    mark_cells(marks, cells, 3)
    mark_cells(marks, [5], 3)
    mark_cells(marks, [6], 4)
    assert (marks[5], marks[6], marks[0]) == (3, MULTI, FREE)


@pytest.mark.parametrize("reach", [0.0, 0.3, 1.7, 4.0])
def test_cells_within_agrees_with_the_distance_of_every_cell(reach: float) -> None:
    """The row-by-row cells are exactly those whose centre is closer than reach, for every kind of shape.

    The polygon is a star with a notch: concave corners, a bay and edges at every angle. Shapes hang over the edge.
    """
    pts = []
    for k in range(40):
        a = 2 * math.pi * k / 40
        r = 6.0 if k % 2 else 3.0 + (k % 7) * 0.3
        pts.append((12 + r * math.cos(a), 12 + r * math.sin(a)))
    g = Grid((0.0, 0.0, 24.0, 24.0), 0.2)
    shapes: list[Shape] = [Polygon(tuple(pts)), Circle(0.33, 5.1, 1.21), Capsule(3.1, 2.2, 9.7, 7.3, 0.41),
                           Capsule(20.03, 1.0, 20.03, 30.0, 0.5), Capsule(2.0, 20.07, 9.0, 20.07, 0.3),
                           Capsule(9, 9, 9, 9, 1.03), square(23.5, 23.5)]
    for shape in shapes:
        want = [i for i in range(g.n) if distance(shape, *g.centre(i)) < reach - 1e-7]
        got = g.cells_within(shape, reach)
        limit = {i for i in range(g.n) if abs(distance(shape, *g.centre(i)) - reach) <= 1e-7}
        assert got == sorted(set(got))
        assert set(want) <= set(got) <= set(want) | limit


def test_negotiation_gives_legal_complete_routes() -> None:
    """Negotiated routing of nets that must share a wall's two gaps ends complete, legal and with no conflict.

    Top layer only. A and B both cross the wall; the shortest way for each is the left gap, so in the first
    rounds they overlap there, the price drives one to the right gap, and nothing needs the strict clean-up.
    """
    walls = [rect(0, 0, 24, 20, frozenset({1})), rect(0, 9.8, 9.6, 10.2), rect(10.4, 9.8, 19.6, 10.2),
             rect(20.4, 9.8, 24, 10.2)]
    pads = [pad("A", 9, 5), pad("A", 9, 15), pad("B", 11, 4), pad("B", 11, 16)]
    b = Board((0, 0, 24, 20), [*board(pads).obstacles, *walls], pads)
    log: list[str] = []
    router = Router(b, FlatRules(), log=log.append)
    routes = router.negotiate(["A", "B"])
    assert routes["A"].joined == {0, 1}
    assert routes["B"].joined == {2, 3}
    rounds = [m for m in log if m.startswith("negotiation round")]
    assert rounds[0].startswith("negotiation round 1: 2 nets")   # both took the left gap at first
    assert ": 0 nets" in rounds[-1]
    assert check(b, routes.values(), FlatRules()) == []
    assert not router.rips


def test_plane_islands_split_by_a_wall_and_joined_by_stitching_vias() -> None:
    """A wall cuts the top layer in two: with the bottom blocked the pour makes two islands, with it free, one.

    A third pad walled in on its own (a ring of keep-out) is an island of one either way.
    """
    pads = [pad("G", 5, 5), pad("G", 15, 5), pad("G", 5, 15), pad("G", 15, 15)]
    wall = rect(0, 9.6, 20, 10.4, frozenset({0}))
    bottom = rect(0, 0, 20, 20, frozenset({1}))
    split = Router(board(pads, [wall, bottom]), FlatRules()).plane_islands("G")
    assert sorted(map(sorted, split)) == [[0, 1], [2, 3]]
    joined = Router(board(pads, [wall]), FlatRules()).plane_islands("G")
    assert joined == [[0, 1, 2, 3]]
    ring = [rect(12, 12, 18, 12.6), rect(12, 17.4, 18, 18), rect(12, 12, 12.6, 18), rect(17.4, 12, 18, 18)]
    alone = Router(board(pads, ring), FlatRules()).plane_islands("G")
    assert alone == [[0, 1, 2], [3]]


def test_negotiate_with_no_rounds_routes_strictly() -> None:
    """negotiate(nets, 0) skips the priced rounds and routes everything under the strict rules (was a KeyError)."""
    pads = [pad("A", 5, 5), pad("A", 15, 5), pad("B", 5, 15), pad("B", 15, 15)]
    routes = Router(board(pads), FlatRules()).negotiate(["A", "B"], 0)
    assert routes["A"].joined == {0, 1}
    assert routes["B"].joined == {2, 3}


def test_queue_breaks_span_ties_by_name() -> None:
    """Nets of equal span are routed in name order, whatever order they come in (no PYTHONHASHSEED effect)."""
    pads = [pad(n, 2 + 4 * k, 5) for k, n in enumerate("CAB")] + [pad(n, 2 + 4 * k, 9) for k, n in enumerate("CAB")]
    r = Router(board(pads), FlatRules())
    assert r._queue(["C", "B", "A"]) == r._queue(["A", "C", "B"]) == ["A", "B", "C"]


def test_a_sealed_central_pad_leaves_the_rest_of_the_net_routable() -> None:
    """The most central pad walled in on its own stays open; the other pads still join each other."""
    pads = [pad("A", 10, 10), pad("A", 3, 3), pad("A", 17, 3)]
    ring = [rect(8, 8, 12, 8.4), rect(8, 11.6, 12, 12), rect(8, 8, 8.4, 12), rect(11.6, 8, 12, 12)]
    route, _ = Router(board(pads, ring), FlatRules()).route_net("A")
    assert route.open == [0]
    assert route.joined == {1, 2}


def test_a_pad_smaller_than_a_cell_is_reached_by_copper() -> None:
    """A pad holding no cell centre is joined through its nearest cell plus a stub to its centre."""
    tiny = Pad("A", TOP, square(10.1, 10.1, 0.05), 10.1, 10.1, "TINY")
    pads = [pad("A", 4, 4), tiny]
    b = board(pads)
    route, _ = Router(b, FlatRules()).route_net("A")
    assert route.joined == {0, 1}
    assert any(capsule_gap(cap, tiny.shape) <= 0 for _l, cap in route.tracks)
    assert check(b, [route], FlatRules()) == []


def test_sealed_is_false_when_the_ends_already_touch() -> None:
    """Source and goal sharing a state are joined, never reported sealed."""
    r = Router(board([pad("A", 5, 5), pad("A", 15, 5)]), FlatRules())
    s = Search(r, "A", {0: [7]}, soft=False)
    assert s.sealed({7}, {7}) is False


def test_bad_grids_boards_and_layers_are_refused() -> None:
    """Non-finite or empty areas, a zero cell, a grid over MAX_CELLS and inner layers raise ValueError."""
    for area, cell in (((0, 0, math.inf, 10), 0.2), ((0, 0, 10, 10), 0.0), ((0, 0, 10, -1), 0.2),
                       ((0, 0, 5000, 5000), 0.2), ((0, 0, 1e9, 0), 0.2)):   # the last: a long line, no area
        with pytest.raises(ValueError, match="routing area"):
            Grid(area, cell)
    inner = Pad("A", frozenset({2}), square(5, 5), 5, 5)
    with pytest.raises(ValueError, match="layers"):
        Router(board([inner, pad("A", 9, 9)]), FlatRules())


@pytest.mark.parametrize(("a", "m", "b"), [((10, 0), (0, 10), (-10, 0)), ((10, 0), (0, -10), (-10, 0)),
                                           ((0, 0), (1, 1), (2, 2))])
def test_arc_points_follow_the_arc_through_its_mid_point(a: Pt, m: Pt, b: Pt) -> None:
    """Points run from a to b on the circle through a, m, b on m's side, at most step apart; a line stays a line."""
    pts = arc_points(a, m, b, 0.5)
    assert pts[0] == a
    assert pts[-1] == b
    assert max(math.dist(p, q) for p, q in pairwise(pts)) <= 0.5 + 1e-9 or len(pts) == 3
    if len(pts) > 3:   # a real arc: every point on the circle, and the far side of m never visited
        assert all(abs(math.hypot(*p) - 10) < 1e-9 for p in pts)
        assert all(p[1] * m[1] >= -1e-9 for p in pts)


def _snapshot(router: Router) -> list[tuple[bytes, ...]]:
    """Return every profile's occupancy as bytes, for comparing two ways of getting there."""
    return [(*(a.tobytes() for a in p.occ), p.vocc.tobytes()) for p in router.profiles.values()]


def test_rip_matches_a_router_that_never_had_the_route() -> None:
    """Taking one route off leaves exactly the occupancy the other routes give on a fresh router."""
    b = board([pad("A", 3, 8), pad("A", 17, 8), pad("B", 3, 9.5), pad("B", 17, 9.5), pad("C", 3, 11),
               pad("C", 17, 11)])
    router, fresh = Router(b, FlatRules()), Router(b, FlatRules())
    assert all(not r.open for r in router.run(["A", "B", "C"]).values())
    assert any(max(p.vocc) > 1 for p in router.profiles.values())   # the routes do share cells
    router.rip("B")
    for net in "ABC":
        fresh.profile(net)
    for net in "AC":
        fresh.commit(Route(net, tracks=router.routes[net].tracks, vias=router.routes[net].vias))
    assert _snapshot(router) == _snapshot(fresh)


def test_passable_leaves_out_the_nets_own_route_and_prices_others() -> None:
    """A cell only the net's own route covers is free; another route's cell is 0, or 2 when soft."""
    b = board([pad("A", 3, 5), pad("A", 17, 5), pad("B", 3, 15), pad("B", 17, 15)])
    router = Router(b, FlatRules())
    router.run(["A", "B"])
    on_a, on_b = (router.routes[net].path[len(router.routes[net].path) // 2][1] for net in "AB")   # halfway along each
    hard, soft = router.passable("A")[0][0], router.passable("A", soft=True)[0][0]
    assert (hard[on_a], hard[on_b]) == (1, 0)
    assert (soft[on_a], soft[on_b]) == (1, 2)


@pytest.mark.parametrize("seed", range(6))
def test_fill_reaches_what_a_step_by_step_flood_reaches(seed: int) -> None:
    """The bit-mask fill of a random maze gives the cells a plain flood finds, layer changes included."""
    rng = random.Random(seed)  # noqa: S311 (a test maze, not crypto)
    nx, ny = 19, 13
    n = nx * ny
    walk = [bytes(rng.random() < 0.62 for _ in range(n)) for _ in LAYERS]
    via, tht = bytes(rng.random() < 0.05 for _ in range(n)), {rng.randrange(n)}
    start = rng.randrange(n)
    seen, todo = {(0, start)}, [(0, start)]
    while todo:
        layer, i = todo.pop()
        iy, ix = divmod(i, nx)
        steps = [(layer, (iy + dy) * nx + ix + dx) for dx, dy in DIRS
                 if 0 <= ix + dx < nx and 0 <= iy + dy < ny and walk[layer][(iy + dy) * nx + ix + dx]]
        if i in tht or (via[i] and walk[1 - layer][i]):
            steps.append((1 - layer, i))
        for s in steps:
            if s not in seen:
                seen.add(s)
                todo.append(s)
    fill = Fill(nx, walk, via, tht)
    got = fill.reach([fill.cells([start], n), 0])
    assert got == [fill.cells([i for la, i in seen if la == layer], n) for layer in LAYERS]


def test_undone_rip_up_restores_the_occupancy_exactly() -> None:
    """A rip-up attempt that gains nothing leaves the routes and every profile's occupancy as they were."""
    ring = [rect(12.8, 6.8, 17.2, 7.2), rect(12.8, 12.8, 17.2, 13.2), rect(12.8, 6.8, 13.2, 13.2),
            rect(16.8, 6.8, 17.2, 13.2)]
    b = board([pad("A", 3, 10), pad("A", 15, 10), pad("B", 3, 3), pad("B", 10, 3)], ring)
    router = Router(b, FlatRules())
    router.commit(router.route_net("B")[0])
    router.commit(router.route_net("A")[0])
    routes, before = dict(router.routes), _snapshot(router)
    router.retry("A")
    assert router.routes == routes
    assert _snapshot(router) == before


def test_buckets_find_what_a_full_scan_finds() -> None:
    """The final check's bucket index returns exactly the obstacles a scan of all of them finds within reach."""
    obs = [Obstacle("N", BOTH, Circle(x * 1.7 % 19, x * 3.1 % 19, 0.3 + x % 3 * 0.4), "pad")
           for x in range(60)] + [rect(0, 0, 20, 0.2), rect(4, 4, 16, 16)]
    near = Buckets(obs, (0, 0, 20, 20), size=2.0)
    for box in [(1, 1, 1.5, 1.5), (9, 9, 9, 9), (18, 2, 19.5, 3), (-3, -3, -2.5, -2.5)]:
        for reach in (0.0, 0.7, 3.0):
            want = [ob for ob in obs if (q := bbox(ob.shape))[0] - reach <= box[2] and box[0] <= q[2] + reach
                    and q[1] - reach <= box[3] and box[1] <= q[3] + reach]
            assert near.around(box, reach) == want


def test_grow_takes_the_nearest_open_pad_next() -> None:
    """A tree grows to the pad nearest any joined pad: a row of pads is joined in order along the row."""
    b = board([pad("A", 2 + 3 * k, 10) for k in range(6)])
    router = Router(b, FlatRules())
    route, _ = router._grow("A", 0, [5, 3, 1, 4, 2], soft=False, pres=None)
    assert route.joined == set(range(6))
    assert not route.open
    assert check(b, [route], FlatRules()) == []


@pytest.mark.parametrize("fast", [True, False])
def test_no_track_starts_inside_another_routes_keep_out(fast: bool) -> None:
    """A track starts only on cells of its pad that other nets leave free; the rip-up probe may start on any."""
    b = board([pad("A", 3, 10), pad("A", 17, 10), pad("B", 10, 3), pad("B", 10, 17)])
    router = Router(b, FlatRules())
    if not fast:
        router.close.fast = None
    occ = router.profile("A").occ
    tree = {layer: set(cells) for layer, cells in router.pad_cells(0, "A").items()}
    keep = min(tree[0])
    for c in tree[0] - {keep}:   # as if B's keep-out covered all of A's first pad but one cell
        occ[0][c] = 1
    path = router.search("A", tree, 1)
    assert path is not None
    assert path[0] == (0, keep)
    occ[0][keep] = 1
    assert router.search("A", tree, 1) is None
    assert router.search("A", tree, 1, soft=True) is not None


@pytest.mark.parametrize("fast", [True, False])
def test_no_side_change_in_a_pad_onto_a_taken_cell(fast: bool) -> None:
    """A through-hole pad changes sides for free only where other nets leave both sides free."""
    both = frozenset({0, 1})
    b = board([pad("A", 3, 10, both, tht=True), pad("A", 17, 10, frozenset({1}))])
    router = Router(b, FlatRules())
    if not fast:
        router.close.fast = None
    occ, cells = router.profile("A").occ, router.tht_cells("A")
    keep = min(cells)
    for c in cells - {keep}:
        occ[1][c] = 1
    path = router.search("A", {0: set(cells)}, 1)
    assert path is not None
    assert next(c for layer, c in path if layer == 1) == keep


def test_check_files_far_off_shapes_at_the_board_edge() -> None:
    """A shape far off the board costs a few buckets, not millions; a non-finite one is refused by name."""
    far = Obstacle("X", TOP, Capsule(0, 0, 20000, 20000, 0.1), "edge", "stray")
    near = Buckets([far], (0, 0, 20, 20), size=2.0)
    assert sum(len(v) for v in near.buckets.values()) <= 11 * 11
    assert near.around((5, 5, 6, 6), 1.0) == [far]
    with pytest.raises(ValueError, match="stray"):
        Buckets([Obstacle("X", TOP, Circle(math.nan, 0, 1), "pad", "stray")], (0, 0, 20, 20))


def test_committing_a_net_again_replaces_its_route() -> None:
    """A second route for a net replaces the first's occupancy (it used to stay for good, unremovable)."""
    b = board([pad("A", 3, 10), pad("A", 17, 10)])
    low = Route("A", tracks=[(0, Capsule(3, 5, 17, 5, 0.15))])
    high = Route("A", tracks=[(0, Capsule(3, 15, 17, 15, 0.15))])
    router, fresh = Router(b, FlatRules()), Router(b, FlatRules())
    router.profile("A"), fresh.profile("A")
    router.commit(low)
    router.commit(high)
    fresh.commit(high)
    assert _snapshot(router) == _snapshot(fresh)


def test_check_measures_the_drills_of_route_vias() -> None:
    """A via whose drill comes closer to another net's track than the hole gap is reported."""
    class HoleRules(FlatRules):
        def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
            """Return FlatRules' answer, but 1.5 mm from a drill of another net."""
            if obstacle.kind == "hole" and obstacle.net != net:
                return 1.5
            return super().inflate(net, obstacle, mover)

    b = board([pad("A", 3, 3), pad("B", 3, 17)])
    via = Route("A", vias=[Circle(10, 10, 0.4)])
    track = Route("B", tracks=[(0, Capsule(5, 11.2, 15, 11.2, 0.15))])   # 1.2 mm from the drill centre
    assert any("hole A" in p for p in check(b, [via, track], HoleRules()))
    assert check(b, [via, track], FlatRules()) == []


class NoViaInPadRules(FlatRules):
    """FlatRules plus no via within 0.2 mm of an SMD pad of any net (KiCad physical_hole_clearance)."""

    def via_keep(self, net: str, obstacle: Obstacle) -> float:
        """Return the via drill radius plus 0.2 mm from SMD pads, nothing from other obstacles."""
        del net
        return 0.2 + 0.2 if obstacle.kind == "pad" else 0.0


def test_via_keeps_off_smd_pads_of_its_own_net() -> None:
    """A top pad joined to a bottom pad: without the rule a via may sit in a pad, with it none comes near one."""
    bottom = frozenset({1})
    pads = [pad("A", 4, 10), pad("A", 16, 10, bottom)]
    b = board(pads)
    routes = Router(b, NoViaInPadRules()).run(["A"])
    r = routes["A"]
    assert not r.open
    assert r.vias
    for v in r.vias:
        for p in pads:
            assert distance(p.shape, v.x, v.y) >= 0.4 - 1e-9   # drill radius 0.2 + 0.2 mm
    assert check(b, routes.values(), NoViaInPadRules()) == []


def test_nets_with_different_via_keep_do_not_share_a_grid() -> None:
    """A rule that keeps only net A's vias off SMD pads must not leak to net B, nor be lost, through a shared grid."""
    class OnlyA(FlatRules):
        """via_keep for net A alone."""

        def via_keep(self, net: str, obstacle: Obstacle) -> float:
            """Return 0.4 mm from SMD pads for net A, nothing for others."""
            return 0.4 if net == "A" and obstacle.kind == "pad" else 0.0

    b = board([pad("A", 4, 4), pad("A", 16, 4), pad("B", 4, 14), pad("B", 16, 14)])
    router = Router(b, OnlyA())
    assert router.profile("A") is not router.profile("B")
    at = router.grid.nearest(4, 4)
    assert router.profile("A").vfixed[at] == MULTI
    assert router.profile("B").vfixed[at] == router.net_id["A"]


def test_check_reports_a_via_in_the_nets_own_pad_and_beside_its_own_drill() -> None:
    """check() holds a net to via_keep even against its own copper, but not against the via itself."""
    class Keep(FlatRules):
        """0.4 mm from SMD pads, 0.7 mm from drills."""

        def via_keep(self, net: str, obstacle: Obstacle) -> float:
            """Return the distance a via centre keeps whatever the net."""
            del net
            return {"pad": 0.4, "hole": 0.7}.get(obstacle.kind, 0.0)

    b = board([pad("A", 4, 4), pad("A", 16, 4)], [Obstacle("A", BOTH, Circle(10, 10, 0.5), "hole", "J1")])
    clean = Route("A", vias=[Circle(8, 4, 0.4)])
    assert check(b, [clean], Keep()) == []
    in_pad = check(b, [Route("A", vias=[Circle(4, 4, 0.4)])], Keep())
    assert len(in_pad) == 1
    assert "from pad A" in in_pad[0]
    by_drill = check(b, [Route("A", vias=[Circle(11, 10, 0.4)])], Keep())
    assert len(by_drill) == 1
    assert "from hole A J1" in by_drill[0]


@pytest.mark.parametrize(("extra", "what"), [
    ([Obstacle("A", TOP, Circle(10, 10, 0.6), "pad", "R1")], "pad A R1"),
    ([Obstacle("A", BOTH, Circle(10, 10, 0.5), "hole", "J1")], "hole A J1")])
def test_check_sees_a_via_centred_on_a_round_pad_or_drill(extra: list[Obstacle], what: str) -> None:
    """Only the via's own copper is skipped, not whatever else is a circle at the same point."""
    class Keep(FlatRules):
        """0.4 mm from pads, 0.7 mm from drills."""

        def via_keep(self, net: str, obstacle: Obstacle) -> float:
            """Return the distance a via centre keeps whatever the net."""
            del net
            return {"pad": 0.4, "hole": 0.7}.get(obstacle.kind, 0.0)

    found = check(board([], extra), [Route("A", vias=[Circle(10, 10, 0.4)])], Keep())
    assert len(found) == 1
    assert what in found[0]


def test_tight_pin_gets_a_stub_and_routes() -> None:
    """A pin whose neighbours leave less room than the grid's rounding is left by a straight, exactly checked track."""
    def pin(net: str, y: float) -> Pad:
        shape = Polygon(((4, y - 0.3), (5.8, y - 0.3), (5.8, y + 0.3), (4, y + 0.3)))
        return Pad(net, TOP, shape, 4.9, y, f"U{y:g}")

    pads = [pin("B", 4.2), pin("A", 5.0), pin("C", 5.8), pad("A", 15, 5)]   # track centre to pin edge 0.5, asked 0.4
    b = board(pads)
    router = Router(b, FlatRules())
    assert router.pad_cells(1, "A") == {}
    route = router.run(["A"])["A"]
    assert list(router.stubs) == [1]
    assert not route.open
    assert any((c.x1, c.y1) == (4.9, 5.0) or (c.x2, c.y2) == (4.9, 5.0) for _, c in route.tracks)
    assert check(b, [route], FlatRules()) == []
    assert len(b.obstacles) == 4   # the caller's board is left alone
    ring = Obstacle("", TOP, Capsule(6.6, 3, 6.6, 7, 0.1), "keepout")
    back = Obstacle("", TOP, Capsule(3.2, 3, 3.2, 7, 0.1), "keepout")
    closed = Router(board(pads, [ring, back]), FlatRules())
    assert closed.run(["A"])["A"].open
    assert not closed.stubs
    across = Route("A", tracks=[(0, Capsule(4.9, 5, 9, 5, 0.15))])   # over the no-go area, which asks no gap
    assert len(check(closed.board, [across], FlatRules())) == 1


def test_conflicts_are_settled_most_pads_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """What still conflicts after the negotiation is routed again with the many-pad nets first."""
    pads = [pad("A", 2, 2), pad("A", 4, 2), *(pad("S", 3.0 * k, 10) for k in range(1, 5)), pad("B", 2, 16),
            pad("B", 5, 16)]
    router = Router(board(pads), FlatRules())
    router.negotiate(["A", "B", "S"])
    order: list[str] = []
    real = router.route_net

    def watch(net: str, soft: bool = False, pres: float | None = None) -> tuple[Route, set[str]]:
        order.append(net)
        return real(net, soft, pres)

    monkeypatch.setattr(router, "route_net", watch)
    router._legalise(["A", "B", "S"], {"A", "B", "S"})
    assert order == ["S", "A", "B"]


def test_check_measures_copper_to_copper() -> None:
    """The final check asks the full gap from the track's edge, and flags a track over any shape of no-go area."""
    b = Board((0, 0, 20, 20), [Obstacle("B", TOP, Circle(5, 5, 0.5), "pad"),
                               Obstacle("", TOP, square(12, 5, 1), "keepout")], [])

    def problems(x: float) -> int:
        return len(check(b, [Route("A", tracks=[(0, Capsule(x, 2, x, 8, 0.15))])], FlatRules()))

    assert problems(5.5 + 0.15 + 0.24) == 1   # 0.24 mm of the 0.25 asked
    assert problems(5.5 + 0.15 + 0.26) == 0
    assert problems(12.0) == 1
    assert problems(13.1) == 1                # its edge over the area by 0.05 mm


def test_profiles_are_counted_without_building_them() -> None:
    """Nets with the same sizes and distances share one; the count tells how much memory a run will take."""
    model = board([pad(net, x, y) for y, net in ((4, "A"), (8, "B"), (12, "C")) for x in (4, 14)])
    router = Router(model, Necked(FlatRules(), {"C": 0.05}))
    assert router.profiles_for("ABC") == 2
    assert router.profiles == {}
    router.run("ABC")
    assert len(router.profiles) == 2


def test_another_order_is_another_queue_and_always_the_same() -> None:
    """Order 0 is shortest first; the others differ from it and from each other, and none loses a net."""
    pads = [Pad(f"N{k}", frozenset({0}), Circle(x, k, 0.2), x, k, f"R{k}") for k in range(20) for x in (0, 5 + k)]

    def queue(order: int) -> list[str]:
        return Router(Board((0, 0, 30, 20), [], pads), FlatRules(), Settings(cell=1.0, order=order))._queue(
            {p.net for p in pads})
    assert queue(0) == [f"N{k}" for k in range(20)]
    others = [queue(k) for k in range(1, 7)]
    assert len({tuple(q) for q in [queue(0), *others]}) == 7
    assert all(sorted(q) == sorted(queue(0)) for q in others)
    assert queue(3) == others[2]
    for order, most in ((1, 0.5), (2, 1.0), (3, 2.0), (4, 0.5)):
        factors = [stretch(f"N{k}", order) for k in range(200)]
        assert 2 ** -most <= min(factors) < max(factors) <= 2 ** most


@pytest.mark.parametrize("cell", [0.05, 0.2, 0.7])
def test_moves_between_free_cells_keep_the_whole_gap(cell: float) -> None:
    """Every move between two free cells keeps the gap, though its middle may be nearer than its ends."""
    rng = random.Random(5)  # noqa: S311 (made-up shapes, not crypto)
    grid = Grid((0, 0, 40 * cell, 40 * cell), cell)
    closest = math.inf
    for _ in range(20):
        x, y = (rng.uniform(10, 30) * cell for _ in "xy")
        keep = rng.uniform(0.3, 8) * cell
        turn = [rng.uniform(0, math.tau) for _ in range(3)]
        corners = tuple((x + 3 * cell * math.cos(a), y + 3 * cell * math.sin(a)) for a in turn)
        shapes: list[Shape] = [Circle(x, y, 0.0), Circle(x, y, 2 * cell),
                               Capsule(x, y, x + 5 * cell, y, 0.0), Polygon(corners)]
        shape = rng.choice(shapes)
        shut = set(grid.cells_within(shape, keep + grid.spare(keep)))
        for c in set(range(grid.n)) - shut:
            for step in (1, grid.nx, grid.nx + 1, grid.nx - 1):
                (iy, ix), to = divmod(c, grid.nx), c + step
                if to < grid.n and to not in shut and abs(to % grid.nx - ix) <= 1 and to // grid.nx - iy <= 1:
                    gap = capsule_gap(Capsule(*grid.centre(c), *grid.centre(to), 0.0), shape)
                    assert gap >= keep - 1e-6
                    closest = min(closest, gap - keep)
    assert closest < 0.05 * cell   # and hardly more: the spare distance isn't wasted


def test_a_deep_pin_field_is_crossed_on_a_coarse_grid() -> None:
    """A track passes between rows of pins that leave 0.13 mm to spare on each side, whatever row of cells is there."""
    for shift in (0.0, 0.03, 0.07, 0.1, 0.15):
        pins = [Pad(f"N{k}{row}", BOTH, Circle(x, y, 0.6), x, y, f"U{k}{row}")
                for k, x in enumerate((4, 6.54, 9.08, 11.62, 14.16))
                for row, y in enumerate((8.87 + shift, 11.13 + shift))]   # 1.06 mm apart, 0.8 asked
        wall = [Obstacle("", BOTH, Capsule(9, 0, 9, 8.0, 0.2), "keepout"),
                Obstacle("", BOTH, Capsule(9, 12.0, 9, 20, 0.2), "keepout")]
        pads = [pad("A", 1.5, 10 + shift), pad("A", 18.5, 10 + shift), *pins]
        b = board(pads, wall)
        route = Router(b, FlatRules()).run(["A"])["A"]
        assert not route.open, shift
        assert not route.vias
        assert check(b, [route], FlatRules()) == []


@pytest.mark.parametrize("cell", [0.2, 0.3, 0.35, 0.5])
def test_no_track_off_the_grid_too_close_is_passed_over(cell: float) -> None:
    """The last bit into a pad leaves the grid: the quick look at the cells must find all that comes too close."""
    rng, close, rules = random.Random(2), 0, FlatRules()  # noqa: S311
    b = board([pad("B", 2, 10), pad("B", 18, 11), pad("A", 4, 4), pad("A", 16, 4)])
    router = Router(b, rules, Settings(cell=cell))
    routes = router.run(["B"])
    laid = [Obstacle("B", frozenset({layer}), cap, "track") for layer, cap in routes["B"].tracks]
    for _ in range(2000):
        x, y, turn = rng.uniform(3, 17), rng.uniform(9, 12), rng.uniform(0, math.tau)
        leg = Capsule(x, y, x + math.cos(turn), y + math.sin(turn), 0.15)
        short = any(track_break(rules, "A", 0, leg, ob, b) for ob in laid)
        assert router._meets_route("A", 0, leg) == short
        close += short
    assert 300 < close < 1700


def test_a_track_end_off_the_board_is_measured_too() -> None:
    """A pad may reach past the board's edge, where there are no cells to look at."""
    router = Router(board([pad("A", 5, 5), pad("B", 15, 15)]), FlatRules())
    router.profile("A")
    router.commit(Route("B", tracks=[(0, Capsule(5, 20.9, 15, 20.9, 0.15))]))
    assert router._meets_route("A", 0, Capsule(10, 19, 10, 20.5, 0.15))
    assert not router._meets_route("A", 0, Capsule(10, 19, 10, 20.3, 0.15))


def drawn(net: str, *pts: tuple[float, float], layer: int = 0) -> list[Obstacle]:
    """Return a track already on the board, through pts."""
    return [Obstacle(net, frozenset({layer}), Capsule(*a, *b, 0.15), "track") for a, b in pairwise(pts)]


def via_drawn(net: str, x: float, y: float) -> Obstacle:
    """Return a via already on the board."""
    return Obstacle(net, BOTH, Circle(x, y, 0.4), "via")


def test_islands_follow_drawn_copper_over_a_via() -> None:
    """Two pads joined by track, via, track are one island; a loose piece is one without pads."""
    pads = [pad("A", 3, 3), pad("A", 17, 3, frozenset({1})), pad("A", 10, 17), pad("B", 3, 17)]
    laid = [*drawn("A", (3, 3), (10, 3)), via_drawn("A", 10, 3), *drawn("A", (10, 3), (17, 3), layer=1),
            *drawn("A", (5, 10), (15, 10)), *drawn("B", (3, 17), (3, 12))]
    found = islands(board(pads, laid))
    assert [i.pads for i in found] == [(0, 1), (3,), ()]
    assert len(found[0].laid) == 3


@pytest.mark.parametrize(("laid", "joined"), [
    (drawn("A", (3, 10), (17, 10)), True),
    (drawn("A", (3, 10), (17, 10), layer=1), False),                                 # under the pads, on the other side
    (drawn("B", (3, 10), (17, 10)), False),
    ([*drawn("A", (3, 10), (12, 10)), *drawn("A", (10, 10), (17, 10))], True),        # one ends inside the other
    ([*drawn("A", (3, 10), (10, 15), (10, 5)), *drawn("A", (17, 10), (8, 10))], False),   # they only cross
])
def test_only_ends_in_copper_join(laid: list[Obstacle], joined: bool) -> None:
    """Tracks join pads as in KiCad: by an end that lies in the other, on the same side and net."""
    router = Router(board([pad("A", 3, 10), pad("A", 17, 10)], laid), FlatRules())
    assert router.whole("A") == joined


def test_a_track_beside_a_rounded_corner_joins_nothing() -> None:
    """A drawn end inside the box round a pad but outside its copper doesn't touch it, and the net is routed."""
    round_ = Pad("A", TOP, square(17, 10), 17, 10, "R", inside=Circle(17, 10, 0.6))
    b = board([pad("A", 3, 10), round_], drawn("A", (3, 10), (16.45, 9.45)))
    router = Router(b, FlatRules())
    assert not router.whole("A")
    route = router.run(["A"])["A"]
    assert not route.open
    assert any(round_.holds(*at) for _, c in route.tracks for at in ((c.x1, c.y1), (c.x2, c.y2)))


@pytest.mark.parametrize("negotiate", [False, True])
def test_a_drawn_net_gets_no_second_track(negotiate: bool) -> None:
    """A net its own tracks join is complete as it is, though its pads are walled in; the rest is routed round it."""
    walls = [Obstacle("", TOP, Capsule(x - 1.4, y0, x - 1.4, y1, 0.05), "keepout")
             for x in (3, 17) for y0, y1 in ((8, 9.6), (10.4, 12))]
    b = board([pad("A", 3, 10), pad("A", 17, 10), pad("B", 10, 3), pad("B", 10, 17)],
              drawn("A", (3, 10), (17, 10)) + walls
              + [Obstacle("", TOP, Capsule(x, 0, x, 20, 0.05), "keepout") for x in (6, 14)])
    router = Router(b, FlatRules())
    routes = router.negotiate(["A", "B"]) if negotiate else router.run(["A", "B"])
    assert routes["A"].joined == {0, 1}
    assert not routes["A"].tracks
    assert not routes["A"].open
    assert not router.stubs
    assert routes["B"].vias   # under the drawn track
    assert check(b, routes.values(), FlatRules()) == []


def test_a_track_starts_from_the_nearest_drawn_one() -> None:
    """The third pad joins the drawn track beside it, not one of the pads far away, and ends on its middle."""
    b = board([pad("A", 2, 10), pad("A", 18, 10), pad("A", 10, 13)], drawn("A", (2, 10.03), (18, 10.03)))
    route = Router(b, FlatRules()).run(["A"])["A"]
    assert route.joined == {0, 1, 2}
    assert sum(math.dist((c.x1, c.y1), (c.x2, c.y2)) for _, c in route.tracks) == pytest.approx(3, abs=0.3)
    assert any(math.isclose(y, 10.03) for _, c in route.tracks for y in (c.y1, c.y2))


def test_a_pad_that_stays_open_takes_its_island_along() -> None:
    """Pads joined to each other but not to the rest are all open; they are asked for once."""
    wall = [Obstacle("", BOTH, Capsule(10, -1, 10, 21, 0.3), "edge")]
    b = board([pad("A", 3, 5), pad("A", 3, 10), pad("A", 3, 15), pad("A", 17, 5), pad("A", 17, 15)],
              drawn("A", (17, 5), (17, 15)) + wall)
    route = Router(b, FlatRules()).run(["A"])["A"]
    assert {frozenset(route.joined), frozenset(route.open)} == {frozenset({0, 1, 2}), frozenset({3, 4})}


def test_a_plane_keeps_drawn_pads_together() -> None:
    """Pads a drawn track joins are one group for the pour, where its neck wouldn't fit between them too."""
    wall = [Obstacle("", BOTH, Capsule(10, -1, 10, 9.7, 0.0), "edge"),
            Obstacle("", BOTH, Capsule(10, 10.3, 10, 21, 0.0), "edge")]
    pads = [pad("A", 3, 10), pad("A", 17, 10)]
    assert Router(board(pads, wall), FlatRules()).plane_islands("A") == [[0], [1]]
    assert Router(board(pads, wall + drawn("A", (3, 10), (17, 10))), FlatRules()).plane_islands("A") == [[0, 1]]
