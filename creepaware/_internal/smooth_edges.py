"""Replace the stairs of an outline made of grid cells with straight lines that only cut copper away.

A pour planned on a grid has stairs wherever its edge is slanted or curved. smooth() drops corners that stick out by
no more than `cut`, so the edge runs along the inner corners of the stairs. A corner that points inwards always stays:
the new shape lies wholly inside the old one, and no distance to other copper can get smaller. A narrow place keeps its
stairs: a cut needs `keep` of copper behind it. Coordinates are whole numbers (KiCad's nanometres), so every test of a
side is exact. No board and no KiCad in here.
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict
from collections.abc import Iterator, Sequence

Point = tuple[int, int]
Ring = list[Point]
Circle = tuple[Point, int]   # centre, radius


def cross(a: Point, b: Point, c: Point) -> int:
    """Return twice the signed area of the triangle a, b, c: positive for a left turn at b."""
    return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])


def corners(ring: Sequence[Point]) -> Ring:
    """Return the ring without repeated points and points in the middle of a straight side."""
    out: Ring = []
    for p in ring:
        if out and out[-1] == p:
            continue
        while len(out) > 1 and cross(out[-2], out[-1], p) == 0:
            out.pop()
        out.append(p)
    while len(out) > 2 and (out[0] == out[-1] or cross(out[-2], out[-1], out[0]) == 0):
        out.pop()
    while len(out) > 2 and cross(out[-1], out[0], out[1]) == 0:
        out.pop(0)
    return out


def _anchored(ring: Ring, reach: int) -> Iterator[tuple[Point, bool]]:
    """Yield (point, fixed): the corners, and on a long side a fixed point `reach` from either end.

    Without them one step in a long straight side would tilt the whole side.
    """
    for a, b in zip(ring, ring[1:] + ring[:1], strict=True):
        yield a, False
        length = math.dist(a, b)
        if length > 2 * reach:
            for t in (reach / length, 1 - reach / length):
                yield (round(a[0] + (b[0] - a[0]) * t), round(a[1] + (b[1] - a[1]) * t)), True


def _meets(x: float, y: float, nx: float, ny: float, a: Point, b: Point) -> bool:
    """Return whether the probe from (x, y) along (nx, ny) meets the side a-b, its first hundredth left out.

    The probe may start on the old outline itself, where a new side touches the inner corners.
    """
    dx, dy = b[0] - a[0], b[1] - a[1]
    turn = nx * dy - ny * dx
    if turn == 0:
        return False
    ax, ay = a[0] - x, a[1] - y
    return 0.01 < (ax * dy - ay * dx) / turn <= 1 and 0 <= (ax * ny - ay * nx) / turn <= 1


def _apart(p: Point, a: Point, c: Point) -> float:
    """Return the distance from p to the side a-c."""
    dx, dy = c[0] - a[0], c[1] - a[1]
    t = min(1.0, max(0.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


class _Outline:
    """The rings as linked points that corners are taken out of."""

    def __init__(self, rings: Sequence[Ring], cut: int, reach: int, keep: int, whole: Sequence[Circle]) -> None:
        self.cut, self.reach = cut, reach
        self.behind = keep + cut                # the far side may be cut as well
        self.at: list[Point] = []
        self.fixed: list[bool] = []
        self.before: list[int] = []
        self.after: list[int] = []
        self.sign: list[int] = []               # of a turn at a corner that sticks out
        self.gone: dict[int, list[Point]] = {}  # corners dropped between a point and the next one
        self.live: list[bool] = []
        self.first: list[tuple[int, int]] = []  # each ring's points: from, to
        for number, ring in enumerate(rings):
            start = len(self.at)
            for p, fixed in _anchored(ring, reach):
                self.at.append(p)
                self.fixed.append(fixed)
            n = len(self.at) - start
            self.before += [start + (k - 1) % n for k in range(n)]
            self.after += [start + (k + 1) % n for k in range(n)]
            area = sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(ring, ring[1:] + ring[:1], strict=True))
            self.sign += [(1 if area > 0 else -1) * (-1 if number else 1)] * n   # round a hole the copper is outside
            self.live += [True] * n
            self.first.append((start, start + n))
        self.near: dict[Point, list[int]] = defaultdict(list)
        for k, p in enumerate(self.at):
            self.near[p[0] // reach, p[1] // reach].append(k)
        self.sides: dict[Point, list[tuple[Point, Point]]] = defaultdict(list)   # of the outline before any cut
        for ring in rings:
            for a, b in zip(ring, ring[1:] + ring[:1], strict=True):
                for box in self.boxes(a, b):
                    self.sides[box].append((a, b))

        self.whole: dict[Point, list[Circle]] = defaultdict(list)
        for (x, y), r in whole:
            for box in self.boxes((x - r, y - r), (x + r, y + r)):
                self.whole[box].append(((x, y), r))

    def boxes(self, *points: tuple[float, float]) -> Iterator[Point]:
        """Yield the squares, `reach` wide, that the box round these points touches."""
        (x0, x1), (y0, y1) = ((int(min(v) // self.reach), int(max(v) // self.reach)) for v in zip(*points, strict=True))
        for i in range(x0, x1 + 1):
            for j in range(y0, y1 + 1):
                yield i, j

    def depth(self, k: int) -> float | None:
        """Return how deep dropping corner k would cut, or None when it has to stay."""
        a, b, c = self.at[self.before[k]], self.at[k], self.at[self.after[k]]
        turn = cross(a, b, c) * self.sign[k]
        if not self.live[k] or self.fixed[k] or turn <= 0 or a == c:
            return None
        length = math.dist(a, c)
        lost = [b, *self.gone.get(self.before[k], ()), *self.gone.get(k, ())]
        deep = max(abs(cross(a, p, c)) for p in lost) / length
        stays = (deep > self.cut or self.occupied(k, a, b, c) or self.narrow(a, c, self.sign[k])
                 or any(_apart(p, a, c) < r for box in self.boxes(a, c) for p, r in self.whole.get(box, ())))
        return None if stays else deep

    def occupied(self, k: int, a: Point, b: Point, c: Point) -> bool:
        """Return whether another point lies in the triangle that dropping corner k takes away."""
        s = self.sign[k]
        skip = {k, self.before[k], self.after[k]}
        for box in self.boxes(a, b, c):
            for m in self.near.get(box, ()):
                p = self.at[m]
                if (self.live[m] and m not in skip and cross(a, b, p) * s >= 0 and cross(b, c, p) * s >= 0
                        and cross(c, a, p) * s >= 0):
                    return True
        return False

    def narrow(self, a: Point, c: Point, sign: int) -> bool:
        """Return whether the copper behind a new side from a to c is too narrow somewhere, probed every `cut`."""
        length = math.dist(a, c)
        ux, uy = (c[0] - a[0]) / length, (c[1] - a[1]) / length
        nx, ny = -uy * sign * self.behind, ux * sign * self.behind   # into the copper
        steps = math.ceil(length / self.cut) + 1
        for n in range(1, steps):
            x, y = a[0] + ux * length * n / steps, a[1] + uy * length * n / steps
            for box in self.boxes((x, y), (x + nx, y + ny)):
                if any(_meets(x, y, nx, ny, p, q) for p, q in self.sides.get(box, ())):
                    return True
        return False

    def drop(self, k: int) -> tuple[int, int]:
        """Take corner k out; return its neighbours."""
        a, c = self.before[k], self.after[k]
        self.gone[a] = [*self.gone.get(a, ()), self.at[k], *self.gone.pop(k, ())]
        self.after[a], self.before[c], self.live[k] = c, a, False
        return a, c

    def rings(self) -> list[Ring]:
        """Return what is left of every ring."""
        return [corners([self.at[k] for k in range(*span) if self.live[k]]) for span in self.first]


def smooth(rings: Sequence[Sequence[Point]], cut: int, reach: int, keep: int,
           whole: Sequence[Circle] = ()) -> list[Ring]:
    """Return an outline (the outer ring, then its holes) with its stairs cut off, the shallowest corners first.

    cut: the deepest a corner may be cut off, about one grid cell. reach: how far along a straight side a cut may
    run. keep: the width of copper a cut leaves behind it at least; what is narrower stays as it is. whole: circles
    no new side may cut into, such as vias. No ring crosses itself or another afterwards, if none did before.
    """
    shape = _Outline([corners(r) for r in rings], cut, reach, keep, whole)
    queue = [(deep, k) for k in range(len(shape.at)) if (deep := shape.depth(k)) is not None]
    heapq.heapify(queue)
    while queue:
        deep, k = heapq.heappop(queue)
        if shape.depth(k) != deep:   # changed since: its neighbours put it back in the queue if it still may go
            continue
        for m in shape.drop(k):
            if (new := shape.depth(m)) is not None:
                heapq.heappush(queue, (new, m))
    return shape.rings()
