"""Measure the way along a board's surface round its slots, for the router (standard library only, mm).

Creepage is counted along the surface, so a slot between two pads makes their distance longer than the straight line.
surface.py measures that exactly, with KiCad's shapes, for the finished board. This module answers the same question for
the router, many thousand times per board, and is simpler:

- A piece of copper is its core: the straight pieces of its outline, or the middle line of a track (the caller takes the
  half width off).
- A way is a chain of straight lines that bends only at corners of slots, so the shortest one follows from the corners
  (a visibility graph, searched with Dijkstra's method).

In doubt a line counts as free. That makes a way too short, never too long: the router then keeps more distance than it
must. Slots.way() gives inf when no way shorter than the limit exists.
"""
from __future__ import annotations

import heapq
import itertools
import math
from array import array
from collections.abc import Iterable, Sequence
from itertools import pairwise

from creepaware._internal.geometry import Box, Edge, Pt

MOST_SIDES = 40   # the way round a slot isn't measured to a shape with more sides (a filled zone): too slow
ON_SIDE = 1e-6 # mm, a point this near to a slot's side lies on it
BLOCK = 1.0    # mm, places at most this far from the middle of their block are judged together, see Ways.within()
GRAZE = 1e-9   # mm2, twice the area of a triangle this small: its corner lies on the line, which then passes


def apart(ax: float, ay: float, bx: float, by: float) -> float:
    """Return the distance between two points, rounded as sigsearch.c does (math.dist may differ in the last bit)."""
    dx, dy = ax - bx, ay - by
    return math.sqrt(dx * dx + dy * dy)


def nearest(edge: Edge, x: float, y: float) -> Pt:
    """Return the point of a straight piece nearest to (x, y)."""
    x1, y1, x2, y2 = edge
    dx, dy = x2 - x1, y2 - y1
    long = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / long)) if long else 0.0
    return x1 + t * dx, y1 + t * dy


def _side(ax: float, ay: float, bx: float, by: float, x: float, y: float) -> int:
    """Return on which side of the line a-b a point lies: 1, -1, or 0 on it."""
    turn = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
    return (turn > GRAZE) - (turn < -GRAZE)


def _cross(a: Edge, b: Edge) -> bool:
    """Return True if two straight pieces cross, each in the inside of the other; touching doesn't count."""
    return (_side(*a, *b[:2]) * _side(*a, *b[2:]) < 0) and (_side(*b, *a[:2]) * _side(*b, *a[2:]) < 0)


def simpler(ring: Sequence[Pt], ease: float) -> list[Pt]:
    """Return a closed outline with fewer corners, none left out further than ease from it (Douglas-Peucker)."""
    far = max(range(len(ring)), key=lambda i: math.dist(ring[0], ring[i]))

    def between(part: Sequence[Pt]) -> list[Pt]:
        """Return the corners to keep of an open line, without its last one."""
        chord = (*part[0], *part[-1])
        off, i = max(((math.dist(p, nearest(chord, *p)), k) for k, p in enumerate(part[1:-1], 1)), default=(0.0, 0))
        return between(part[:i + 1]) + between(part[i:]) if off > ease else [part[0]]
    return between(ring[:far + 1]) + between([*ring[far:], ring[0]])


class _Slot:
    """One cut-out: its corners, sides and the box round it."""

    def __init__(self, corners: Sequence[Pt]) -> None:
        self.corners = tuple(corners)
        self.sides: list[Edge] = [(*a, *b) for a, b in pairwise((*corners, corners[0]))]
        xs, ys = [x for x, _y in corners], [y for _x, y in corners]
        self.box: Box = min(xs), min(ys), max(xs), max(ys)

    def bends(self) -> list[Pt]:
        """Return the corners a shortest way can bend at: those that point out of the slot."""
        around = (*self.corners[-1:], *self.corners, *self.corners[:1])
        turns = [_side(*a, *b, *c) for a, b, c in zip(around, around[1:], around[2:], strict=False)]
        area = sum(x1 * y2 - x2 * y1 for x1, y1, x2, y2 in self.sides)
        return [c for c, turn in zip(self.corners, turns, strict=True) if turn * area > 0]

    def holds(self, x: float, y: float) -> bool:
        """Return True if a point is in the slot (even-odd rule); a point on a side isn't: a way may run along it."""
        x0, y0, x1, y1 = self.box
        if not (x0 < x < x1 and y0 < y < y1):
            return False
        for sx1, sy1, sx2, sy2 in self.sides:   # on a side? (the box of a side, grown by ON_SIDE, rules out most)
            if (min(sx1, sx2) - ON_SIDE < x < max(sx1, sx2) + ON_SIDE
                    and min(sy1, sy2) - ON_SIDE < y < max(sy1, sy2) + ON_SIDE
                    and apart(x, y, *nearest((sx1, sy1, sx2, sy2), x, y)) < ON_SIDE):
                return False
        inside = False
        for x1, y1, x2, y2 in self.sides:
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
        return inside

    def stops(self, line: Edge) -> bool:
        """Return True if a straight line goes through the slot."""
        x1, y1, x2, y2 = line
        bx0, by0, bx1, by1 = self.box
        if max(x1, x2) <= bx0 or min(x1, x2) >= bx1 or max(y1, y2) <= by0 or min(y1, y2) >= by1:
            return False
        dx, dy = x2 - x1, y2 - y1
        turns = [dx * (y - y1) - dy * (x - x1) for x, y in self.corners]
        if min(turns) >= -GRAZE or max(turns) <= GRAZE:
            return False   # the whole slot lies on one side of the line
        after = (*turns[1:], turns[0])
        if any(((a > GRAZE and b < -GRAZE) or (a < -GRAZE and b > GRAZE)) and _cross(line, side)
               for a, b, side in zip(turns, after, self.sides, strict=True)):
            return True
        # corner to corner through the inside crosses no side: its middle tells
        return self.holds((x1 + x2) / 2, (y1 + y2) / 2)


class Slots:
    """The cut-outs of a board that lengthen a way."""

    def __init__(self, shapes: Iterable[Sequence[Pt]] = ()) -> None:
        """Take each cut-out as its corners in order (mm); the caller leaves out what is too narrow to count."""
        self._take([_Slot(corners) for corners in shapes])

    def _take(self, slots: list[_Slot]) -> None:
        """Set the cut-outs and what follows from them."""
        self._slots = slots
        self._parts: dict[tuple[int, ...], Slots] = {}   # the cut-outs near some copper, see start()
        self.corners = [c for slot in self._slots for c in slot.bends()]
        self._flat: tuple[array[float], array[float], array[int]] | None = None   # see flat()
        self._legs: dict[tuple[int, int], bool] = {}   # which corners see each other, filled in when asked

    def flat(self) -> tuple[array[float], array[float], array[int]]:
        """Return the cut-outs for sigsearch.c: all corners (x, y), all boxes, and where the corners of each begin."""
        if self._flat is None:
            first = array("i", itertools.accumulate((len(s.corners) for s in self._slots), initial=0))
            self._flat = (array("d", (v for s in self._slots for c in s.corners for v in c)),
                          array("d", (v for s in self._slots for v in s.box)), first)
        return self._flat

    def __bool__(self) -> bool:
        """Return True if there is any cut-out."""
        return bool(self._slots)

    def near(self, box: Box, reach: float) -> tuple[int, ...]:
        """Return which cut-outs lie within reach of a box; none: the straight distance is the way there."""
        x0, y0, x1, y1 = box
        return tuple(i for i, (bx0, by0, bx1, by1) in enumerate(slot.box for slot in self._slots)
                     if bx0 < x1 + reach and bx1 > x0 - reach and by0 < y1 + reach and by1 > y0 - reach)

    def clear(self, x: float, y: float, reach: float) -> bool:
        """Return True if no part of a cut-out lies within reach of a point."""
        return not any(slot.holds(x, y) or any(apart(x, y, *nearest(side, x, y)) <= reach for side in slot.sides)
                       for slot in (self._slots[i] for i in self.near((x, y, x, y), reach)))

    def sees(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        """Return True if no cut-out lies in the straight line between two points."""
        line = x1, y1, x2, y2
        return not any(slot.stops(line) for slot in self._slots)

    def straight(self, core: Sequence[Edge], x: float, y: float, most: float) -> float:
        """Return the shortest free straight line from a core to a point, or inf when it is most or longer.

        Per edge only its nearest point counts: where that is hidden, a line to another point of the edge is no
        shorter than the way past the corner that hides it.
        """
        for far, px, py in sorted((apart(x, y, *p), *p) for p in (nearest(e, x, y) for e in core)):
            if far >= most:
                break
            if self.sees(x, y, px, py):
                return far
        return math.inf

    def start(self, core: Sequence[Edge], most: float) -> Ways:
        """Return the ways from a piece of copper (its core) to places up to most away."""
        xs, ys = [x for e in core for x in e[::2]], [y for e in core for y in e[1::2]]
        which = self.near((min(xs), min(ys), max(xs), max(ys)), most)   # further ones can't matter: leave them out
        if which not in self._parts:
            self._parts[which] = Slots()
            self._parts[which]._take([self._slots[i] for i in which])
        return Ways(self._parts[which], core, most)

    def way(self, one: Sequence[Edge], two: Sequence[Edge], most: float) -> float:
        """Return the shortest way between two cores, or inf when it is most or longer."""
        return self.start(one, most).to(two)

    def from_corners(self, first: dict[int, float], most: float) -> list[tuple[float, float, float]]:
        """Return (length, x, y) of the corners a way shorter than most reaches, nearest first.

        first: the corners seen from the start, with their distance.
        """
        heap = [(far, i) for i, far in first.items()]
        heapq.heapify(heap)
        done: dict[int, float] = {}
        while heap:
            far, i = heapq.heappop(heap)
            if i in done:
                continue
            done[i] = far
            here = self.corners[i]
            for k, there in enumerate(self.corners):
                if k not in done and (total := far + math.dist(here, there)) < most and self._leg(i, k):
                    heapq.heappush(heap, (total, k))
        return [(far, *self.corners[i]) for i, far in done.items()]   # in the order they were settled

    def _leg(self, i: int, k: int) -> bool:
        """Return whether two corners see each other."""
        key = (i, k) if i < k else (k, i)
        if key not in self._legs:
            self._legs[key] = self.sees(*self.corners[i], *self.corners[k])
        return self._legs[key]


class Ways:
    """The shortest ways from one piece of copper: worked out once to the corners, then asked for many places."""

    def __init__(self, slots: Slots, core: Sequence[Edge], most: float) -> None:
        """See Slots.start."""
        self.slots, self.core, self.most = slots, core, most
        first = {i: far for i, (x, y) in enumerate(slots.corners) if (far := slots.straight(core, x, y, most)) < most}
        self.corners = slots.from_corners(first, most)

    def shadows(self) -> list[Box]:
        """Return boxes (sides may be infinite) that hold every place a cut-out can hide from the copper.

        From a place outside all of them every straight line to the copper misses the cut-outs.
        """
        xs, ys = [x for e in self.core for x in e[::2]], [y for e in self.core for y in e[1::2]]
        return [(bx0 if max(xs) <= bx0 else -math.inf, by0 if max(ys) <= by0 else -math.inf,
                 bx1 if min(xs) >= bx1 else math.inf, by1 if min(ys) >= by1 else math.inf)
                for bx0, by0, bx1, by1 in (slot.box for slot in self.slots._slots)]

    def closer(self, x: float, y: float, reach: float) -> bool:
        """Return True if a way to the point is shorter than reach (at most the limit given at the start)."""
        if self.slots.straight(self.core, x, y, reach) < reach:
            return True
        for far, cx, cy in self.corners:
            if far >= reach:
                break
            if far + apart(x, y, cx, cy) < reach and self.slots.sees(x, y, cx, cy):
                return True
        return False

    def within(self, places: Sequence[Pt], reach: float) -> list[bool]:
        """Return for each place whether a way to it is shorter than reach, as closer(); quick for many side by side.

        Between two places that see each other the way's length differs by no more than their distance. So one look
        from the middle of a block without a cut-out settles all of it, unless the limit runs through: then it is
        split. The start's limit must be at least reach + BLOCK.
        """
        out = [False] * len(places)
        todo = [list(range(len(places)))] if places else []
        while todo:
            block = todo.pop()
            xs, ys = [places[i][0] for i in block], [places[i][1] for i in block]
            box = min(xs), min(ys), max(xs), max(ys)
            x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            off = apart(*box[:2], x, y) + GRAZE
            if len(block) == 1:
                out[block[0]] = self.closer(*places[block[0]], reach)
                continue
            if off <= BLOCK and self.slots.clear(x, y, off):
                if self.closer(x, y, reach - off):
                    for i in block:
                        out[i] = True
                    continue
                if not self.closer(x, y, reach + off):
                    continue
            along, middle = (0, x) if box[2] - box[0] >= box[3] - box[1] else (1, y)
            halves = [i for i in block if places[i][along] <= middle], [i for i in block if places[i][along] > middle]
            if all(halves):
                todo += halves
            else:   # places on top of each other
                for i in block:
                    out[i] = self.closer(*places[i], reach)
        return out

    def to(self, other: Sequence[Edge]) -> float:
        """Return the shortest way to another core, or inf when it is as long as the limit or longer."""
        if any(_cross(a, b) for a in self.core for b in other):
            return 0.0
        best = self.most
        for one, two in ((self.core, other), (other, self.core)):   # the shortest straight line ends at a corner of one
            for x, y in {p for e in two for p in (e[:2], e[2:])}:
                best = min(best, self.slots.straight(one, x, y, best))
        for far, cx, cy in self.corners:
            if far >= best:
                break
            best = min(best, far + self.slots.straight(other, cx, cy, best - far))
        return best if best < self.most else math.inf
