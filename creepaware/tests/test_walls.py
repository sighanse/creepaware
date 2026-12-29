"""Tests for walls.py (ways to the other side of the board) and for the router's use of it."""
from __future__ import annotations

import math
import random
from dataclasses import replace
from typing import Any

import pytest

from creepaware._internal import explain as ex
from creepaware._internal import walls as wl
from creepaware._internal.board_model import Board, Obstacle
from creepaware._internal.exact_check import check, track_break
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt
from creepaware._internal.grid import Grid
from creepaware._internal.sigroute import Router
from creepaware.tests.test_sigroute import FlatRules, board, pad

EDGE = ((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))
SLOT = ((9.0, 4.0), (11.0, 4.0), (11.0, 16.0), (9.0, 16.0))
THICK = 1.6
NEAR = 2 * wl.STEP   # how much shorter than it is a way may come out


class Mains(FlatRules):
    """FlatRules in which HV and the others keep 4 mm along the surface."""

    def creepage(self, net: str, obstacle: Obstacle) -> float:
        """Return the creepage: only copper of a net has any."""
        return 4.0 if "HV" in (net, obstacle.net) and obstacle.kind not in ("edge", "keepout") else 0.0


class Air(FlatRules):
    """FlatRules in which HV and the others keep 6 mm through the air, and as much along the surface."""

    def clearance(self, net: str, obstacle: Obstacle) -> float:
        """Return the clearance to copper on the other side: only copper of a net has any."""
        return 6.0 if "HV" in (net, obstacle.net) and obstacle.kind not in ("edge", "keepout") else 0.0

    creepage = clearance


def with_walls(b: Board, *cuts: tuple[Pt, ...]) -> Board:
    """Return a 20 mm board that knows its edge and the cut-outs."""
    b.walls = wl.Walls([[EDGE, *cuts]], THICK)
    return b


@pytest.mark.parametrize("turn", [1, -1])
def test_way_over_the_edge(turn: int) -> None:
    """Down the wall costs the thickness, and the way along the wall is cut short at a slant."""
    walls = wl.Walls([[EDGE[::turn]]], THICK)
    one = Circle(1.5, 10, 0.5)
    assert walls.way(one, Circle(2.5, 10, 0.5), 9) == pytest.approx(1 + THICK + 2, abs=NEAR)
    slant = min(math.hypot(1.5, a) - 0.5 + math.hypot(THICK, 5 - a - b) + math.hypot(2.5, b) - 0.5
                for a in (k / 50 for k in range(250)) for b in (k / 50 for k in range(250)))
    assert slant - NEAR <= walls.way(one, Circle(2.5, 15, 0.5), 9) <= slant + 1e-9
    assert walls.way(one, Circle(2.5, 10, 0.5), 4) == math.inf, "no way shorter than the limit"
    assert walls.way(Circle(10, 10, 0.5), Circle(10, 10, 0.5), 9) == math.inf, "far from any wall"


def test_a_way_is_as_long_from_either_end() -> None:
    """The router may lay either track first: check() must not find too close what the other one kept off."""
    walls = wl.Walls([[EDGE, SLOT]], THICK)
    rng = random.Random(3)  # noqa: S311 (places to try, not crypto)
    ways: list[float] = []

    def at() -> float:
        """Return a coordinate on the part of the board left of the slot."""
        return rng.uniform(0.5, 8.5)

    for _ in range(200):
        one, other = (Capsule(at(), at(), at(), at(), rng.uniform(0.1, 0.7)) for _ in range(2))
        ways.append(walls.way(one, other, 7))
        assert ways[-1] == walls.way(other, one, 7), (one, other)
    assert sum(way < 7 for way in ways) > 50


def test_a_way_past_the_first_corner() -> None:
    """A ring has no start: copper either side of the outline's first corner."""
    walls = wl.Walls([[EDGE]], THICK)
    along = math.hypot(THICK, 2)
    assert along - NEAR <= walls.way(Circle(0, 1, 0), Circle(1, 0, 0), 9) <= along


def test_behind_a_slot_the_way_is_long() -> None:
    """Through a slot to the other side: short beside it, but not across it, where there is no board."""
    walls = wl.Walls([[EDGE, SLOT]], THICK)
    left = Capsule(8, 6, 8, 14, 0.5)
    assert walls.way(left, Circle(8, 10, 0.5), 8) == pytest.approx(0.5 + THICK + 0.5, abs=NEAR)
    assert walls.way(left, Circle(12, 10, 0.5), 6.1) == math.inf   # 1 + 1.6 + 2 + 1 past the slot's end is more
    assert walls.way(left, Circle(12, 16, 0.5), 9) < 9, "round the end"


def test_a_shape_is_cut_at_the_wall() -> None:
    """Of copper that passes a wall's end only the part on the board's side counts."""
    (face,) = [f for f in wl.Walls([[EDGE, SLOT]], THICK)._rings[1].faces if f.x == 9 and f.uy]
    assert face.side(8, 10) == pytest.approx(1)
    assert face.clip(Circle(10, 10, 0.5)) is None
    cut = face.clip(Capsule(7, 2, 12, 2, 0.5))
    assert isinstance(cut, Capsule)
    assert (cut.x1, cut.x2) == pytest.approx((7, 9.5))
    assert face.clip(Capsule(12, 2, 7, 2, 0.5)) == Capsule(cut.x2, 2, 7, 2, 0.5)


def test_through_the_air_a_way_slants_across_a_slot() -> None:
    """Across and down at once; along the wall it would go round the slot's end."""
    walls = wl.Walls([[EDGE, SLOT]], THICK)
    left, right = Circle(8, 10, 0.5), Circle(12, 10, 0.5)
    slant = 0.5 + math.hypot(THICK, 2) + 0.5
    assert walls.way(left, right, 6) == math.inf
    assert slant - NEAR <= walls.way(left, right, 6, 6) <= slant
    assert walls.way(left, right, 3.3, 6) == math.inf, "no way shorter than the limit"


def test_walls_that_save_nothing_are_left_out() -> None:
    """Beside a plain outline the air is no short cut, nor in a hole too small for what is kept along the surface."""
    small = tuple((10 + 0.2 * x, 10 + 0.2 * y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1)))
    walls, copper = wl.Walls([[EDGE, small]], THICK), Circle(9.5, 10, 0.2)
    assert walls.behind(copper, 4.0, 4.2) == []
    assert walls.behind(copper, 4.0, 4.0) != []
    assert walls.behind(Circle(1, 10, 0.2), 4.0, 4.0) == []
    assert walls.behind(Circle(1, 10, 0.2), 4.0, 3.0) != [], "more asked through the air than along the surface"


@pytest.mark.parametrize("fast", [True, False])
def test_router_keeps_off_a_slanted_way(fast: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """A track beside a slot, opposite another net's pad on the other side: it moves away as far as the rules ask."""
    if not fast:
        monkeypatch.setattr(Router, "_load_fast", lambda _self: None)
    b = with_walls(board([pad("HV", 8, 10), pad("A", 12.3, 1), pad("A", 12.3, 19)]), SLOT)
    b.obstacles[1:] = [replace(o, layers=frozenset({1})) for o in b.obstacles[1:]]
    b.pads[1:] = [replace(p, layers=frozenset({1})) for p in b.pads[1:]]
    straight = Capsule(12.3, 2, 12.3, 18, 0.15)
    short = track_break(Air(), "A", 1, straight, b.obstacles[0], b)
    assert short is not None
    assert short[1] == 6.0
    route = Router(b, Air()).run(["A"])["A"]
    assert not route.open
    assert check(b, [route], Air()) == []
    assert max(c.x2 for _, c in route.tracks) > 13


NOTCHED = ((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (11.0, 20.0), (11.0, 9.0), (8.5, 9.0), (8.5, 20.0), (0.0, 20.0))


@pytest.mark.parametrize(("edge", "cuts"), [(EDGE, (SLOT,)), (NOTCHED, ()), (EDGE, ())])
def test_never_longer_through_the_air_than_measured(edge: tuple[Pt, ...], cuts: tuple[tuple[Pt, ...], ...]) -> None:
    """Against surface.py: never longer, and hardly shorter where the straight line meets no board."""
    pcbnew: Any = pytest.importorskip("pcbnew")
    from creepaware._internal import surface
    area = pcbnew.SHAPE_POLY_SET()
    for k, ring in enumerate((edge, *cuts)):
        chain = pcbnew.SHAPE_LINE_CHAIN()
        for x, y in ring:
            chain.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
        chain.SetClosed(True)
        if k:
            area.AddHole(chain, 0)
        else:
            area.AddOutline(chain)
    real, walls = surface.Surface(area, THICK, 1.0), wl.Walls([[edge, *cuts]], THICK)
    rng, met = random.Random(7), 0  # noqa: S311 (places to try, not crypto)

    def spot(low: float, high: float) -> tuple[Circle, Any]:
        """Return a round piece of copper of 0.4 mm and the same as a KiCad shape."""
        x, y = rng.uniform(low, high), rng.uniform(1, 19)
        shape = pcbnew.SHAPE_POLY_SET()
        track = pcbnew.PCB_TRACK(None)
        track.SetStart(pcbnew.VECTOR2I_MM(x, y))
        track.SetEnd(pcbnew.VECTOR2I_MM(x, y))
        track.SetWidth(pcbnew.FromMM(0.4))
        track.TransformShapeToPolygon(shape, pcbnew.F_Cu, 0, 1000, pcbnew.ERROR_INSIDE)
        return Circle(x, y, 0.2), shape

    for _ in range(150):
        (one, a), (two, b) = spot(5.0, 8.2) if edge is NOTCHED or cuts else spot(0.5, 4), spot(0.5, 15)
        if 8.3 < two.x < 11.2:
            continue
        found, way = real.through_air(a, b, 7), walls.way(one, two, 7, 0.0)
        if found:
            met += 1
            assert way <= found[0] + 0.01, (one, two)
            assert way >= found[0] - NEAR or edge is NOTCHED, (one, two)
        else:
            assert way >= 7 - NEAR or edge is NOTCHED, (one, two)
    assert met > 15


@pytest.mark.parametrize("cuts", [(), (SLOT,)])
def test_never_longer_than_measured_on_the_board(cuts: tuple[tuple[Pt, ...], ...]) -> None:
    """Against surface.py, which measures the finished board: never longer, and close to it with nothing in between."""
    pcbnew: Any = pytest.importorskip("pcbnew")
    from creepaware._internal import surface
    area = pcbnew.SHAPE_POLY_SET()
    for k, ring in enumerate((EDGE, *cuts)):
        chain = pcbnew.SHAPE_LINE_CHAIN()
        for x, y in ring:
            chain.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
        chain.SetClosed(True)
        if k:
            area.AddHole(chain, 0)
        else:
            area.AddOutline(chain)
    real, walls = surface.Surface(area, THICK, 1.0), wl.Walls([[EDGE, *cuts]], THICK)
    rng, met = random.Random(5), 0  # noqa: S311 (places to try, not crypto)

    def copper(low: float, high: float) -> tuple[Capsule, Any]:
        """Return a track of 0.4 mm and the same as a KiCad shape."""
        x, y, turn, long = rng.uniform(low, high), rng.uniform(1, 19), rng.uniform(0, math.tau), rng.uniform(0, 3)
        x2, y2 = (min(max(v, low), high) for v in (x + long * math.cos(turn), y + long * math.sin(turn)))
        track = pcbnew.PCB_TRACK(None)
        track.SetStart(pcbnew.VECTOR2I_MM(x, y))
        track.SetEnd(pcbnew.VECTOR2I_MM(x2, min(max(y2, 1.0), 19.0)))
        track.SetWidth(pcbnew.FromMM(0.4))
        shape = pcbnew.SHAPE_POLY_SET()
        track.TransformShapeToPolygon(shape, pcbnew.F_Cu, 0, 1000, pcbnew.ERROR_INSIDE)
        return Capsule(x, y, x2, min(max(y2, 1.0), 19.0), 0.2), shape

    for _ in range(60):
        (one, a), (two, b) = copper(5.5, 8.5) if cuts else copper(0.5, 4), copper(0.5, 8.5)
        found, way = real.way(a, b, 7, through=True), walls.way(one, two, 7)
        if found:
            met += 1
            assert way <= found[0] + 0.01, (one, two)
            assert way >= found[0] - NEAR, (one, two)
        else:
            assert way >= 7 - NEAR, (one, two)
    assert met > 15


@pytest.mark.parametrize("fast", [True, False])
def test_router_keeps_off_the_other_side(fast: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """A track over the edge from another net's pad takes a longer way, and check() finds the one that doesn't."""
    if not fast:
        monkeypatch.setattr(Router, "_load_fast", lambda _self: None)
    bottom = frozenset({1})
    pads = [pad("HV", 1.5, 10), pad("A", 1.5, 2, bottom), pad("A", 1.5, 18, bottom)]
    plain = board(pads)
    straight = Router(plain, Mains()).run(["A"])["A"]
    assert max(c.x2 for _, c in straight.tracks) < 2.5, "it doesn't look at the other side without walls"
    b = with_walls(board(pads))
    (wrong, *_) = check(b, [straight], Mains())
    assert "on the other side" in wrong
    for route in (Router(b, Mains()).run(["A"])["A"], Router(b, Mains()).negotiate(["A"])["A"]):
        assert not route.open
        assert check(b, [route], Mains()) == []


def test_two_routes_keep_off_each_other() -> None:
    """The same between tracks laid in the same run, whichever comes first."""
    bottom = frozenset({1})
    pads = [pad("HV", 2, 3), pad("HV", 2, 17), pad("A", 6, 2, bottom), pad("A", 1.2, 10, bottom)]
    b = with_walls(board(pads))
    for nets in (["A", "HV"], ["HV"], ["A"]):
        router = Router(b, Mains())
        router.negotiate(nets)
        assert check(b, router.routes.values(), Mains()) == []


def test_same_cells_as_python(monkeypatch: pytest.MonkeyPatch) -> None:
    """With and without the C code the same cells are closed, and each place check() finds too close lies by one."""
    b = with_walls(board([pad("HV", 7.5, 9), pad("A", 3, 3)], [
        Obstacle("HV", frozenset({0}), Capsule(1.5, 6, 3, 12, 0.3), "track")]), SLOT)
    fast = Router(b, Mains())
    monkeypatch.setattr(Router, "_load_fast", lambda _self: None)
    plain = Router(b, Mains())
    one, two = fast.profile("A"), plain.profile("A")
    assert one.fixed == two.fixed
    hv, rng, close = [o for o in b.obstacles if o.net == "HV"], random.Random(3), 0  # noqa: S311 (places to try)
    for _ in range(3000):
        x, y = rng.uniform(0.5, 19.5), rng.uniform(0.5, 19.5)
        if 9 < x < 11 and 4 < y < 16:
            continue
        if any(track_break(Mains(), "A", 1, Capsule(x, y, x, y, 0.15), o, b) for o in hv):
            close += 1
            assert any(two.fixed[1][c] for c in plain.grid.beside(x, y)), (x, y)
        elif x > 11.5:
            assert not any(two.fixed[1][c] for c in plain.grid.beside(x, y)) or not 6 < y < 14, "free behind the slot"
    assert close > 50


def test_thin_boards_rules_need_no_walls() -> None:
    """A creepage the board's thickness already gives closes nothing, and nor do rules that know none."""
    pads = [pad("HV", 2, 10), pad("A", 2, 2, frozenset({1}))]
    b = with_walls(board(pads))
    b.walls = wl.Walls([[EDGE]], 4.0)
    assert not any(Router(b, Mains()).profile("A").fixed[1][Grid(b.area, 0.2).nearest(2, y)] for y in (9, 10))
    assert Router(with_walls(board(pads)), FlatRules()).through("A", b.obstacles[0]) is None


def test_explained_as_the_other_side() -> None:
    """A pad opposite another net's, at the edge: the reason names the other side."""
    b = with_walls(board([pad("HV", 1.2, 10), pad("A", 1.2, 10, frozenset({1})), pad("A", 15, 10, frozenset({1}))]))
    router = Router(b, Mains())
    router.run(["A"])
    reasons, _ = ex.explain(router, {"A": router.routes["A"].open})
    assert any(ex.OTHER_SIDE in s.text() for r in reasons for s in r.spots), reasons


@pytest.mark.parametrize("seed", range(20))
def test_a_pour_sorted_into_squares_gives_the_same_ways(seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """A polygon with many sides is sorted before it is measured: every way comes out as without that."""
    r = random.Random(seed)  # noqa: S311 (places to try, not crypto)
    n, x, y = r.randint(wl.MANY, 150), r.uniform(0, 20), r.uniform(0, 20)
    corners = ((math.tau * k / n, r.uniform(0.5, 9)) for k in range(n))
    pour = Polygon(tuple((x + far * math.cos(turn), y + far * math.sin(turn)) for turn, far in corners))
    reach = r.uniform(1.0, 9.0)
    quick = wl.Walls([[EDGE, SLOT]], THICK).behind(pour, reach)
    monkeypatch.setattr(wl, "MANY", math.inf)
    assert wl.Walls([[EDGE, SLOT]], THICK).behind(pour, reach) == quick
