"""How far copper lies from the other side of the board: over the board's edge, or through a cut-out or unplated hole.

Creepage runs along every surface, so also down the wall of a slot and on along the bottom. This gives the router
(close_cells.py) the ways surface.py measures on the finished board, a little too short rather than too long:

- A wall is flat once unrolled: crossing it costs hypot(board thickness, distance along the wall).
- The walls are cut into pieces of STEP at most. A distance to a piece counts to its nearest end, less what the way may
  save by crossing somewhere else on it.
- A shortest way leaves a wall straight on the board's side of it: a way bent round the wall's own end is no shorter
  than crossing at that end. So copper behind a slot is left out, though the straight line to it is short.
- Cut-outs of other walls in between are ignored, which can only make a way shorter.
- Through the air a way may leave the wall and cross the opening at a slant: there the straight line between two pieces
  counts, even where the board is in it. Beside an outline without notches nothing is shorter than the wall itself.

Lengths are in mm. Standard library only.
"""
from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise

from creepaware._internal.geometry import Capsule, Circle, Outline, Polygon, Pt, Shape, bbox, capsule_gap, distance

STEP = 0.1       # mm, longest piece of a wall: ways come out up to about this much too short
MANY = 32        # sides from which a polygon, such as a filled pour, is sorted before it is measured
FLAT = 1e-9      # a corner that turns less than this is none
KEPT = 4000      # answers of Walls.behind() remembered: the same copper is asked about again and again


@dataclass(frozen=True, slots=True)
class Face:
    """A straight stretch of a wall, seen from above: from (x, y) along (ux, uy), the board on its left."""

    x: float
    y: float
    ux: float
    uy: float
    long: float
    first: int      # its first piece in the ring's list
    pieces: int

    def side(self, x: float, y: float) -> float:
        """Return how far (mm) a point lies on the board's side of the face's line, negative beyond it."""
        return self.ux * (y - self.y) - self.uy * (x - self.x)

    def along(self, x: float, y: float) -> float:
        """Return how far (mm) along the face a point lies."""
        return self.ux * (x - self.x) + self.uy * (y - self.y)

    def clip(self, shape: Shape) -> Shape | None:
        """Return the part of a shape a way from this face can reach straight, None if there is none.

        Circles and tracks are cut where their copper ends on the board's side; a polygon is taken whole or not at all.
        """
        match shape:
            case Circle(x, y, r):
                return shape if self.side(x, y) >= -r else None
            case Capsule(x1, y1, x2, y2, r):
                a, b = self.side(x1, y1) + r, self.side(x2, y2) + r
                if a < 0 and b < 0:
                    return None
                if a >= 0 and b >= 0:
                    return shape
                t = a / (a - b)
                cut = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                return Capsule(x1, y1, *cut, r) if a > 0 else Capsule(*cut, x2, y2, r)
            case _:
                return shape if any(self.side(*p) >= 0 for p in shape.pts) else None


@dataclass(frozen=True, slots=True)
class Piece:
    """A piece of a face as a line without width, and how far (mm) copper on the other side is from it at least."""

    line: Capsule
    behind: float


@dataclass(frozen=True, slots=True)
class _Ring:
    """A closed wall: its faces, its length, and per piece the middle's place along the wall and half its length.

    spots: the middles seen from above. bulges: the board lies inside and has no notch.
    """

    faces: list[Face]
    long: float
    middles: list[tuple[float, float]]
    spots: list[Pt]
    bulges: bool


Behind = list[tuple[Face, list[Piece]]]


def _ring(pts: Sequence[Pt], outer: bool) -> _Ring:
    """Return a wall from its corners; outer: the board lies inside it, else round it."""
    turn = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in pairwise((*pts, pts[0])))
    if (turn > 0) != outer:   # the board on the left
        pts = pts[::-1]
    faces: list[Face] = []
    middles: list[tuple[float, float]] = []
    spots: list[Pt] = []
    at = 0.0
    for (x1, y1), (x2, y2) in pairwise((*pts, pts[0])):
        long = math.hypot(x2 - x1, y2 - y1)
        if not long:
            continue
        n = math.ceil(long / STEP)
        faces.append(Face(x1, y1, (x2 - x1) / long, (y2 - y1) / long, long, len(middles), n))
        middles += [(at + long * (k + 0.5) / n, long / n / 2) for k in range(n)]
        spots += [(x1 + (x2 - x1) * (k + 0.5) / n, y1 + (y2 - y1) * (k + 0.5) / n) for k in range(n)]
        at += long
    bulges = outer and all(a.ux * b.uy - a.uy * b.ux >= -FLAT for a, b in pairwise((*faces, *faces[:1])))
    return _Ring(faces, at, middles, spots, bulges)


class Walls:
    """The walls of a board: ways from copper on one side to copper on the other."""

    def __init__(self, areas: Iterable[Sequence[Sequence[Pt]]], thick: float) -> None:
        """Take each separate board as [outline, cut-out, ...] (corners in order) and the board's thickness."""
        self.thick = thick
        self._rings = [_ring(pts, k == 0) for area in areas for k, pts in enumerate(area)]
        self._known: dict[tuple[Shape, float, float | None], Behind] = {}

    def behind(self, shape: Shape, reach: float, along: float | None = None) -> Behind:
        """Return the pieces of wall that copper on the other side is less than reach (mm) from, by face.

        along: None for the way along the surface. Else reach is for the way through the air, and this is what is kept
        along the surface anyway: openings too small to make a difference are left out. Callers must not change the
        answer: it is remembered.
        """
        key = shape, reach, along
        if key not in self._known:
            if len(self._known) >= KEPT:
                self._known.clear()
            many = None
            if isinstance(shape, Polygon) and len(shape.pts) >= MANY and reach > self.thick:
                many = Outline(shape, reach - self.thick + STEP)
            self._known[key] = [found for ring in self._rings if along is None or self._shorter(ring, reach, along)
                                for found in self._cross(ring, shape, reach, many, along is not None)]
        return self._known[key]

    def _shorter(self, ring: _Ring, reach: float, along: float) -> bool:
        """Return whether a way through the air can be shorter than reach where the one along this wall is along."""
        saves = 0.0 if ring.bulges else math.hypot(self.thick, ring.long / 2) - self.thick
        return along < reach + saves

    def way(self, one: Shape, other: Shape, most: float, along: float | None = None) -> float:
        """Return the shortest way from one to other on the other side, or inf when it is most or longer.

        along: see behind().

        The pieces make it come out too short by an amount that depends on the end it is measured from. Neither end
        gives too long a way, so the longer answer is the nearer one, and the same whichever shape is named first.
        """
        if math.hypot(self.thick, max(self._apart(one, other), 0.0)) >= most:
            return math.inf   # straight through the board is never longer than round
        there = self._way_from(one, other, most, along)
        return there if there == math.inf else max(there, self._way_from(other, one, most, along))

    def _way_from(self, one: Shape, other: Shape, most: float, along: float | None) -> float:
        """Return way() as measured from one's end."""
        best = most
        for face, pieces in self.behind(one, most, along):
            near = face.clip(other)
            if near is None:
                continue
            for p in pieces:
                if p.behind < best:
                    best = min(best, p.behind + max(capsule_gap(p.line, near), 0.0))
        return best if best < most else math.inf

    @staticmethod
    def _apart(one: Shape, other: Shape) -> float:
        """Return at most the gap between two shapes, seen from above: that of the boxes round them."""
        a, b = bbox(one), bbox(other)
        return math.hypot(max(a[0] - b[2], b[0] - a[2], 0.0), max(a[1] - b[3], b[1] - a[3], 0.0))

    def _cross(self, ring: _Ring, shape: Shape, reach: float, many: Outline | None, air: bool) -> Behind:
        """Return behind() for one wall: the best place to enter it for every place to leave it.

        many: see _starts(). air: across the opening too, not only along the wall.
        """
        starts = self._starts(ring, shape, reach - self.thick, many)
        if not starts:
            return []
        if air and not ring.bulges:
            return self._by_face(ring, self._slants(ring, starts, reach))
        n, least = len(ring.middles), min(starts.values())
        far = math.sqrt(max((reach - least) ** 2 - self.thick ** 2, 0.0))   # along the wall
        ends: set[int] = set()
        for step in (1, -1):   # both ways from every start, the foremost first: the others stop where it has been
            seen: set[int] = set()
            for k in sorted(starts, reverse=step > 0):
                i = k
                while i not in seen and self._between(ring, k, i) < far:
                    seen.add(i)
                    i = (i + step) % n
            ends |= seen
        found: dict[int, float] = {}
        keys = sorted(starts)
        places = [ring.middles[k][0] for k in keys]
        entries = [(starts[k], *ring.middles[k]) for k in keys]
        thick, hypot = self.thick, math.hypot   # as locals: the loop below is asked of millions of pairs
        for i in ends:
            here, half = ring.middles[i]
            k = keys[min(bisect_left(keys, i), len(keys) - 1)]   # a near one: few of the others can be better
            best = min(reach, starts[k] + hypot(thick, self._between(ring, k, i)))
            wide = math.sqrt(max((best - least) ** 2 - thick ** 2, 0.0)) + 2 * STEP   # farther off is no better
            for at in (here - ring.long, here, here + ring.long):   # the wall is closed
                low, high = bisect_left(places, at - wide), bisect_left(places, at + wide)
                best = min([best, *(start + hypot(thick, apart if apart > 0 else 0.0)   # _between(), written out
                                   for start, place, other in entries[low:high]
                                   for apart in (abs(at - place) - half - other,))])
            if best < reach:
                found[i] = best
        return self._by_face(ring, found)

    def _slants(self, ring: _Ring, starts: dict[int, float], reach: float) -> dict[int, float]:
        """Return {piece: way to it, straight across the opening} for the pieces less than reach (mm) away."""
        best_first = sorted((start, *ring.spots[k], ring.middles[k][1]) for k, start in starts.items())
        far = math.sqrt(max((reach - best_first[0][0]) ** 2 - self.thick ** 2, 0.0)) + STEP
        x0, y0, x1, y1 = (pick(at[axis] for at in best_first) + side * far
                          for pick, side in ((min, -1), (max, 1)) for axis in (1, 2))
        found: dict[int, float] = {}
        keys = sorted(starts)
        for i, (x, y) in enumerate(ring.spots):
            if not (x0 < x < x1 and y0 < y < y1):
                continue
            half = ring.middles[i][1]
            k = keys[min(bisect_left(keys, i), len(keys) - 1)]   # a near one: few of the others can be better
            apart = max(math.dist((x, y), ring.spots[k]) - half - ring.middles[k][1], 0.0)
            best = min(reach, starts[k] + math.hypot(self.thick, apart))
            for start, xk, yk, half_k in best_first:
                if start + self.thick >= best:
                    break
                if abs(x - xk) - STEP > (room := best - start) or abs(y - yk) - STEP > room:
                    continue
                apart = max(math.hypot(x - xk, y - yk) - half - half_k, 0.0)
                best = min(best, start + math.hypot(self.thick, apart))
            if best < reach:
                found[i] = best
        return found

    @staticmethod
    def _between(ring: _Ring, i: int, k: int) -> float:
        """Return the least distance along a wall between two of its pieces."""
        (a, half_a), (b, half_b) = ring.middles[i], ring.middles[k]
        apart = abs(a - b)
        return max(min(apart, ring.long - apart) - half_a - half_b, 0.0)

    @staticmethod
    def _starts(ring: _Ring, shape: Shape, room: float, many: Outline | None) -> dict[int, float]:
        """Return the pieces of a wall less than room (mm) from a shape on the board's surface: piece -> distance.

        many: the same shape sorted for quick answers, when it is a polygon with many sides.
        """
        out: dict[int, float] = {}
        if room <= 0:
            return out
        x0, y0, x1, y1 = bbox(shape)
        cx, cy, size = (x0 + x1) / 2, (y0 + y1) / 2, math.hypot(x1 - x0, y1 - y0) / 2 + room
        for face in ring.faces:
            at = face.along(cx, cy)
            if abs(face.side(cx, cy)) >= size or at <= -size or at >= face.long + size:
                continue
            near = face.clip(shape)
            if near is None:
                continue
            step = face.long / face.pieces
            for k in range(max(0, int((at - size) / step)), min(face.pieces, int((at + size) / step) + 1)):
                mid = (k + 0.5) * step
                x, y = face.x + face.ux * mid, face.y + face.uy * mid
                d = (many.distance(x, y) if many else distance(near, x, y)) - step / 2
                if d < room:
                    out[face.first + k] = max(d, 0.0)
        return out

    @staticmethod
    def _by_face(ring: _Ring, found: dict[int, float]) -> Behind:
        """Return pieces of a wall (piece -> distance behind it) sorted by face."""
        out: Behind = []
        for face in ring.faces:
            step = face.long / face.pieces
            at = [(k, found[face.first + k]) for k in range(face.pieces) if face.first + k in found]
            if at:
                out.append((face, [Piece(Capsule(face.x + face.ux * k * step, face.y + face.uy * k * step,
                                                 face.x + face.ux * (k + 1) * step, face.y + face.uy * (k + 1) * step,
                                                 0.0), d) for k, d in at]))
        return out
