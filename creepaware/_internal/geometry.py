"""Shapes on the board and the distances between them, in mm (standard library only).

A piece of copper is a Circle (a via), a Capsule (a track, an oval pad) or a Polygon (any other pad, a filled zone).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise

Pt = tuple[float, float]
Edge = tuple[float, float, float, float]     # a straight piece: x1, y1, x2, y2
Box = tuple[float, float, float, float]      # x0, y0, x1, y1


def nm(length: float) -> int:
    """Return a length in mm as KiCad keeps it: whole nanometres, the rest cut off."""
    return int(float(length) * 1e6)


def mm(length: float) -> float:
    """Return a length of KiCad's (nm) in mm."""
    return length / 1e6


@dataclass(frozen=True, slots=True)
class Circle:
    """A filled circle."""

    x: float
    y: float
    r: float


@dataclass(frozen=True, slots=True)
class Capsule:
    """A segment with round ends of half-width r (a track, an oval pad); r = 0 is a bare segment."""

    x1: float
    y1: float
    x2: float
    y2: float
    r: float


@dataclass(frozen=True, slots=True)
class Polygon:
    """A filled simple polygon (points in order, not closed)."""

    pts: tuple[Pt, ...]


Shape = Circle | Capsule | Polygon


def bbox(shape: Shape) -> Box:
    """Return (x0, y0, x1, y1) of shape."""
    match shape:
        case Circle(x, y, r):
            return x - r, y - r, x + r, y + r
        case Capsule(x1, y1, x2, y2, r):
            return min(x1, x2) - r, min(y1, y2) - r, max(x1, x2) + r, max(y1, y2) + r
        case Polygon(pts):
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            return min(xs), min(ys), max(xs), max(ys)


def _circle(a: Pt, m: Pt, b: Pt) -> tuple[Pt, float, float, float, float] | None:
    """Return the arc from a through m to b as centre, radius, start angle, sweep and the sweep to m; None if straight.

    Angles in radians, a sweep below 0 is clockwise.
    """
    (ax, ay), (mx, my), (bx, by) = a, m, b
    d = 2 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my))
    if abs(d) < 1e-12:
        return None
    sa, sm, sb = ax * ax + ay * ay, mx * mx + my * my, bx * bx + by * by
    cx = (sa * (my - by) + sm * (by - ay) + sb * (ay - my)) / d
    cy = (sa * (bx - mx) + sm * (ax - bx) + sb * (mx - ax)) / d
    r = math.hypot(ax - cx, ay - cy)
    t0, tm, t1 = (math.atan2(y - cy, x - cx) for x, y in (a, m, b))
    sweep, first = (t1 - t0) % math.tau, (tm - t0) % math.tau
    if first > sweep:   # m is not on the counter-clockwise way from a to b: go the other way
        sweep, first = sweep - math.tau, first - math.tau
    return (cx, cy), r, t0, sweep, first


def arc_middle(a: Pt, m: Pt, b: Pt) -> Pt | None:
    """Return the point halfway along the arc from a through m to b, None if half a circle or more lies beside m."""
    if (circle := _circle(a, m, b)) is None:
        half = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        return half if math.dist(half, m) <= math.dist(a, b) / 2 else None
    (cx, cy), r, t0, sweep, first = circle
    if max(abs(first), abs(sweep - first)) >= math.pi:
        return None
    return cx + r * math.cos(t0 + sweep / 2), cy + r * math.sin(t0 + sweep / 2)


def arc_points(a: Pt, m: Pt, b: Pt, step: float) -> list[Pt]:
    """Return points along the circular arc from a through m to b, no more than step (mm) apart, ends included.

    Three points in a line (or two equal) give the straight run a-m-b: KiCad stores such arcs too.
    """
    if (circle := _circle(a, m, b)) is None:
        return [a, m, b]
    (cx, cy), r, t0, sweep, _first = circle
    n = max(2, math.ceil(abs(sweep) * r / max(step, 1e-3)))
    return [a, *((cx + r * math.cos(t0 + sweep * k / n), cy + r * math.sin(t0 + sweep * k / n))
                 for k in range(1, n)), b]


def seg_point(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """Return the distance from point (px, py) to segment (x1, y1)-(x2, y2)."""
    dx, dy = x2 - x1, y2 - y1
    n = dx * dx + dy * dy
    t = 0.0 if n == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / n))
    return math.hypot(px - x1 - t * dx, py - y1 - t * dy)


def _crosses(px: float, py: float, a: Pt, b: Pt) -> bool:
    """Return whether the ray from (px, py) towards +x crosses the side a-b."""
    (x1, y1), (x2, y2) = a, b
    return (y1 > py) != (y2 > py) and px < x1 + (py - y1) * (x2 - x1) / (y2 - y1)


def _inside(px: float, py: float, pts: tuple[Pt, ...]) -> bool:
    """Return whether (px, py) is inside polygon pts (even-odd rule)."""
    return sum(_crosses(px, py, a, b) for a, b in pairwise((*pts, pts[0]))) % 2 == 1


def distance(shape: Shape, px: float, py: float) -> float:
    """Return the distance from a point to shape's edge, negative or zero inside it."""
    match shape:
        case Circle(x, y, r):
            return math.hypot(px - x, py - y) - r
        case Capsule(x1, y1, x2, y2, r):
            return seg_point(px, py, x1, y1, x2, y2) - r
        case Polygon(pts):
            d = min(seg_point(px, py, *a, *b) for a, b in pairwise((*pts, pts[0])))
            return -d if _inside(px, py, pts) else d


class Outline:
    """A polygon with many sides, sorted into squares: distance() from points near it without asking every side."""

    def __init__(self, shape: Polygon, most: float) -> None:
        """Take a polygon and the largest distance (mm) that matters."""
        self._size = size = max(most, 0.5)
        self._near: dict[tuple[int, int], list[Edge]] = {}   # square -> the sides less than most from a point in it
        self._rows: dict[int, list[Pt]] = {}   # strip across -> the corners of the sides in it, two by two
        for a, b in pairwise((*shape.pts, shape.pts[0])):
            low, high = sorted((a[1], b[1]))
            for row in range(math.floor(low / size), math.floor(high / size) + 1):
                self._rows.setdefault(row, []).extend((a, b))
            left, right = sorted((a[0], b[0]))
            for row in range(math.floor((low - most) / size), math.floor((high + most) / size) + 1):
                for column in range(math.floor((left - most) / size), math.floor((right + most) / size) + 1):
                    self._near.setdefault((column, row), []).append((*a, *b))

    def distance(self, px: float, py: float) -> float:
        """Return the distance from a point to the polygon, as for any shape; most or more may come out as infinite."""
        column, row = math.floor(px / self._size), math.floor(py / self._size)
        d = min((seg_point(px, py, *side) for side in self._near.get((column, row), ())), default=math.inf)
        corners = iter(self._rows.get(row, ()))
        inside = sum(_crosses(px, py, a, b) for a, b in zip(corners, corners, strict=True)) % 2
        return -d if inside else d


def _seg_seg(a: Box, b: Box) -> float:
    """Return the distance between two segments (0 if they cross)."""
    (ax1, ay1, ax2, ay2), (bx1, by1, bx2, by2) = a, b

    def orient(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> float:
        """Return twice the signed area of triangle p, q, r (> 0: r left of p->q)."""
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)

    d1, d2 = orient(ax1, ay1, ax2, ay2, bx1, by1), orient(ax1, ay1, ax2, ay2, bx2, by2)
    d3, d4 = orient(bx1, by1, bx2, by2, ax1, ay1), orient(bx1, by1, bx2, by2, ax2, ay2)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and 0 not in (d1, d2, d3, d4):
        return 0.0
    return min(seg_point(bx1, by1, *a), seg_point(bx2, by2, *a), seg_point(ax1, ay1, *b), seg_point(ax2, ay2, *b))


def core(shape: Shape) -> tuple[list[Edge], float]:
    """Return a shape as slots.py takes it: its sides, or its middle line and the half width round that."""
    match shape:
        case Circle(x, y, r):
            return [(x, y, x, y)], r
        case Capsule(x1, y1, x2, y2, r):
            return [(x1, y1, x2, y2)], r
        case Polygon(pts):
            return [(*a, *b) for a, b in pairwise((*pts, pts[0]))], 0.0


def capsule_gap(track: Capsule, shape: Shape) -> float:
    """Return the gap between a capsule's copper and shape's (negative when they overlap)."""
    seg = (track.x1, track.y1, track.x2, track.y2)
    match shape:
        case Circle(x, y, r):
            return seg_point(x, y, *seg) - r - track.r
        case Capsule(x1, y1, x2, y2, r):
            return _seg_seg(seg, (x1, y1, x2, y2)) - r - track.r
        case Polygon(pts):
            if _inside(track.x1, track.y1, pts):
                return -track.r
            return min(_seg_seg(seg, (*a, *b)) for a, b in pairwise((*pts, pts[0]))) - track.r


def ends_of(shape: Shape) -> list[Pt]:
    """Return the ends of a track, or the middle of a via."""
    match shape:
        case Capsule(x1, y1, x2, y2):
            return [(x1, y1), (x2, y2)]
        case Circle(x, y):
            return [(x, y)]
        case _:
            return []


def on_line(shape: Shape, x: float, y: float) -> Pt:
    """Return the point nearest to (x, y) on the middle line of a track, or a via's middle."""
    (x1, y1), *rest = ends_of(shape) or [(x, y)]
    if not rest:
        return x1, y1
    ((x2, y2),) = rest
    long2 = (x2 - x1) ** 2 + (y2 - y1) ** 2
    t = min(max(((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / long2, 0.0), 1.0) if long2 else 0.0
    return x1 + t * (x2 - x1), y1 + t * (y2 - y1)
