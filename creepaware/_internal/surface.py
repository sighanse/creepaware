"""Find the shortest way along a board's surface: round slots and cut-outs, and through them to the other side.

gap_check.py takes the straight line between two pieces of copper first. Where a slot, a hole without plating or a
notch in the board's edge lies near, or the copper is on opposite sides, Surface.way() measures the real way:

- On one side the way is a chain of straight lines that bends only at corners of the cut-outs, so a search over those
  corners finds the shortest one (a visibility graph).
- To the other side it crosses a wall: the board's edge, or the wall of a slot or unplated hole. The wall is flat once
  unrolled, so crossing it costs hypot(board thickness, distance along the wall). The places where the way enters and
  leaves the wall are tried every STEP.

A cut-out narrower than the groove width given doesn't lengthen a way: dirt bridges it (IEC 60664-1). Its wall still
leads to the other side. Sharp inner corners count as round (radius: half the groove width), as a cutter leaves them.
Lengths are in mm, coordinates in KiCad's units (nm). Needs pcbnew.
"""
from __future__ import annotations

import heapq
import itertools
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from creepaware._internal.slots import nearest

FINE = 2000          # nm, how far a polygon may stray from a round shape
EASE = 5000          # nm, a line may graze a cut-out by this much: corners lie on its outline
GROOVES = {1: 0.25, 2: 1.0, 3: 1.5}   # mm, a narrower slot is bridged by dirt: IEC 60664-1 Table 1, by pollution degree
DEGREE = 2           # the pollution degree unless told otherwise: indoors, dirt that may conduct when damp now and then
ROUNDING = 0.01      # mm, a slot this much narrower than the groove width still counts: drawn at just that width
STEP = 50_000        # nm, between the places where a way may cross a wall

Point = tuple[float, float]
Edge = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class Node:
    """A place a way may pass: a corner of a cut-out, or a place on a wall (wall >= 0, along: distance on it)."""

    x: float
    y: float
    side: int             # 0: the side the way starts on, 1: the other one
    wall: int = -1
    along: float = 0.0


def rings(shape: Any) -> Iterator[list[Point]]:
    """Yield the corners of every outline and hole of a KiCad polygon set."""
    for i in range(shape.OutlineCount()):
        for chain in (shape.Outline(i), *(shape.Hole(i, k) for k in range(shape.HoleCount(i)))):
            yield [(p.x, p.y) for p in (chain.CPoint(n) for n in range(chain.PointCount()))]


def edges(shape: Any) -> list[Edge]:
    """Return the straight pieces of a shape's outlines."""
    return [(*a, *b) for ring in rings(shape) for a, b in zip(ring, ring[1:] + ring[:1], strict=True)]


def box_of(x0: int, y0: int, x1: int, y1: int) -> Any:
    """Return a rectangle as a KiCad polygon set."""
    import pcbnew
    out = pcbnew.SHAPE_POLY_SET()
    out.NewOutline()
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        out.Append(x, y)
    return out


def around(shape: Any, grow: float) -> Any:
    """Return the box round a shape, grow mm larger on every side."""
    import pcbnew
    box, g = shape.BBox(), pcbnew.FromMM(grow)
    return box_of(box.GetLeft() - g, box.GetTop() - g, box.GetRight() + g, box.GetBottom() + g)


def groove_of(board: Any, degree: int) -> float:
    """Return the width (mm) from which a slot counts: the pollution degree's, or the board's own when that is more."""
    import pcbnew
    return max(GROOVES[degree], float(pcbnew.ToMM(board.GetDesignSettings().m_MinGrooveWidth)))


def widest_hole(item: Any) -> int:
    """Return the width (KiCad units) of a pad's or via's hole, any countersink, counterbore or backdrill included."""
    import pcbnew
    plain = (pcbnew.PAD_DRILL_POST_MACHINING_MODE_UNKNOWN, pcbnew.PAD_DRILL_POST_MACHINING_MODE_NOT_POST_MACHINED)
    via = isinstance(item, pcbnew.PCB_VIA)
    drill = item.GetDrillValue() if via else max(item.GetDrillSizeX(), item.GetDrillSizeY())
    return max(drill, item.GetTopBackdrillSize() or 0, item.GetBottomBackdrillSize() or 0,
               *(size for mode, size in ((item.GetFrontPostMachiningMode(), item.GetFrontPostMachiningSize()),
                                         (item.GetBackPostMachiningMode(), item.GetBackPostMachiningSize()))
                 if mode not in plain))


def without_grooves(area: Any, groove: float) -> Any:
    """Return a board's area with every cut-out narrower than groove (mm) filled: dirt bridges those."""
    import pcbnew
    closed, half = pcbnew.SHAPE_POLY_SET(area), pcbnew.FromMM(max(groove - ROUNDING, 0.0) / 2)
    if half:   # grow and shrink again: what is narrower than groove stays filled
        closed.Inflate(half, pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, FINE)
        closed.Deflate(half, pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, FINE)
    return closed


class Surface:
    """The surface of a board: area (outline with its cut-outs), what a way must go round, and the walls."""

    def __init__(self, area: Any, thickness: float, groove: float) -> None:
        """Take the board's area, its thickness and the width (mm) below which a cut-out doesn't count."""
        import pcbnew
        self.area, self.thick = area, pcbnew.FromMM(thickness)
        closed = without_grooves(area, groove)
        self.corners = [p for ring in rings(closed) for p in ring]
        closed.Inflate(EASE, pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, FINE)
        self.gone = around(area, 100.0)
        self.gone.BooleanSubtract(closed)
        self.rims = list(rings(area))
        self.walls = [self._places(ring) for ring in self.rims]
        self.solid = pcbnew.SHAPE_POLY_SET(area)   # the board without its outermost EASE
        self.solid.Deflate(EASE, pcbnew.CORNER_STRATEGY_ALLOW_ACUTE_CORNERS, FINE)

    @staticmethod
    def _places(ring: list[Point]) -> tuple[float, list[tuple[float, float, float]]]:
        """Return a wall's length and its places (x, y, distance along it): every corner, and every STEP."""
        out, along = [], 0.0
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True):
            long = math.hypot(x2 - x1, y2 - y1)
            n = max(1, math.ceil(long / STEP))
            out += [(x1 + (x2 - x1) * k / n, y1 + (y2 - y1) * k / n, along + long * k / n) for k in range(n)]
            along += long
        return along, out

    def near_wall(self, width: float) -> Any:
        """Return the part of the board within width (mm) of a wall."""
        import pcbnew
        inner, band = pcbnew.SHAPE_POLY_SET(self.area), pcbnew.SHAPE_POLY_SET(self.area)
        inner.Deflate(pcbnew.FromMM(width), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, FINE)
        band.BooleanSubtract(inner)
        return band

    def open_round(self, shape: Any, reach: float) -> bool:
        """Return True if nothing within reach (mm) of a shape can lengthen a way."""
        box = around(shape, reach)
        box.BooleanIntersection(self.gone)
        return not box.OutlineCount()

    def way(self, a: Any, b: Any, most: float, through: bool = False) -> tuple[float, Point | None] | None:
        """Return the shortest way from copper a to copper b if it is shorter than most (mm), else None.

        The result is the length (mm) and a place on the way: where it ends at b or, for a way through to the other
        side, where it crosses the wall; None where the two overlap. Both shapes should be cut to what lies near (within
        most of the other one): every edge of theirs is looked at.
        """
        if not through:   # overlapping copper: from a corner to the other's edge it may be far
            import pcbnew
            short = pcbnew.SHAPE_POLY_SET(a)
            short.BooleanIntersection(b)
            if short.OutlineCount():
                return 0.0, None
        return _Search(self, a, b, most, through).run()

    def through_air(self, a: Any, b: Any, most: float) -> tuple[float, Point] | None:
        """Return the shortest way through the air from copper a to copper b on the other side, if below most (mm).

        It goes straight to a rim, through the opening or past the edge, and straight on: (mm, where it takes the rim).
        Never longer than way(..., through=True), which keeps to the wall.
        """
        import pcbnew
        best, where = float(pcbnew.FromMM(most)), None

        def far(shape: Any, p: Point) -> float:
            return math.sqrt(shape.SquaredDistance(pcbnew.VECTOR2I(round(p[0]), round(p[1])), False))

        def rims_near(shape: Any) -> list[list[tuple[float, Point]]]:
            """Return, per wall, (distance, place) for the places near enough to a shape."""
            box = around(shape, most).BBox()
            x0, y0, x1, y1 = box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom()
            return [[(away, (x, y)) for x, y, _s in wall if x0 < x < x1 and y0 < y < y1
                     and (away := far(shape, (x, y))) + self.thick < best] for _long, wall in self.walls]

        for rim, near, ends in zip(self.rims, rims_near(a), rims_near(b), strict=True):
            if not near or not ends:
                continue
            there = {p: two for two, p in ends}
            for one, p in near:   # straight down
                if one + there.get(p, math.inf) + self.thick < best:
                    best, where = one + there[p] + self.thick, p
            ends.sort()
            for one, p in sorted(near):   # at a slant
                for two, q in ends:
                    if one + two + self.thick >= best - 1:
                        break
                    flat = math.sqrt((best - one - two) ** 2 - self.thick ** 2)   # as far as it may go sideways
                    if math.dist(p, q) < flat and (side := self._outside(rim, p, q, flat)) < flat:
                        best, where = one + two + math.hypot(side, self.thick), p
        return (float(pcbnew.ToMM(round(best))), where) if where else None

    def _outside(self, rim: list[Point], p: Point, q: Point, most: float) -> float:
        """Return the shortest way beside the board from p to q on a rim, seen from above; inf: most or longer."""
        import pcbnew

        def free(a: Point, b: Point) -> bool:
            ends = (pcbnew.VECTOR2I(round(x), round(y)) for x, y in (a, b))
            return not self.solid.Collide(pcbnew.SEG(*ends), 0)

        corners = [c for c in rim if math.dist(p, c) + math.dist(c, q) < most] + [q]
        heap, done = [(math.dist(p, q), 0.0, p)], set()
        while heap:
            _least, length, at = heapq.heappop(heap)
            if at == q:
                return length
            if at in done:
                continue
            done.add(at)
            for c in corners:
                so_far = length + math.dist(at, c)
                if c not in done and so_far + math.dist(c, q) < most and free(at, c):
                    heapq.heappush(heap, (so_far + math.dist(c, q), so_far, c))
        return math.inf


class _Search:
    """One search (A*). Entries on the heap are lower bounds until they are checked for a free line of sight."""

    def __init__(self, surface: Surface, a: Any, b: Any, most: float, through: bool) -> None:
        """Collect the places that can lie on a way shorter than most."""
        import pcbnew
        self.pcb, self.surface, self.a, self.b = pcbnew, surface, a, b
        self.most, self.drop = pcbnew.FromMM(most), surface.thick if through else 0
        self.gone = around(a, most)
        self.gone.BooleanIntersection(surface.gone)
        self.a_edges, self.b_edges = edges(a), edges(b)
        self.nodes: list[Node] = []
        self.ahead: list[float] = []     # per node: at least this far from b
        self.behind: list[float] = []    # per node: at least this far from a
        self.ends: dict[int, Point] = {}   # node -> where the straight line from it ends at b; -1: the line from a
        self._collect(through)

    def _collect(self, through: bool) -> None:
        box = self.a.BBox()
        x0, y0 = box.GetLeft() - self.most, box.GetTop() - self.most
        x1, y1 = box.GetRight() + self.most, box.GetBottom() + self.most
        places = [(x, y, -1, 0.0) for x, y in self.surface.corners if x0 < x < x1 and y0 < y < y1]
        if through:
            places += [(x, y, i, s) for i, (_long, wall) in enumerate(self.surface.walls) for x, y, s in wall
                       if x0 < x < x1 and y0 < y < y1]
        for x, y, wall, along in places:
            back, ahead = self._straight(self.a, x, y), self._straight(self.b, x, y)
            if math.hypot(self.drop, back + ahead) < self.most:
                for side in (0, 1) if through else (0,):
                    self.nodes.append(Node(x, y, side, wall, along))
                    self.behind.append(back)
                    self.ahead.append(math.hypot(self.drop, ahead) if side == 0 else ahead)

    def _straight(self, shape: Any, x: float, y: float) -> float:
        return math.sqrt(shape.SquaredDistance(self.pcb.VECTOR2I(round(x), round(y)), False))

    def _sees(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        """Return True if the straight line between two places stays on the board."""
        v = self.pcb.VECTOR2I
        return not self.gone.Collide(self.pcb.SEG(v(round(x1), round(y1)), v(round(x2), round(y2))), 0)

    def _reach(self, pieces: list[Edge], shape: Any, x: float, y: float, most: float) -> tuple[float, Point]:
        """Return the shortest free straight line from a place to a shape, and its end; infinite: none under most.

        Per edge only its nearest point counts: where that is hidden, a shorter or equal way bends at the corner
        that hides it.
        """
        if self._straight(shape, x, y) == 0:
            return 0.0, (x, y)
        for far, px, py in sorted((math.dist((x, y), p), *p) for p in (nearest(e, x, y) for e in pieces)):
            if far >= most:
                break
            if self._sees(x, y, px, py):
                return far, (px, py)
        return math.inf, (x, y)

    def _direct(self) -> tuple[float, Point]:
        """Return the shortest free straight line between the two shapes, and its end at b.

        One end is a corner of one of them.
        """
        lines = [(math.dist(c, p), *c, *p) for c in {e[:2] for e in self.a_edges}
                 for p in (nearest(e, *c) for e in self.b_edges)]
        lines += [(math.dist(c, p), *p, *c) for c in {e[:2] for e in self.b_edges}
                  for p in (nearest(e, *c) for e in self.a_edges)]
        for far, x1, y1, x2, y2 in sorted(line for line in lines if line[0] < self.most):
            if self._sees(x1, y1, x2, y2):
                return far, (x2, y2)
        return math.inf, (0.0, 0.0)

    def run(self) -> tuple[float, Point | None] | None:
        """Return the shortest way (see Surface.way)."""
        start, goal, order = -1, len(self.nodes), itertools.count()
        heap: list[tuple[float, int, float, int, int, bool]] = []   # least total, order, length so far, from, to, sure
        came = [start] * len(self.nodes)
        done: dict[int, float] = {}

        def push(length: float, one: int, two: int, sure: bool) -> None:
            least = length + (0.0 if two == goal else self.ahead[two])
            if least < self.most:
                heapq.heappush(heap, (least, next(order), length, one, two, sure))

        for i, node in enumerate(self.nodes):
            if node.side == 0:
                push(self.behind[i], start, i, False)
        if not self.drop:
            push(0.0, start, goal, False)
        while heap:
            _least, _n, length, one, two, sure = heapq.heappop(heap)
            if two in done:
                continue
            if not sure:
                real = self._length(one, two, done.get(one, 0.0), goal)
                if real > length + 1:
                    push(real, one, two, True)
                    continue
            if two == goal:
                return self.pcb.ToMM(round(length)), self._crossing(came, one) if self.drop else self.ends[one]
            done[two], came[two] = length, one
            if self.nodes[two].side == 1 or not self.drop:
                push(length + self.ahead[two], two, goal, False)
            for i, leg, free in self._legs(two):
                if i not in done:
                    push(length + leg, two, i, free)
        return None

    def _legs(self, at: int) -> Iterator[tuple[int, float, bool]]:
        """Yield where a way can go on from a node: (node, length, True if nothing can be in between)."""
        here = self.nodes[at]
        for i, node in enumerate(self.nodes):
            if node.side == here.side:   # to a corner, or on the first side to the place where it takes the wall
                if node.wall < 0 or (here.wall < 0 and here.side == 0):
                    yield i, math.dist((here.x, here.y), (node.x, node.y)), False
            elif here.side == 0 and node.wall == here.wall >= 0:
                along = abs(node.along - here.along)
                yield i, math.hypot(self.drop, min(along, self.surface.walls[here.wall][0] - along)), True

    def _length(self, one: int, two: int, so_far: float, goal: int) -> float:
        """Return the real length of a way whose last leg is one -> two (infinite: something is between them)."""
        if two == goal:
            last, self.ends[one] = (self._direct() if one < 0 else
                                    self._reach(self.b_edges, self.b, *self._at(one), self.most - so_far))
            return so_far + last
        if one < 0:
            return self._reach(self.a_edges, self.a, *self._at(two), self.most - self.ahead[two])[0]
        line = (*self._at(one), *self._at(two))
        return so_far + math.dist(line[:2], line[2:]) if self._sees(*line) else math.inf

    def _at(self, i: int) -> Point:
        return self.nodes[i].x, self.nodes[i].y

    def _crossing(self, came: list[int], last: int) -> Point | None:
        """Return where the way ending at node last crossed the wall."""
        while last >= 0:
            before = came[last]
            if before >= 0 and self.nodes[before].side != self.nodes[last].side:
                return self._at(last)
            last = before
        return None
