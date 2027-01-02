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
from collections.abc import Container, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from creepaware._internal.areas import Area, polygon, rectangle
from creepaware._internal.geometry import Edge, mm, nm
from creepaware._internal.kicad import board as kb
from creepaware._internal.slots import nearest

EASE = 5000          # nm, a line may graze a cut-out by this much: corners lie on its outline
GROOVES = {1: 0.25, 2: 1.0, 3: 1.5}   # mm, a narrower slot is bridged by dirt: IEC 60664-1 Table 1, by pollution degree
DEGREE = 2           # the pollution degree unless told otherwise: indoors, dirt that may conduct when damp now and then
ROUNDING = 0.01      # mm, a slot this much narrower than the groove width still counts: drawn at just that width
STEP = 50_000        # nm, between the places where a way may cross a wall
FENCE = 50_000       # nm, how far into a cut-out the fence starts that closes off a way round it
MOST_WAYS = 10       # ways round one cut-out after another that are looked for between two pieces of copper

Point = tuple[float, float]
Stop = tuple[float, float, int]   # a place on a way, and its side: 0 the one the way starts on, 1 the other one


class Way(NamedTuple):
    """A way between copper: its length, a place on it, its bends with both ends, and the wall it crosses (-1: none)."""

    mm: float
    at: Point | None
    path: tuple[Stop, ...] = ()
    wall: int = -1


@dataclass(frozen=True, slots=True)
class Node:
    """A place a way may pass: a corner of a cut-out, or a place on a wall (wall >= 0, along: distance on it)."""

    x: float
    y: float
    side: int             # 0: the side the way starts on, 1: the other one
    wall: int = -1
    along: float = 0.0


def edges(shape: Area) -> list[Edge]:
    """Return the straight pieces of a shape's outlines."""
    return [(*a, *b) for ring in shape.rings for a, b in zip(ring, [*ring[1:], *ring[:1]], strict=True)]


def foot(shape: Area, x: float, y: float) -> Point:
    """Return the place of a shape nearest to x, y: that place itself when it lies inside."""
    if shape.holds(x, y):
        return x, y
    return min((nearest(e, x, y) for e in edges(shape)), key=lambda p: math.dist(p, (x, y)))


def around(shape: Area, grow: float) -> Area:
    """Return the box round a shape, grow mm larger on every side."""
    (x0, y0, x1, y1), g = shape.box, nm(grow)
    return rectangle(x0 - g, y0 - g, x1 + g, y1 + g)


def groove_of(board: Any, degree: int) -> float:
    """Return the width (mm) from which a slot counts: the pollution degree's, or the board's own when that is more."""
    return max(GROOVES[degree], mm(kb.least_groove(board)))


def without_grooves(area: Area, groove: float) -> Area:
    """Return a board's area with every cut-out narrower than groove (mm) filled: dirt bridges those."""
    half = nm(max(groove - ROUNDING, 0.0) / 2)
    return area.grown(half).shrunk(half) if half else area   # what is narrower than groove stays filled


class Surface:
    """The surface of a board: area (outline with its cut-outs), what a way must go round, and the walls."""

    def __init__(self, area: Area, thickness: float, groove: float) -> None:
        """Take the board's area, its thickness and the width (mm) below which a cut-out doesn't count."""
        self.area, self.thick = area, nm(thickness)
        closed = without_grooves(area, groove)
        self.corners = [p for ring in closed.rings for p in ring]
        self.gone = around(area, 100.0).less(closed.grown(EASE))
        self.rims = list(area.rings)
        self.walls = [self._places(ring) for ring in self.rims]
        self.solid = area.shrunk(EASE, sharp=True)   # the board without its outermost EASE

    @staticmethod
    def _places(ring: Sequence[Point]) -> tuple[float, list[tuple[float, float, float]]]:
        """Return a wall's length and its places (x, y, distance along it): every corner, and every STEP."""
        out, along = [], 0.0
        for (x1, y1), (x2, y2) in zip(ring, [*ring[1:], *ring[:1]], strict=True):
            long = math.hypot(x2 - x1, y2 - y1)
            n = max(1, math.ceil(long / STEP))
            out += [(x1 + (x2 - x1) * k / n, y1 + (y2 - y1) * k / n, along + long * k / n) for k in range(n)]
            along += long
        return along, out

    def near_wall(self, width: float) -> Area:
        """Return the part of the board within width (mm) of a wall."""
        return self.area.less(self.area.shrunk(nm(width)))

    def open_round(self, shape: Area, reach: float) -> bool:
        """Return True if nothing within reach (mm) of a shape can lengthen a way."""
        return not around(shape, reach).common(self.gone)

    def way(self, a: Area, b: Area, most: float, through: bool = False) -> Way | None:
        """Return the shortest way from copper a to copper b if it is shorter than most (mm), else None.

        The place given is where the way ends at b or, for a way through to the other
        side, where it crosses the wall; None where the two overlap. Both shapes should be cut to what lies near (within
        most of the other one): every edge of theirs is looked at.
        """
        if not through and a.common(b):   # overlapping copper: from a corner to the other's edge it may be far
            return Way(0.0, None)
        return _Search(self, a, b, most, through).run()

    def more_ways(self, a: Area, b: Area, most: float, first: Way, through: bool = False) -> Iterator[Way]:
        """Yield the ways left when first, which way() gave, is closed off, then the next one, and so on.

        One through an opening or over the edge: with that wall taken away. One round a slot's end: with the slot made
        longer there. A straight one ends the search: close_places.py finds those that are left.
        """
        search, last = _Search(self, a, b, most, through), first
        for _ in range(MOST_WAYS):
            if not search.close_off(last) or not (found := search.run()):
                return
            yield found
            last = found

    def free(self, path: Sequence[Stop]) -> bool:
        """Return True if the straight lines of a way on one side stay on the board."""
        return not any(self.gone.crossed(*p[:2], *q[:2]) for p, q in itertools.pairwise(path))

    def through_air(self, a: Area, b: Area, most: float) -> Way | None:
        """Return the shortest way through the air from copper a to copper b on the other side, if below most (mm).

        It goes straight to a rim, through the opening or past the edge, and straight on; the place given is where it
        takes the rim. Never longer than way(..., through=True), which keeps to the wall.
        """
        best: Way | None = None
        for wall in range(len(self.rims)):
            best = self._past(wall, a, b, best.mm if best else most) or best
        return best

    def through_each(self, a: Area, b: Area, most: float) -> Iterator[Way]:
        """Yield the shortest way of through_air() past each rim: the edge, and every opening."""
        for wall in range(len(self.rims)):
            if way := self._past(wall, a, b, most):
                yield way

    def _past(self, wall: int, a: Area, b: Area, most: float) -> Way | None:
        """Return the shortest way through the air past one rim, if below most (mm)."""
        best, ends = float(nm(most)), None

        def near(shape: Area) -> list[tuple[float, Point]]:
            """Return (distance, place) for the places of the rim near enough to a shape."""
            x0, y0, x1, y1 = around(shape, most).box
            return [(away, (x, y)) for x, y, _s in self.walls[wall][1] if x0 < x < x1 and y0 < y < y1
                    and (away := shape.distance(x, y)) + self.thick < best]

        if not (starts := near(a)) or not (there := near(b)):
            return None
        far = {p: two for two, p in there}
        for one, p in starts:   # straight down
            if one + far.get(p, math.inf) + self.thick < best:
                best, ends = one + far[p] + self.thick, (p, p)
        there.sort()
        for one, p in sorted(starts):   # at a slant
            for two, q in there:
                if one + two + self.thick >= best - 1:
                    break
                flat = math.sqrt((best - one - two) ** 2 - self.thick ** 2)   # as far as it may go sideways
                if math.dist(p, q) < flat and (side := self._outside(self.rims[wall], p, q, flat)) < flat:
                    best, ends = one + two + math.hypot(side, self.thick), (p, q)
        if ends is None:
            return None
        p, q = ends
        path = (*foot(a, *p), 0), (*p, 0), (*q, 1), (*foot(b, *q), 1)
        return Way(mm(round(best)), p, path, wall)

    def _outside(self, rim: Sequence[Point], p: Point, q: Point, most: float) -> float:
        """Return the shortest way beside the board from p to q on a rim, seen from above; inf: most or longer."""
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
                if c not in done and so_far + math.dist(c, q) < most and not self.solid.crossed(*at, *c):
                    heapq.heappush(heap, (so_far + math.dist(c, q), so_far, c))
        return math.inf


class _Search:
    """One search (A*). Entries on the heap are lower bounds until they are checked for a free line of sight."""

    def __init__(self, surface: Surface, a: Area, b: Area, most: float, through: bool) -> None:
        """Collect the places that can lie on a way shorter than most."""
        self.surface, self.a, self.b = surface, a, b
        self.most, self.drop = nm(most), surface.thick if through else 0
        self.gone = around(a, most).common(surface.gone)
        self.a_edges, self.b_edges = edges(a), edges(b)
        self.nodes: list[Node] = []
        self.ahead: list[float] = []     # per node: at least this far from b
        self.behind: list[float] = []    # per node: at least this far from a
        self.ends: dict[int, Point] = {}     # node -> where the straight line from it ends at b; -1: the line from a
        self.starts: dict[int, Point] = {}   # node -> where the straight line to it starts at a; -1: the line to b
        self.barred: set[int] = set()        # walls no way may cross any more
        self._collect(most, through)

    def _collect(self, most: float, through: bool) -> None:
        x0, y0, x1, y1 = around(self.a, most).box
        places: list[tuple[float, float, int, float]] = [
            (x, y, -1, 0.0) for x, y in self.surface.corners if x0 < x < x1 and y0 < y < y1]
        if through:
            places += [(x, y, i, s) for i, (_long, wall) in enumerate(self.surface.walls) for x, y, s in wall
                       if x0 < x < x1 and y0 < y < y1]
        for x, y, wall, along in places:
            back, ahead = self.a.distance(x, y), self.b.distance(x, y)
            if math.hypot(self.drop, back + ahead) < self.most:
                for side in (0, 1) if through else (0,):
                    self.nodes.append(Node(x, y, side, wall, along))
                    self.behind.append(back)
                    self.ahead.append(math.hypot(self.drop, ahead) if side == 0 else ahead)

    def _sees(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        """Return True if the straight line between two places stays on the board."""
        return not self.gone.crossed(x1, y1, x2, y2)

    def _reach(self, pieces: list[Edge], shape: Area, x: float, y: float, most: float) -> tuple[float, Point]:
        """Return the shortest free straight line from a place to a shape, and its end; infinite: none under most.

        Per edge only its nearest point counts: where that is hidden, a shorter or equal way bends at the corner
        that hides it.
        """
        if shape.distance(x, y) == 0:
            return 0.0, (x, y)
        for far, px, py in sorted((math.dist((x, y), p), *p) for p in (nearest(e, x, y) for e in pieces)):
            if far >= most:
                break
            if self._sees(x, y, px, py):
                return far, (px, py)
        return math.inf, (x, y)

    def _direct(self) -> tuple[float, Point, Point]:
        """Return the shortest free straight line between the two shapes, and its ends at a and b.

        One end is a corner of one of them. The lines from a corner are only worked out once nothing that is left can
        be shorter than the corner's distance from the other shape.
        """
        corners = ((c, shape is self.b, shape) for edges, shape in ((self.a_edges, self.b), (self.b_edges, self.a))
                   for c in {e[:2] for e in edges})
        waiting = sorted(((shape.distance(*c) - EASE, *c, at_a) for c, at_a, shape in corners), reverse=True)
        lines: list[tuple[float, float, float, float, float]] = []   # a heap: length, end at a, end at b
        while waiting or lines:
            if waiting and (not lines or waiting[-1][0] <= lines[0][0]):
                least, x, y, at_a = waiting.pop()
                if least >= self.most:
                    waiting.clear()
                    continue
                for px, py in (nearest(e, x, y) for e in (self.b_edges if at_a else self.a_edges)):
                    if (far := math.dist((x, y), (px, py))) < self.most:
                        heapq.heappush(lines, (far, x, y, px, py) if at_a else (far, px, py, x, y))
                continue
            far, x1, y1, x2, y2 = heapq.heappop(lines)
            if self._sees(x1, y1, x2, y2):
                return far, (x1, y1), (x2, y2)
        return math.inf, (0.0, 0.0), (0.0, 0.0)

    def run(self) -> Way | None:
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
                return self._as_way(mm(round(length)), came, one)
            done[two], came[two] = length, one
            if self.nodes[two].side == 1 or not self.drop:
                push(length + self.ahead[two], two, goal, False)
            for i, leg, free in self._legs(two, done):
                push(length + leg, two, i, free)
        return None

    def _legs(self, at: int, done: Container[int]) -> Iterator[tuple[int, float, bool]]:
        """Yield where a way can go on from a node: (node not done, length, True if nothing can be in between)."""
        here = self.nodes[at]
        for i, node in enumerate(self.nodes):
            if i in done:
                continue
            if node.side == here.side:   # to a corner, or on the first side to the place where it takes the wall
                if node.wall < 0 or (here.wall < 0 and here.side == 0):
                    yield i, math.dist((here.x, here.y), (node.x, node.y)), False
            elif here.side == 0 and node.wall == here.wall >= 0 and here.wall not in self.barred:
                along = abs(node.along - here.along)
                yield i, math.hypot(self.drop, min(along, self.surface.walls[here.wall][0] - along)), True

    def _length(self, one: int, two: int, so_far: float, goal: int) -> float:
        """Return the real length of a way whose last leg is one -> two (infinite: something is between them)."""
        if two == goal:
            if one < 0:
                last, self.starts[one], self.ends[one] = self._direct()
            else:
                last, self.ends[one] = self._reach(self.b_edges, self.b, *self._at(one), self.most - so_far)
            return so_far + last
        if one < 0:
            last, self.starts[two] = self._reach(self.a_edges, self.a, *self._at(two), self.most - self.ahead[two])
            return last
        line = (*self._at(one), *self._at(two))
        return so_far + math.dist(line[:2], line[2:]) if self._sees(*line) else math.inf

    def _at(self, i: int) -> Point:
        return self.nodes[i].x, self.nodes[i].y

    def _as_way(self, mm: float, came: list[int], last: int) -> Way:
        """Return the way that ends with node last, before the straight line to b (-1: there is only that line)."""
        nodes = [last] if last >= 0 else []
        while nodes and came[nodes[-1]] >= 0:
            nodes.append(came[nodes[-1]])
        nodes.reverse()
        path = [(*self.starts[nodes[0] if nodes else -1], 0)]
        path += [(n.x, n.y, n.side) for n in (self.nodes[i] for i in nodes)]
        path.append((*self.ends[last], 1 if self.drop else 0))
        if not self.drop:
            return Way(mm, self.ends[last], tuple(path))
        low = next(self.nodes[i] for i in nodes if self.nodes[i].side)   # the first place on the other side
        return Way(mm, (low.x, low.y), tuple(path), low.wall)

    def close_off(self, way: Way) -> bool:
        """Close a way and all beside it off for run(): return False when it is a straight one, or none."""
        if way.wall >= 0:
            self.barred.add(way.wall)
            return True
        bends = way.path[1:-1]
        for k in sorted(range(len(bends)), key=lambda i: abs(2 * i + 1 - len(bends))):   # the middle one first
            (px, py, _), (x, y, _), (qx, qy, _) = way.path[k:k + 3]
            back, on = math.dist((px, py), (x, y)), math.dist((x, y), (qx, qy))
            if min(back, on) == 0:
                continue
            dx, dy = (x - px) / back + (x - qx) / on, (y - py) / back + (y - qy) / on   # away from the cut-out
            if (long := math.hypot(dx, dy)) > 1e-6:
                self._fence(x, y, dx / long, dy / long)
                return True
        return False

    def _fence(self, x: float, y: float, dx: float, dy: float) -> None:
        """Make a cut-out longer: a thin wall from its corner x, y on, as far as any way goes."""
        self.gone = self.gone.joined(polygon(
            (round(x + dx * along - dy * across), round(y + dy * along + dx * across))
            for along, across in ((-FENCE, -EASE), (self.most, -EASE), (self.most, EASE), (-FENCE, EASE))))
