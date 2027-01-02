"""Measure random boards with gap_check.py and with a second calculation that shares nothing with it.

A few boards run with the other tests. For many more, from the folder that holds creepaware/ (about 3 s each):
  python -m creepaware.tests.test_random_gaps 0 500     # seeds 0 to 499: a line for each, exit 1 if one is bad

The second calculation (Reference) knows the board as boxes, circles and thick lines, not as KiCad's polygons. It walks
a fine lattice (Dijkstra), then pulls the path it found tight. Dirt could take every step of that path, so the real
distance is never longer: a longer figure from the check would be a distance passed that is too small. A much shorter
one would call a good board bad.
"""
from __future__ import annotations

import functools
import heapq
import itertools
import math
import random
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from creepaware._internal import gap_check as gc
from creepaware._internal import kicad_rules as kr

THICK = 1.6           # mm, KiCad's default board
CUTTER = 0.495        # mm, the radius an inner corner counts with: half of what a slot must be wide to count
GRID = 0.125          # mm, the lattice
LOOK = 0.04           # mm, how closely a line is looked at for cut-outs in its way
NEAR = 0.3            # mm, copper is further than this from every wall, so a line this short is free
# mm, how much more and less than the reference the check may say: a way round two corners is not pulled quite tight
LONGER, SHORTER = 0.01, 0.12
STEPS = [(x, y) for x, y in itertools.product(range(-3, 4), repeat=2) if math.gcd(x, y) == 1]

Point = tuple[float, float]


@dataclass(frozen=True)
class Box:
    """A cut-out: a box of half sizes w and h turned by angle (radians), or a circle of radius w (h = 0)."""

    x: float
    y: float
    w: float
    h: float = 0.0
    angle: float = 0.0
    open: bool = False    # part of the board's edge, reaching beyond it

    def _off(self, p: Point, corner: float) -> float:
        """Return how far p is outside the box whose corners are rounded with a radius (inside: 0 or less)."""
        if not self.h:
            return math.dist(p, (self.x, self.y)) - self.w
        dx, dy, c, s = p[0] - self.x, p[1] - self.y, math.cos(self.angle), math.sin(self.angle)
        u, v = abs(dx * c + dy * s) - self.w + corner, abs(dy * c - dx * s) - self.h + corner
        return math.hypot(max(u, 0.0), max(v, 0.0)) + min(max(u, v), 0.0) - corner

    def off(self, p: Point) -> float:
        """Return the distance from p to the cut-out as drawn."""
        return self._off(p, 0.0)

    def stops(self, p: Point) -> bool:
        """Return True if p is in a cut-out wide enough to count, its corners left round by the cutter."""
        return min(self.w, self.h or self.w) > CUTTER and self._off(p, CUTTER) < -1e-6

    def inside(self, p: Point) -> float:
        """Return how deep p lies in the cut-out, its corners left round by the cutter (outside: 0 or less)."""
        return -self._off(p, CUTTER)

    def corners(self) -> list[Point]:
        """Return the corners of a box, in order round it."""
        c, s = math.cos(self.angle), math.sin(self.angle)
        return [(self.x + u * self.w * c - v * self.h * s, self.y + u * self.w * s + v * self.h * c)
                for u, v in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


@dataclass(frozen=True)
class Line:
    """A track: a thick line with round ends, on side 0 (top) or 1."""

    a: Point
    b: Point
    r: float
    side: int

    def off(self, p: Point) -> float:
        """Return the distance from p to the copper, 0 inside it."""
        dx, dy = self.b[0] - self.a[0], self.b[1] - self.a[1]
        t = ((p[0] - self.a[0]) * dx + (p[1] - self.a[1]) * dy) / (dx * dx + dy * dy)
        t = min(max(t, 0.0), 1.0)
        return max(math.dist(p, (self.a[0] + t * dx, self.a[1] + t * dy)) - self.r, 0.0)

    def points(self) -> list[Point]:
        """Return places along the middle of the track."""
        return list(between(self.a, self.b, 0.1))


def between(a: Point, b: Point, step: float) -> Iterator[Point]:
    """Yield places on a straight line, both ends included, no more than step apart."""
    n = max(1, math.ceil(math.dist(a, b) / step))
    for k in range(n + 1):
        yield a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n


@dataclass
class Plan:
    """A board: its size, its edge, cut-outs and the tracks of two nets."""

    width: float
    height: float
    edge: list[Point]
    cuts: list[Box] = field(default_factory=list)
    nets: tuple[list[Line], list[Line]] = field(default_factory=lambda: ([], []))
    holes: list[Box] = field(default_factory=list)   # those of the cuts that are unplated holes of a part

    def room(self, p: Point) -> float:
        """Return how far p is from the nearest wall."""
        return min(p[0], p[1], self.width - p[0], self.height - p[1], *(c.off(p) for c in self.cuts))


def plan(seed: int) -> Plan:
    """Return a random board: maybe a notch or a corner cut off, slots and holes, and tracks of two nets."""
    rng = random.Random(seed)  # noqa: S311 (test boards)
    w, h = rng.uniform(12, 22), rng.uniform(12, 18)
    edge = [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]
    out = Plan(w, h, edge)
    kind = rng.choice(("plain", "notch", "corner"))
    if kind == "notch":
        x, wide, deep = rng.uniform(0.3, 0.6) * w, rng.uniform(1.2, 4.0), rng.uniform(0.2, 0.7) * h
        edge[1:1] = [(x, 0.0), (x, deep), (x + wide, deep), (x + wide, 0.0)]
        out.cuts.append(Box(x + wide / 2, deep / 2 - 5, wide / 2, deep / 2 + 5, open=True))
    elif kind == "corner":
        x, y = rng.uniform(2.0, w / 2), rng.uniform(2.0, h / 2)
        edge[2:3] = [(w, h - y), (w - x, h - y), (w - x, h)]
        out.cuts.append(Box(w - x / 2 + 5, h - y / 2 + 5, x / 2 + 5, y / 2 + 5, open=True))
    for _ in range(rng.randint(0, 4)):
        _cut(rng, out)
    for _ in range(60):
        if all(out.nets) and rng.random() < 0.3:
            break
        _copper(rng, out)
    return out


def _cut(rng: random.Random, out: Plan) -> None:
    """Add a slot, narrow or wide, or a round opening where there is room."""
    x, y = rng.uniform(1, out.width - 1), rng.uniform(1, out.height - 1)
    if rng.random() < 0.3:
        box = Box(x, y, rng.uniform(0.6, 1.8))
        rim = [(x + box.w * math.cos(k / 8), y + box.w * math.sin(k / 8)) for k in range(51)]
    else:
        turn = rng.choice((0.0, math.pi / 2, rng.uniform(0, math.pi)))
        box = Box(x, y, rng.uniform(1.0, 5.0), rng.choice((0.3, 0.4, 0.6, 0.6, 1.0)), turn)
        ring = box.corners()
        rim = [p for a, b in zip(ring, ring[1:] + ring[:1], strict=True) for p in between(a, b, 0.2)]
    if min(map(out.room, rim)) > 1.0 and out.room((x, y)) > 0 and not any(box.off(p) < 1.0 for p in _rims(out)):
        out.cuts.append(box)
        if not box.h and rng.random() < 0.5:
            out.holes.append(box)


def _rims(out: Plan) -> Iterator[Point]:
    """Yield places in the cut-outs a new one could lie around."""
    for c in out.cuts:
        yield c.x, c.y


def _copper(rng: random.Random, out: Plan) -> None:
    """Add a track to one of the nets, or a ring of tracks round one of the other net, where there is room."""
    net, side = rng.randrange(2), rng.randrange(2)
    other = [t for t in out.nets[1 - net] if t.side == side]
    if other and rng.random() < 0.3:
        about, m = rng.choice(other), rng.uniform(1.0, 2.5) + 0.8
        x0, x1 = (f(about.a[0], about.b[0]) + d for f, d in ((min, -m), (max, m)))
        y0, y1 = (f(about.a[1], about.b[1]) + d for f, d in ((min, -m), (max, m)))
        ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        new = [Line(a, b, 0.2, side) for a, b in zip(ring, ring[1:] + ring[:1], strict=True)]
    else:
        a, turn, long = (rng.uniform(0, out.width), rng.uniform(0, out.height)), rng.uniform(0, 7), rng.uniform(0.1, 5)
        new = [Line(a, (a[0] + long * math.cos(turn), a[1] + long * math.sin(turn)), rng.uniform(0.1, 0.6), side)]
    if all(out.room(p) > t.r + NEAR + 0.05 and all(o.off(p) > t.r + 0.6 for o in other)
           for t in new for p in t.points()):
        out.nets[net].extend(new)


class Reference:
    """The shortest ways between the two nets of a plan, by lattice."""

    def __init__(self, board: Plan, most: float) -> None:
        """Look for ways shorter than most (mm)."""
        self.board, self.most = board, most
        self.stops = [c for c in board.cuts if c.stops((c.x, c.y))]
        self.free = functools.cache(self._free)
        self.walls = [*([self._outer()]), *(self._wall(c) for c in board.cuts if not c.open)]

    def _free(self, i: int, k: int) -> bool:
        return self.on_board((i * GRID, k * GRID))

    def on_board(self, p: Point) -> bool:
        """Return True if a way may pass p."""
        return self._in_frame(p) and not any(c.stops(p) for c in self.stops)

    def _in_frame(self, p: Point) -> bool:
        """Return True if p is in the box round the board."""
        return 0 <= p[0] <= self.board.width and 0 <= p[1] <= self.board.height

    def sees(self, a: Point, b: Point) -> bool:
        """Return True if the straight line between two places is free."""
        middle, half = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), math.dist(a, b) / 2
        near = [c for c in self.stops if c.off(middle) <= half]   # the line can't come into any other
        return self._in_frame(a) and self._in_frame(b) and not any(
            c.stops(p) for p in between(a, b, LOOK) for c in near)

    def _outer(self) -> tuple[float, list[tuple[Point, float]]]:
        return self._along(self.board.edge)

    def _wall(self, cut: Box) -> tuple[float, list[tuple[Point, float]]]:
        if cut.h:
            return self._along(cut.corners())
        return self._along([(cut.x + cut.w * math.cos(k * math.pi / 60), cut.y + cut.w * math.sin(k * math.pi / 60))
                            for k in range(120)])

    @staticmethod
    def _along(ring: Sequence[Point]) -> tuple[float, list[tuple[Point, float]]]:
        """Return a wall's length and places on it, each with its distance along the wall."""
        out, so_far = [], 0.0
        for a, b in zip(ring, [*ring[1:], ring[0]], strict=True):
            out += [(p, so_far + math.dist(a, p)) for p in between(a, b, 0.1)]
            so_far += math.dist(a, b)
        return so_far, out

    def spread(self, copper: Sequence[Line]) -> tuple[dict[tuple[int, int], float], dict[tuple[int, int], Any]]:
        """Return how far each lattice place is from copper along the board, and the place before it on that way."""
        far: dict[tuple[int, int], float] = {}
        came: dict[tuple[int, int], Any] = {}
        heap = []
        for t in copper:
            for i, k in self._cells(min(t.a[0], t.b[0]) - t.r - NEAR, min(t.a[1], t.b[1]) - t.r - NEAR,
                                    max(t.a[0], t.b[0]) + t.r + NEAR, max(t.a[1], t.b[1]) + t.r + NEAR):
                d = t.off((i * GRID, k * GRID))
                if d <= NEAR and d < far.get((i, k), math.inf):
                    far[i, k], came[i, k] = d, None
                    heap.append((d, (i, k)))
        heapq.heapify(heap)
        legs = [(x, y, math.hypot(x, y) * GRID) for x, y in STEPS]
        while heap:
            d, at = heapq.heappop(heap)
            if d > far[at] or d > self.most:
                continue
            i, k = at
            for x, y, leg in legs:
                to = (i + x, k + y)
                if d + leg < far.get(to, math.inf) and self.free(*to) and self.sees(
                        (i * GRID, k * GRID), (to[0] * GRID, to[1] * GRID)):
                    far[to], came[to] = d + leg, at
                    heapq.heappush(heap, (d + leg, to))
        return far, came

    @staticmethod
    def _cells(x0: float, y0: float, x1: float, y1: float) -> Iterable[tuple[int, int]]:
        return itertools.product(range(math.floor(x0 / GRID), math.ceil(x1 / GRID) + 1),
                                 range(math.floor(y0 / GRID), math.ceil(y1 / GRID) + 1))

    def tight(self, came: dict[tuple[int, int], Any], at: tuple[int, int], copper: Sequence[Line],
              end: Callable[[Point], Point | None]) -> float:
        """Return the length of the way back from a lattice place to copper once pulled tight.

        end: where the way goes from a place on it, None when that isn't in sight.
        """
        way: list[Point] = []
        step: Any = at
        while step is not None:
            way.append((step[0] * GRID, step[1] * GRID))
            step = came[step]
        best: list[tuple[float, list[Point]]] = []    # for each place: the shortest way from the end to it
        for j, p in enumerate(way):
            last = end(p)
            straight = (math.dist(last, p), [last, p]) if last else (math.inf, [])
            ways = [(far + leg, [*so_far, p]) for (far, so_far), q in zip(best[:j], way[:j], strict=True)
                    if far + (leg := math.dist(q, p)) < straight[0] and self.sees(q, p)]
            best.append(min([straight, *ways]))
        whole = [(far + math.dist(p, q), [*so_far, q]) for (far, so_far), p in zip(best, way, strict=True)
                 if so_far and (q := self._last(p, copper))]
        return self._pull(min(whole)[1])

    def _pull(self, way: list[Point]) -> float:
        """Return a way's length after moving each bend towards the straight line past it, as far as that is free."""
        for share in (*(0.5, 0.2, 0.05) * 12, *(0.01,) * 12):
            for k in range(1, len(way) - 1):
                a, p, b = way[k - 1:k + 2]
                q = p[0] + share * ((a[0] + b[0]) / 2 - p[0]), p[1] + share * ((a[1] + b[1]) / 2 - p[1])
                if self.sees(a, q) and self.sees(q, b):
                    way[k] = q
        return sum(itertools.starmap(math.dist, itertools.pairwise(way)))

    def _last(self, p: Point, copper: Sequence[Line]) -> Point | None:
        """Return the nearest place on copper in sight of p, looked for at each track's nearest place."""
        out, least = None, math.inf
        for t in copper:
            d = t.off(p)
            if d < least and (d <= NEAR or self.sees(p, self._nearest(t, p, d))):
                out, least = self._nearest(t, p, d), d
        return out

    @staticmethod
    def _nearest(t: Line, p: Point, d: float) -> Point:
        if not d:
            return p
        middle = min(between(t.a, t.b, 0.01), key=lambda q: math.dist(p, q))
        part = d / math.dist(p, middle)
        return p[0] + (middle[0] - p[0]) * part, p[1] + (middle[1] - p[1]) * part

    def one_side(self, a: Sequence[Line], b: Sequence[Line]) -> float:
        """Return the shortest way between copper on the same side."""
        if not a or not b:
            return math.inf
        far, came = self.spread(a)
        ends = [(d + off, at) for at, d in far.items()
                if (off := min(t.off((at[0] * GRID, at[1] * GRID)) for t in b)) <= NEAR]
        return self.tight(came, min(ends)[1], a, lambda p: self._last(p, b)) if ends else math.inf

    def through(self, a: Sequence[Line], b: Sequence[Line]) -> float:
        """Return the shortest way from copper a on one side to b on the other, down a wall."""
        if not a or not b:
            return math.inf
        sides = [(self.spread(x), x) for x in (a, b)]
        best, found = math.inf, None
        for long, places in self.walls:
            legs = [[(self._to_wall(far, p), p, s) for p, s in places] for (far, _came), _x in sides]
            legs = [[leg for leg in some if leg[0][0] < min(best, self.most)] for some in legs]
            for (d1, p1, s1), (d2, p2, s2) in itertools.product(*legs):
                along = min(abs(s1 - s2), long - abs(s1 - s2))
                if (total := d1[0] + d2[0] + math.hypot(THICK, along)) < best:
                    best, found = total, ((d1[1], p1), (d2[1], p2), math.hypot(THICK, along))
        if found is None:
            return math.inf
        *ends, wall = found
        return wall + sum(self.tight(came, at, x, functools.partial(self._leg, p))
                          for ((_far, came), x), (at, p) in zip(sides, ends, strict=True))

    def _leg(self, p: Point, q: Point) -> Point | None:
        return p if self.sees(p, q) else None

    def _to_wall(self, far: dict[tuple[int, int], float], p: Point) -> tuple[float, tuple[int, int]]:
        """Return the shortest way to a place on a wall, and the last lattice place on it, which has it in sight."""
        near = ((c, (c[0] * GRID, c[1] * GRID)) for c in self._cells(p[0] - GRID, p[1] - GRID, p[0] + GRID, p[1] + GRID)
                if c in far)
        return min(((far[c] + math.dist(p, q), c) for c, q in near if self.sees(p, q)), default=(math.inf, (0, 0)))


def board_of(made: Plan) -> Any:
    """Return a plan as a KiCad board."""
    import pcbnew

    def at(p: Point) -> Any:
        return pcbnew.VECTOR2I(pcbnew.FromMM(30 + p[0]), pcbnew.FromMM(20 + p[1]))
    board = pcbnew.BOARD()
    for ring in (made.edge, *(c.corners() for c in made.cuts if c.h and not c.open)):
        for a, b in zip(ring, ring[1:] + ring[:1], strict=True):
            _shape(board, pcbnew.SHAPE_T_SEGMENT, at(a), at(b))
    for c in made.cuts:
        if not c.h and c not in made.holes:
            _shape(board, pcbnew.SHAPE_T_CIRCLE, at((c.x, c.y)), at((c.x + c.w, c.y)))
    for c in made.holes:
        part = pcbnew.FOOTPRINT(board)
        pad = pcbnew.PAD(part)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
        pad.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(2 * c.w), pcbnew.FromMM(2 * c.w)))
        pad.SetDrillSize(pad.GetSize())
        pad.SetLayerSet(pcbnew.PAD.UnplatedHoleMask())
        pad.SetPosition(at((c.x, c.y)))
        part.Add(pad)
        board.Add(part)
    for name, tracks in zip(("LINE", "GND"), made.nets, strict=True):
        board.Add(pcbnew.NETINFO_ITEM(board, name))
        for t in tracks:
            track = pcbnew.PCB_TRACK(board)
            track.SetStart(at(t.a))
            track.SetEnd(at(t.b))
            track.SetWidth(pcbnew.FromMM(2 * t.r))
            track.SetLayer(pcbnew.B_Cu if t.side else pcbnew.F_Cu)
            track.SetNet(board.FindNet(name))
            board.Add(track)
    return board


def _shape(board: Any, kind: Any, start: Any, end: Any) -> None:
    """Draw a piece of the board's outline."""
    import pcbnew
    piece = pcbnew.PCB_SHAPE(board, kind)
    piece.SetStart(start)
    piece.SetEnd(end)
    piece.SetLayer(pcbnew.Edge_Cuts)
    board.Add(piece)


def odd_way(made: Plan, g: gc.Gap) -> list[str]:
    """Return what is wrong with the way drawn for a gap along the surface: its ends, its length, or what it crosses."""
    if g.kind != gc.CREEPAGE or not g.path:
        return []
    way = [((x - 30, y - 20), ("top", "bottom").index(side)) for x, y, side in g.path]
    lines = {"LINE": made.nets[0], "GND": made.nets[1]}
    out = [f"end not on {net}" for net, (p, side) in ((g.net, way[0]), (g.other, way[-1]))
           if min((t.off(p) for t in lines[net] if t.side == side), default=math.inf) > 0.03]
    legs = list(itertools.pairwise(way))
    long = sum(math.hypot(q[0] - p[0], q[1] - p[1], THICK if s != t else 0) for (p, s), (q, t) in legs)
    walls = any(s != t for (_p, s), (_q, t) in legs)   # drawn straight, where the way may follow a corner of the wall
    if long > g.gap + 0.03 or (long < g.gap - 0.01 and not walls):
        out.append(f"{long:.3f} mm long")
    if any(c.stops((c.x, c.y)) and c.inside(p) > 0.02
           for c in made.cuts for (a, s), (b, t) in legs if s == t for p in between(a, b, LOOK)):
        out.append("over a cut-out")
    return [f"way of {gc.line(g)}: {text}" for text in out]


def compare(seed: int) -> tuple[list[str], list[str]]:
    """Return the figures of a seed's board, "where: check / reference", and those that don't agree."""
    made = plan(seed)
    if not all(made.nets):   # a crowded board had room for one net only
        return [], []
    need = random.Random(-seed - 1).uniform(3.0, 10.0)  # noqa: S311 (test boards)
    rule = f'(version 1)(rule "far" (condition "A.NetName != B.NetName") (constraint creepage (min {need:.3f}mm)))'
    got: dict[str, float] = {}
    said, wrong = [], []
    for g in gc.check(board_of(made), kr.RuleBook({"Default": kr.NetClass("Default")}, [], rules=kr.parse_rules(rule))):
        if {g.net, g.other} == {"LINE", "GND"}:   # the pad of an unplated hole counts as metal: not looked at here
            got[g.layer] = min(g.gap, got.get(g.layer, math.inf))
            wrong += odd_way(made, g)
    ref = Reference(made, need + 0.5)
    (a_top, a_low), (b_top, b_low) = ([[t for t in net if t.side == s] for s in (0, 1)] for net in made.nets)
    real = {"top": ref.one_side(a_top, b_top), "bottom": ref.one_side(a_low, b_low),
            "round the edge": min(ref.through(a_top, b_low), ref.through(a_low, b_top))}
    for where, far in real.items():
        mine = got.get(where, math.inf)
        text = f"{where}: check {mine:.3f}, reference {far:.3f}, asked {need:.3f}"
        if min(mine, far) < need:
            said.append(text)
        if min(mine, need) > far + LONGER:
            wrong.append("TOO LONG " + text)
        elif mine < far - SHORTER:
            wrong.append("too short " + text)
    return said, wrong


@pytest.mark.parametrize("seed", range(10))
def test_random_gaps(seed: int) -> None:
    """The check never says more than the reference, and hardly less."""
    pytest.importorskip("pcbnew")
    assert compare(seed)[1] == []


def over_the_edge(seed: int, out: float) -> list[tuple[str, float, float]]:
    """Return (layer, need, gap) of a seed's board with bars of both nets that reach out (mm) past its left edge.

    They get wider on the way out, so past the edge they are nearer to each other than on the board.
    """
    import pcbnew
    made, rng = plan(seed), random.Random(-seed - 1)  # noqa: S311 (test boards)
    board = board_of(made)
    y = 0.5
    for net in ("LINE", "GND", "LINE", "GND"):   # one above the other along the edge
        high, y = y, y + rng.uniform(0.3, 1.5)
        bar = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_POLY)
        end, slope = rng.uniform(0.2, 1.0), 0.04
        more = slope * (end + out)
        bar.SetPolyPoints([pcbnew.VECTOR2I(pcbnew.FromMM(30 + px), pcbnew.FromMM(20 + py)) for px, py in (
            (end, high), (end, y), (-out, y + more), (-out, high - more))])
        bar.SetFilled(True)
        bar.SetWidth(0)
        bar.SetLayer(rng.choice((pcbnew.F_Cu, pcbnew.B_Cu)))
        bar.SetNet(board.FindNet(net))
        board.Add(bar)
        y += rng.uniform(0.5, 4.0)
    rule = '(version 1)(rule "far" (condition "A.NetName != B.NetName") (constraint creepage (min 6mm)))'
    return sorted((g.layer, g.need, round(g.gap, 1)) for g in gc.check(
        board, kr.RuleBook({"Default": kr.NetClass("Default")}, [], rules=kr.parse_rules(rule))))


@pytest.mark.parametrize("seed", range(6))
def test_copper_past_the_edge_changes_nothing(seed: int) -> None:
    """What lies past the edge is milled away: a bar that ends there measures the same as one that goes on."""
    pytest.importorskip("pcbnew")
    ends_there = over_the_edge(seed, 0.0)
    assert ends_there
    assert over_the_edge(seed, 5.0) == ends_there


def test_the_reference_knows_the_ways_worked_out_by_hand() -> None:
    """A straight line, one round the end of a slot, and one through a slot give the lengths geometry gives."""
    left, right, below = (Line((x, 9.0), (x, 11.0), 0.5, side) for x, side in ((5.0, 0), (11.0, 0), (5.0, 1)))
    edge = [(0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)]
    assert Reference(Plan(20, 20, edge), 9).one_side([left], [right]) == pytest.approx(5.0, abs=0.01)
    slot = Reference(Plan(20, 20, edge, [Box(8, 10, 1.0, 3.0)]), 12)
    assert 5.0 < slot.one_side([left], [right]) < 2 * (math.hypot(2.0, 2.0) - 0.5) + 2.0   # less than by sharp corners
    assert slot.through([left], [below]) == pytest.approx(1.5 + THICK + 1.5, abs=0.03)
    narrow = Reference(Plan(20, 20, edge, [Box(8, 10, 0.4, 3.0)]), 9)   # bridged by dirt
    assert narrow.one_side([left], [right]) == pytest.approx(5.0, abs=0.01)


def main(start: int, end: int) -> int:
    """Compare the boards of seeds start to end - 1 and print a line for each; return 1 if one is bad."""
    bad = 0
    for seed in range(start, end):
        began = time.monotonic()
        said, wrong = compare(seed)
        bad += bool(wrong)
        print(f"{seed}: {'BAD' if wrong else 'ok'}, {time.monotonic() - began:.1f} s", *(wrong or said), sep="\n    ",
              flush=True)
    print(f"{bad} of {end - start} boards bad")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
