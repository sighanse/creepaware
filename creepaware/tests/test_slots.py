"""Tests for slots.py (known ways round simple slots) and for the router's use of it."""
from __future__ import annotations

import heapq
import math
import random
from typing import Any

import pytest

from creepaware._internal import board_copper, surface
from creepaware._internal import explain as ex
from creepaware._internal import slots as sl
from creepaware._internal.board_model import Board, Obstacle, Route
from creepaware._internal.board_reader import NOTCH_OUT, SLOT_EASE, read_board, read_slots
from creepaware._internal.exact_check import check, long_way
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt
from creepaware._internal.router_settings import Settings
from creepaware._internal.sigroute import Router
from creepaware.tests.test_gap_check import OX, OY, board_with, cut
from creepaware.tests.test_sigroute import FlatRules, board, pad

SLOT = ((4.0, 2.0), (6.0, 2.0), (6.0, 8.0), (4.0, 8.0))   # 2 mm wide, 6 mm long
AT = (2.0, 5.0) * 2, (8.0, 5.0) * 2                       # two points, one on each side of its middle
WAY = 2 * math.hypot(2, 3) + 2                            # round either end of the slot


def test_way_round_a_slot() -> None:
    """Two points beside a slot: out to its corners and along its end, the same from either point."""
    slots = sl.Slots([SLOT])
    assert slots.way([AT[0]], [AT[1]], 99) == pytest.approx(WAY)
    assert slots.way([AT[1]], [AT[0]], 99) == pytest.approx(WAY)
    assert slots.way([AT[0]], [AT[1]], WAY - 0.01) == math.inf, "no way shorter than the limit"


def test_a_long_way_counts_from_the_copper_not_its_middle() -> None:
    """The half widths of both pieces are off the way (WAY, from middle to middle); far from a slot there is none."""
    slots, one, two = sl.Slots([SLOT]), Circle(2, 5, 0.3), Capsule(8, 5, 8, 5, 0.5)
    left = WAY - 0.3 - 0.5
    assert long_way(slots, one, two, left - 0.01)
    assert not long_way(slots, one, two, left + 0.01)
    assert not long_way(slots, Circle(50, 5, 0.3), Circle(60, 5, 0.3), 9.0)
    many = Polygon(tuple((8 + math.cos(k / 8), 5 + math.sin(k / 8)) for k in range(50)))
    assert not long_way(slots, one, many, 0.1), "too many sides to measure: no credit"
    assert not long_way(slots, many, one, 0.1)


def test_way_is_straight_where_no_slot_is_between() -> None:
    """Past the slot, along its side and without any slot the way is the straight line."""
    slots = sl.Slots([SLOT])
    assert slots.way([(2, 9, 2, 9)], [(8, 9, 8, 9)], 99) == pytest.approx(6)
    assert slots.way([(4, 1, 4, 1)], [(4, 9, 4, 9)], 99) == pytest.approx(8), "a line along the side is free"
    assert sl.Slots().way([AT[0]], [AT[1]], 99) == pytest.approx(6)


def test_way_between_edges_and_crossing_copper() -> None:
    """An edge that reaches past the slot's end sees over it; edges that cross are 0 apart."""
    slots = sl.Slots([SLOT])
    assert slots.way([(2, 5, 2, 9)], [(8, 9, 8, 9)], 99) == pytest.approx(6)
    assert slots.way([(1, 1, 3, 3)], [(1, 3, 3, 1)], 99) == 0


def test_a_notch_in_a_slot_is_no_bend() -> None:
    """Corners that point into the slot are left out: no shortest way bends there."""
    ell = ((0.0, 0.0), (6.0, 0.0), (6.0, 2.0), (2.0, 2.0), (2.0, 6.0), (0.0, 6.0))
    for corners in (ell, ell[::-1]):
        assert set(sl._Slot(corners).bends()) == set(ell) - {(2.0, 2.0)}


def test_a_place_on_a_side_is_not_in_the_slot() -> None:
    """Copper may touch a slot: from the inner side of an L the way starts free, whichever side it is."""
    ell = ((0.0, 0.0), (6.0, 0.0), (6.0, 6.0), (4.0, 6.0), (4.0, 2.0), (0.0, 2.0))
    slot = sl._Slot(ell)
    assert not slot.holds(4.0, 4.0)
    assert not slot.holds(2.0, 2.0)
    assert slot.holds(5.0, 4.0)


def test_simpler_outline_stays_close() -> None:
    """A circle of 200 corners gets by with far fewer, none left out further than the ease."""
    ring = [(5 * math.cos(math.tau * i / 200), 5 * math.sin(math.tau * i / 200)) for i in range(200)]
    few = sl.simpler(ring, 0.05)
    assert len(few) < 40
    sides = sl._Slot(few).sides
    assert max(min(math.dist(p, sl.nearest(s, *p)) for s in sides) for p in ring) <= 0.05


def _grid_way(slots: sl.Slots, a: tuple[int, int], b: tuple[int, int], cell: float = 0.1, n: int = 100) -> float:
    """Return the shortest way on a grid with 16 directions: at most 2.8 % longer than the true one, never shorter."""
    steps = [(dx, dy) for dx in range(-2, 3) for dy in range(-2, 3) if math.gcd(dx, dy) == 1]
    heap, done = [(0.0, a)], set()
    while heap:
        far, p = heapq.heappop(heap)
        if p == b:
            return far * cell
        if p in done:
            continue
        done.add(p)
        for dx, dy in steps:
            q = p[0] + dx, p[1] + dy
            if min(q) >= 0 and max(q) <= n and q not in done and slots.sees(*(v * cell for v in (*p, *q))):
                heapq.heappush(heap, (far + math.hypot(dx, dy), q))
    return math.inf


def test_way_against_a_grid_search() -> None:
    """Random slots, level and slanted: the way is never longer than one found step by step, nor much shorter."""
    rng, done = random.Random(5), 0   # noqa: S311
    for _ in range(8):
        shapes = []
        for _ in range(rng.randint(1, 3)):
            x, y, wide, long = rng.uniform(2.5, 7), rng.uniform(1, 6), rng.uniform(0.6, 1.2), rng.uniform(2, 4)
            turn = rng.choice([0.0, math.pi / 2, rng.uniform(0, math.pi)])
            c, s = math.cos(turn), math.sin(turn)
            shapes.append([(x + u * c - v * s, y + u * s + v * c)
                           for u, v in ((0, 0), (long, 0), (long, wide), (0, wide))])
        slots, a, b = sl.Slots(shapes), (5, rng.randint(10, 90)), (95, rng.randint(10, 90))
        p, q = ((k[0] * 0.1, k[1] * 0.1) for k in (a, b))
        if any(slot.holds(*k) for slot in slots._slots for k in (p, q)):
            continue
        way, slow = slots.way([p * 2], [q * 2], 99), _grid_way(slots, a, b)
        assert way <= slow + 1e-9 <= 1.03 * way + 0.2
        ways = slots.start([p * 2], 99)
        assert not ways.closer(*q, way - 1e-6)
        assert ways.closer(*q, way + 1e-6)
        done += 1
    assert done >= 5


def test_many_places_at_once_as_one_by_one() -> None:
    """within() judges blocks of places together and still gives closer()'s answer for each, also inside a slot."""
    ell = ((3.0, 3.0), (7.0, 3.0), (7.0, 7.0), (6.0, 7.0), (6.0, 4.0), (3.0, 4.0))
    places = [(x * 0.1, y * 0.1) for x in range(101) for y in range(101)] + [(5.0, 9.0)] * 3
    for shapes in ([SLOT], [ell], [ell, ((1.0, 5.0), (2.5, 5.5), (2.0, 7.0))]):
        ways = sl.Slots(shapes).start([(8.0, 8.0, 9.0, 5.0)], 8 + sl.BLOCK)
        for reach in (2.0, 5.0, 8.0):
            got = ways.within(places, reach)
            assert got == [ways.closer(*p, reach) for p in places]
            assert len(set(got)) == 2
        assert ways.within([], 5.0) == []


def test_shadows_hold_every_hidden_place() -> None:
    """A place from which the slot hides the copper lies in a shadow box; the router measures only there."""
    slots, rng = sl.Slots([SLOT]), random.Random(3)   # noqa: S311
    ways = slots.start([AT[0]], 99)
    hidden = 0
    for _ in range(500):
        x, y = rng.uniform(0, 10), rng.uniform(0, 10)
        if not slots.sees(x, y, *AT[0][:2]):
            hidden += 1
            assert any(x0 < x < x1 and y0 < y < y1 for x0, y0, x1, y1 in ways.shadows())
    assert hidden > 50


# --------------------------------------------------------------------------------------------------- in the router


class SlotRules(FlatRules):
    """4 mm along the surface to net "HV", of which 1 mm through the air."""

    def air(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return inflate() with the short gap."""
        return min(self.inflate(net, obstacle, mover), (0.15 if mover == "track" else 0.4) + 1.0)


RING = ((8.0, 7.0), (12.0, 7.0), (12.0, 8.0), (8.0, 8.0))


def narrow(slot: bool) -> Board:
    """Return a board where net A must pass at most 3.7 mm from an HV pad, with or without a slot between."""
    both = frozenset({0, 1})
    b = board([pad("A", 2, 9.5), pad("A", 18, 9.5), pad("HV", 10, 6, both)],
              [Obstacle("", both, Polygon(((0, 10.4), (20, 10.4), (20, 20), (0, 20))), "keepout"),
               Obstacle("", both, Polygon(((0, 0), (20, 0), (20, 3), (0, 3))), "keepout")])
    if slot:
        b.slots = sl.Slots([RING])
        b.obstacles.append(Obstacle("", both, Polygon(RING), "edge"))
    return b


@pytest.mark.parametrize("fast", [True, False])
def test_a_slot_opens_a_way(fast: bool) -> None:
    """3.7 mm where 4 mm of surface is asked: shut without the slot, open with it; the exact check agrees."""
    for slot in (False, True):
        b, rules = narrow(slot), SlotRules()
        router = Router(b, rules)
        if not fast:
            router.close.fast = None
        routes = router.run(["A"])
        assert bool(routes["A"].open) != slot
        assert check(b, routes.values(), rules) == []
        if slot:
            bare = narrow(False)
            assert check(bare, routes.values(), rules), "the same track is too close without the slot"


def test_the_air_gap_stays_whatever_the_slot() -> None:
    """Rules without an air() of their own, or with all of it asked through the air, get no credit for a slot."""
    routes = Router(narrow(True), FlatRules()).run(["A"])
    assert routes["A"].open


def test_exact_check_wants_the_air_gap_past_a_slot() -> None:
    """A track 0.75 mm from the HV pad is too close through the air, however long the way round the slot."""
    b = board([pad("HV", 10, 6)])
    b.slots = sl.Slots([((2.0, 6.7), (18.0, 6.7), (18.0, 7.3), (2.0, 7.3))])
    for y, close in ((7.5, True), (7.8, False)):   # copper 0.75 and 1.05 mm from the pad's side at 6.6
        track = Route("A", [(0, Capsule(9.0, y, 11.0, y, 0.15))])
        assert bool(check(b, [track], SlotRules())) == close


@pytest.mark.parametrize(("half", "close"), [(8.0, False), (0.5, True)])   # long, or hardly wider than the pad
def test_exact_check_measures_the_way_round_the_slot(half: float, close: bool) -> None:
    """Enough through the air is not enough: the way round the slot must be long enough too, for tracks and vias."""
    b = board([pad("HV", 10, 6)])
    b.slots = sl.Slots([((10 - half, 6.7), (10 + half, 6.7), (10 + half, 7.3), (10 - half, 7.3))])
    assert bool(check(b, [Route("A", [(0, Capsule(9.9, 7.8, 10.1, 7.8, 0.15))])], SlotRules())) == close
    assert bool(check(b, [Route("A", vias=[Circle(10, 8.3, 0.4)])], SlotRules())) == close


@pytest.mark.parametrize(("y", "close"), [(7.9, True), (8.7, False)])
def test_exact_check_wants_the_air_gap_of_a_via_past_a_slot(y: float, close: bool) -> None:
    """A slot that makes the way long enough takes nothing off the distance through the air."""
    b = board([pad("HV", 10, 6)])
    b.slots = sl.Slots([((2, 6.7), (18, 6.7), (18, 7.3), (2, 7.3))])
    route = [Route("A", vias=[Circle(10, y, 0.4)])]
    assert bool(check(b, route, SlotRules())) == close
    b.slots = sl.Slots()
    assert check(b, route, SlotRules()), "too close along the surface without the slot"


def test_same_cells_with_c_and_python_beside_a_slot() -> None:
    """The cells a route beside a slot keeps other nets off don't depend on the C code."""
    covers = []
    for fast in (True, False):
        router = Router(narrow(True), SlotRules())
        if not fast:
            router.close.fast = None
        elif router.fast is None:
            pytest.skip("no C code here")
        route = router.run(["A"])["A"]
        layers, vias = router.route_cells(router.profile("HV"), route)
        covers.append([sorted(c) for c in (*layers, vias)])
    assert covers[0] == covers[1]


def test_explanation_leaves_out_what_a_slot_separates() -> None:
    """Another part shuts the way; the HV pad behind the slot is straight 4 mm off, but not to blame."""
    b = narrow(True)
    both = frozenset({0, 1})
    b.obstacles.append(Obstacle("", both, Polygon(((0, 0), (20, 0), (20, 6), (0, 6))), "keepout"))
    b.obstacles.append(Obstacle("B", both, Polygon(((9.8, 8.2), (10.2, 8.2), (10.2, 10.2),
                                                                       (9.8, 10.2))), "pad", "J1"))
    router = Router(b, SlotRules())
    routes = router.run(["A"])
    reasons, _ = ex.explain(router, {"A": sorted(routes["A"].open)})
    said = " ".join(r.text() for r in reasons)
    assert "J1" in said
    assert "HV" not in said


# ------------------------------------------------------------------------------------------ read from a KiCad board


def circle(x: float, y: float, r: float) -> list[Pt]:
    """Return a circle as 48 corners."""
    return [(x + r * math.cos(math.tau * i / 48), y + r * math.sin(math.tau * i / 48)) for i in range(48)]


def test_slots_read_from_a_board() -> None:
    """A 2 mm slot and a round cut-out count, a little smaller than drawn; a 0.8 mm slot is bridged by dirt."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("A", "F", 10, 10))
    cut(board, (40, 40), (42, 40), (42, 60), (40, 60))
    cut(board, (50, 40), (50.8, 40), (50.8, 60), (50, 60))
    cut(board, *circle(70, 50, 3))
    slots = read_slots(board, pcbnew)
    assert len(slots._slots) == 2
    ease = SLOT_EASE
    for slot, want in zip(sorted(slots._slots, key=lambda k: k.box), ((40, 40, 42, 60), (67, 47, 73, 53)), strict=True):
        x0, y0, x1, y1 = slot.box
        near = (x0 - OX - ease, y0 - OY - ease, x1 - OX + ease, y1 - OY + ease)
        assert near == pytest.approx(want, abs=0.06)


def test_the_pollution_degree_says_which_slots_count() -> None:
    """Slots of 0.8, 1.2 and 1.6 mm: all count at degree 1, only the widest at degree 3."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("A", "F", 10, 10))
    for x, wide in ((30, 0.8), (40, 1.2), (50, 1.6)):
        cut(board, (x, 40), (x + wide, 40), (x + wide, 60), (x, 60))
    assert [len(read_slots(board, pcbnew, degree)._slots) for degree in (1, 2, 3)] == [3, 2, 1]
    assert [len(read_board(board, degree).slots._slots) for degree in (1, 2, 3)] == [3, 2, 1]


def shaped(pcbnew: Any, outline: list[Pt], *holes: tuple[float, float, float]) -> Any:
    """Return an empty board with an outline and unplated holes (x, y, diameter), in mm from the corner OX, OY."""
    board = pcbnew.BOARD()
    cut(board, *outline)
    part = pcbnew.FOOTPRINT(board)
    board.Add(part)
    for x, y, wide in holes:
        hole = pcbnew.PAD(part)
        hole.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
        hole.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
        hole.SetSize(pcbnew.VECTOR2I_MM(wide, wide))
        hole.SetDrillSize(pcbnew.VECTOR2I_MM(wide, wide))
        hole.SetPosition(pcbnew.VECTOR2I_MM(OX + x, OY + y))
        part.Add(hole)
    return board


NOTCHED = [(0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (14.0, 8.0), (14.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0)]
ELL = [(0.0, 0.0), (30.0, 0.0), (30.0, 9.0), (12.0, 9.0), (12.0, 20.0), (0.0, 20.0)]


def test_a_notch_gives_room_and_its_open_side_none() -> None:
    """Two places beside a 2 mm wide, 8 mm deep notch: the way goes round its inner end, not over its mouth."""
    pcbnew = pytest.importorskip("pcbnew")
    slots = read_slots(shaped(pcbnew, NOTCHED), pcbnew)
    a, b = (OX + 10, OY + 5) * 2, (OX + 16, OY + 5) * 2
    assert slots.way([a], [b], 99) == pytest.approx(2 * math.hypot(2, 3) + 2, abs=0.4)
    a, b = (OX + 10, OY + 0.5) * 2, (OX + 16, OY + 0.5) * 2   # the way round what is drawn outside would be shorter
    assert 2 * NOTCH_OUT < slots.way([a], [b], 99) <= 2 * math.hypot(2, 7.5) + 2


def test_an_even_edge_makes_no_slot() -> None:
    """A rectangle, a round board and dents too shallow to count leave the router as it was."""
    pcbnew = pytest.importorskip("pcbnew")
    square = [(0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0)]
    dent = [(0.0, 0.0), (10.0, 0.0), (10.0, 0.4), (14.0, 0.4), (14.0, 0.0), *square[1:]]
    for outline in (square, circle(20, 20, 15), dent):
        assert not read_slots(shaped(pcbnew, outline), pcbnew)


@pytest.mark.parametrize("degree", [1, 2, 3])
def test_never_a_longer_way_than_the_check_measures(degree: int) -> None:
    """Notches, an L, round cut-outs and unplated holes: the router's way is at most the check's, mostly close to it."""
    pcbnew = pytest.importorskip("pcbnew")
    rng, seen, close = random.Random(11), 0, 0   # noqa: S311
    for outline in (NOTCHED, ELL) * 4:
        holes = [(rng.uniform(*x), rng.uniform(*y), rng.uniform(1.7, 4.0))
                 for x, y in (((3, 9), (12, 17)), ((17, 27), (3, 6)))]
        board = shaped(pcbnew, outline, *holes)
        cut(board, *circle(rng.uniform(4, 9), rng.uniform(3, 7), 1.5))
        ground, slots = surface.Surface(board_copper.outline(board), 1.6, surface.GROOVES[degree]), read_slots(
            board, pcbnew, degree)
        assert len(slots._slots) == 4
        for _ in range(120):
            a = rng.uniform(1, 29), rng.uniform(1, 19)
            b = a[0] + rng.uniform(-9, 9), a[1] + rng.uniform(-9, 9)
            boxes = [surface.box_of(*(round((v + o) * 1e6) for v, o in ((x - .01, OX), (y - .01, OY),
                                                                        (x + .01, OX), (y + .01, OY))))
                     for x, y in (a, b)]
            if any(gone.OutlineCount() for gone in (board_copper.common(box, ground.gone) for box in boxes)):
                continue   # not on the board
            cores = [[(OX + x, OY + y) * 2] for x, y in (a, b)]
            found = ground.way(boxes[0], boxes[1], 15.0)
            mine = slots.way(cores[0], cores[1], 15.0)
            if math.dist(a, b) < 1 or found is None:
                continue
            assert mine <= found[0] + 0.04   # the boxes are 0.02 mm wide, the check's outline 0.005 larger
            seen, close = seen + (found[0] > math.dist(a, b) + 0.1), close + (mine > found[0] - 0.3)
    assert seen > 20, "ways round something were tried"
    assert close > 60


@pytest.mark.parametrize("cell", [0.2, 0.4])
def test_moves_beside_round_holes_keep_the_whole_way(cell: float) -> None:
    """Every move between two free cells keeps the 4 mm all along it, round the holes and straight."""
    rng, keep, least, opened = random.Random(7), 3.5, 1.0, 0   # noqa: S311
    for _ in range(12):
        b = board([pad("HV", 10, 6)])
        b.slots = sl.Slots([circle(10 + 2.4 * math.cos(a), 6 + 2.4 * math.sin(a), rng.uniform(0.6, 1.2))
                            for a in (rng.uniform(0, 3), rng.uniform(3, 6))])
        router = Router(b, SlotRules(), Settings(cell=cell))
        grid, ways = router.grid, b.slots.start([(10, 6, 10, 6)], 9)
        cells = router.close.past_slots(Circle(10, 6, 0.5), router.close.with_margin((keep, least)))
        assert cells is not None
        shut = set(cells)
        near = {c: grid.centre(c) for c in grid.cells_within(Circle(10, 6, 0.0), 6.0)}
        free = {c: at for c, at in near.items() if c not in shut and b.slots.clear(*at, 0.01)}
        opened += sum(math.dist(at, (10, 6)) < keep + 0.5 for at in free.values())
        for c, (x, y) in free.items():
            for x1, y1 in (free[k] for k in (c + 1, c + grid.nx, c + grid.nx + 1, c + grid.nx - 1) if k in free):
                if b.slots.sees(x, y, x1, y1):
                    assert not any(ways.closer(x + (x1 - x) * t, y + (y1 - y) * t, keep + 0.5 - 1e-6)
                                   for t in (0.25, 0.5, 0.75))
    assert opened > 10, "the holes opened some cells"


def test_a_slot_with_round_ends_stays_inside_the_drawn_one() -> None:
    """Fewer corners than drawn, and never a longer way than the drawn slot makes."""
    pcbnew = pytest.importorskip("pcbnew")
    half = [math.pi * i / 24 for i in range(25)]
    ring = [(50 + math.cos(a), 60 + math.sin(a)) for a in half] + [(50 - math.cos(a), 40 - math.sin(a)) for a in half]
    board = board_with(("A", "F", 10, 10))
    cut(board, *ring)
    read, drawn = read_slots(board, pcbnew), sl.Slots([[(x + OX, y + OY) for x, y in ring]])
    assert len(read._slots[0].corners) < len(ring)
    for y in (45.0, 50.0, 58.0):
        a, b = [(OX + 46, OY + y) * 2], [(OX + 54, OY + y) * 2]
        assert drawn.way(a, b, 99) - 0.5 < read.way(a, b, 99) <= drawn.way(a, b, 99) + 1e-6
