"""Areas made of polygons with holes, and the geometry done with them, without KiCad: the twin of kicad/shapes.py.

Joining, cutting and growing are done by pyclipper (Clipper, which KiCad uses in a newer version); distances by
own_areas.c, or by the same sums in Python where there is no C compiler. Coordinates are whole nanometres. An area
has the methods and the answers of its twin: change the two together (test_own_areas.py).

What Clipper refuses stops the run, unless it is a line without any area: copper must never be left out quietly.
"""
from __future__ import annotations

import ctypes
import functools
import itertools
import math
from array import array
from collections.abc import Iterable, Iterator, Sequence
from itertools import pairwise
from pathlib import Path

import pyclipper

from creepaware._internal import sigsearch
from creepaware._internal.slots import simpler

FINE = 2000   # nm, how far a polygon may stray from a round shape, unless told otherwise
SPIKE = 10.0  # a pointed corner sticks out at most this many times the growth, as in KiCad; a sharper one is cut flat
LAST_STEP = 2.25   # Clipper rounds the number of steps round a corner: the last is up to 1.5 long, 1.5^2 as far off
FAR = 10**9   # nm: up to here whole numbers of 64 bits hold every product in own_areas.c; beyond, Python counts
TOO_FAR = 2**40  # nm: no board reaches there; from 2**62 on Clipper would end the whole program
SOURCE = Path(__file__).with_suffix(".c")
Bounds = tuple[int, int, int, int]     # left, top, right, bottom
Ring = list[tuple[int, int]]          # the corners of a closed line


@functools.cache
def _library() -> ctypes.CDLL | None:
    """Return own_areas.c compiled, or None where that can't be had (sigsearch.compiled())."""
    path, _why = sigsearch.compiled(SOURCE)
    return bind(path) if path else None


def bind(path: Path) -> ctypes.CDLL:
    """Return the library at path with its functions typed."""
    lib = ctypes.CDLL(str(path))
    lib.area_away.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                              *[ctypes.c_int64] * 2]
    lib.area_away.restype = ctypes.c_double
    lib.area_crossed.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, *[ctypes.c_int64] * 4]
    lib.area_crossed.restype = ctypes.c_int32
    return lib


class _Flat:
    """The corners of an area one after another, for own_areas.c."""

    def __init__(self, parts: Sequence[Sequence[Ring]]) -> None:
        """Lay out the corners (x, y), where each ring ends, and the piece it belongs to."""
        self.at = array("q", (v for rings in parts for ring in rings for place in ring for v in place))
        self.ends = array("q", itertools.accumulate(len(ring) for rings in parts for ring in rings))
        self.piece = array("q", (n for n, rings in enumerate(parts) for _ring in rings))
        self.small = all(-FAR <= v <= FAR for v in self.at)


class Area:
    """Any number of separate pieces, each with holes or without. It is true when there is any."""

    def __init__(self, parts: Iterable[list[Ring]] = ()) -> None:
        """Take the corners of every piece: its outline, then its holes. Nobody changes them afterwards."""
        self.parts = list(parts)

    def __bool__(self) -> bool:
        """Return True if there is any piece."""
        return bool(self.parts)

    # what it is

    @property
    def rings(self) -> Iterator[Ring]:
        """Return the corners of every outline and hole."""
        return itertools.chain.from_iterable(self.parts)

    @property
    def corners(self) -> int:
        """Return how many corners there are, which is what makes an area slow to work with."""
        return sum(map(len, self.rings))

    @functools.cached_property
    def box(self) -> Bounds:
        """Return the box round all of it (all 0 for nothing)."""
        outlines = [place for rings in self.parts for place in rings[0]]
        if not outlines:
            return 0, 0, 0, 0
        xs, ys = [x for x, _y in outlines], [y for _x, y in outlines]
        return min(xs), min(ys), max(xs), max(ys)

    @property
    def middle(self) -> tuple[int, int]:
        """Return the middle of that box."""
        x0, y0, x1, y1 = self.box
        return x0 + (x1 - x0) // 2, y0 + (y1 - y0) // 2

    @property
    def size(self) -> float:
        """Return how large it is, without its holes (nm2)."""
        return sum(abs(_twice(outline)) - sum(abs(_twice(hole)) for hole in holes)
                   for outline, *holes in self.parts) / 2

    def outline_sizes(self) -> list[float]:
        """Return how large each piece is with its holes filled (nm2)."""
        return [abs(_twice(rings[0])) / 2 for rings in self.parts]

    def pieces(self) -> list[Area]:
        """Return the separate pieces, each with its holes: other copper may stand in one."""
        return [Area([rings]) for rings in self.parts]

    # measuring

    @functools.cached_property
    def _flat(self) -> _Flat:
        return _Flat(self.parts)

    def _in_c(self, *places: int) -> ctypes.CDLL | None:
        """Return the C library if it can judge these coordinates together with this area's."""
        return _library() if self._flat.small and all(-FAR <= v <= FAR for v in places) else None

    def holds(self, x: float, y: float) -> bool:
        """Return True if a place lies inside."""
        return self.distance(x, y) == 0

    def distance(self, x: float, y: float) -> float:
        """Return how far a place is away, 0 inside."""
        at = round(x), round(y)
        if (lib := self._in_c(*at)) is None:
            return away(self.parts, *at)
        flat = self._flat
        return float(lib.area_away(_start(flat.at), _start(flat.ends), _start(flat.piece), len(flat.ends), *at))

    def reaches(self, x: float, y: float, within: int) -> bool:
        """Return True if a place lies inside, or nearer than within."""
        return self.distance(x, y) <= within

    def crossed(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        """Return True if a straight line comes upon any of it."""
        ends = round(x1), round(y1), round(x2), round(y2)
        if self.holds(*ends[:2]):   # it may lie inside from end to end
            return True
        if (lib := self._in_c(*ends)) is None:
            return crossed(self.parts, *ends)
        flat = self._flat
        return bool(lib.area_crossed(_start(flat.at), _start(flat.ends), len(flat.ends), *ends))

    def may_meet(self, other: Area, within: int) -> bool:
        """Return False if the boxes round both show that they are further apart than within, or one is nothing."""
        a, b = self.box, other.box
        return bool(self and other and a[0] - within <= b[2] and b[0] <= a[2] + within
                    and a[1] - within <= b[3] and b[1] <= a[3] + within)

    # new areas

    @functools.cached_property
    def _paths(self) -> list[Ring]:
        """Return the rings that enclose anything, outlines one way round and holes the other: then windings add up."""
        if max(map(abs, self.box)) > TOO_FAR:
            raise ValueError("a place more than a kilometre away")
        out = []
        for rings in self.parts:
            for number, ring in enumerate(rings):
                if not _flat_line(ring):
                    out.append(ring if (_twice(ring) > 0) == (number == 0) else ring[::-1])
        return out

    def _overlaid(self, how: int, others: Iterable[Area] = ()) -> Area:
        """Return this and others put together by Clipper, pieces that overlap made one."""
        clipper, clips = pyclipper.Pyclipper(), [path for other in others for path in other._paths]
        for paths, role in ((self._paths, pyclipper.PT_SUBJECT), (clips, pyclipper.PT_CLIP)):
            for path in paths:
                clipper.AddPath(path, role, True)
        if not self._paths and not clips:   # Clipper takes that for a mistake
            return Area()
        return _from_tree(clipper.Execute2(how, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO))

    def joined(self, *others: Area) -> Area:
        """Return all that is in this or any of the others."""
        return self._overlaid(pyclipper.CT_UNION, others)

    def common(self, other: Area) -> Area:
        """Return what is in both."""
        return self._overlaid(pyclipper.CT_INTERSECTION, (other,))

    def less(self, other: Area) -> Area:
        """Return what of this is not in the other."""
        return self._overlaid(pyclipper.CT_DIFFERENCE, (other,))

    def grown(self, by: int, error: int = FINE, sharp: bool = False) -> Area:
        """Return it larger by so much on every side; slow for a big pour. sharp: with pointed corners, not round."""
        whole = self.merged()
        if not whole or not by:
            return whole
        offset = pyclipper.PyclipperOffset(SPIKE, error / LAST_STEP)
        for path in whole._paths:
            offset.AddPath(path, pyclipper.JT_MITER if sharp else pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
        return _from_tree(offset.Execute2(by))

    def shrunk(self, by: int, error: int = FINE, sharp: bool = False) -> Area:
        """Return it smaller by so much on every side."""
        return self.grown(-by, error, sharp)

    def merged(self) -> Area:
        """Return it with pieces that overlap made one."""
        return self._overlaid(pyclipper.CT_UNION)

    def unbroken(self) -> Area:
        """Return it without holes: each becomes part of the outline, by a cut as thin as nothing."""
        return Area([_cut_open(rings)] for rings in self.parts)

    def plainer(self, by: int) -> Area:
        """Return it with fewer corners, its edge moved by no more than that."""
        return Area([[(round(x), round(y)) for x, y in simpler(ring, by)] for ring in rings] for rings in self.parts)


def polygon(corners: Iterable[tuple[int, int]]) -> Area:
    """Return the area inside a line through these corners."""
    return piece_of([list(corners)])


def rectangle(x0: int, y0: int, x1: int, y1: int) -> Area:
    """Return a box as an area."""
    return polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1)))


def piece_of(rings: Sequence[Ring]) -> Area:
    """Return one piece from its outline and its holes."""
    return Area([[list(ring) for ring in rings]])


def side_by_side(areas: Iterable[Area]) -> Area:
    """Return the pieces of several areas as one, as they are: those that overlap stay apart until merged()."""
    return Area(rings for area in areas for rings in area.parts)


# ---------------------------------------------------------------- twins of own_areas.c

def away(parts: Sequence[Sequence[Ring]], x: int, y: int) -> float:
    """Return how far a place is from the nearest piece, 0 inside one; twin of area_away in own_areas.c."""
    best = math.inf
    for rings in parts:
        inside = False
        for ring in rings:
            for (ax, ay), (bx, by) in pairwise((*ring[-1:], *ring)):
                if (ay > y) != (by > y) and ((x - ax) * (by - ay) < (bx - ax) * (y - ay)) == (by > ay):
                    inside = not inside
                best = min(best, _squared(float(bx - ax), float(by - ay), float(x - ax), float(y - ay)))
        if inside:
            return 0.0
    return math.sqrt(best)


def _squared(dx: float, dy: float, px: float, py: float) -> float:
    """Return the squared distance from a point to a line from (0, 0) to (dx, dy)."""
    length = dx * dx + dy * dy
    along = (px * dx + py * dy) / length if length > 0 else 0.0
    along = min(max(along, 0.0), 1.0)
    px, py = px - along * dx, py - along * dy
    return px * px + py * py


def crossed(parts: Sequence[Sequence[Ring]], x1: int, y1: int, x2: int, y2: int) -> bool:
    """Return True if a line meets the edge of a piece, if only at a point; twin of area_crossed in own_areas.c."""
    def turn(ax: int, ay: int, bx: int, by: int, cx: int, cy: int) -> int:
        way = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        return (way > 0) - (way < 0)

    for ring in itertools.chain.from_iterable(parts):
        for (ax, ay), (bx, by) in pairwise((*ring[-1:], *ring)):
            if (max(ax, bx) >= min(x1, x2) and max(x1, x2) >= min(ax, bx)
                    and max(ay, by) >= min(y1, y2) and max(y1, y2) >= min(ay, by)
                    and turn(x1, y1, x2, y2, ax, ay) * turn(x1, y1, x2, y2, bx, by) <= 0
                    and turn(ax, ay, bx, by, x1, y1) * turn(ax, ay, bx, by, x2, y2) <= 0):
                return True
    return False


# ---------------------------------------------------------------- helpers

def _start(numbers: array[int]) -> int:
    """Return where an array starts; its owner must outlive the call."""
    return numbers.buffer_info()[0]


def _twice(ring: Ring) -> int:
    """Return twice the area inside a ring, above 0 or below by the way it goes round."""
    return sum(ax * by - bx * ay for (ax, ay), (bx, by) in pairwise((*ring[-1:], *ring)))


def _flat_line(ring: Ring) -> bool:
    """Return True if all corners lie on one line. Twice the area doesn't tell: the halves of an 8 cancel out."""
    (ax, ay), *rest = ring or [(0, 0)]
    bx, by = max(rest, key=lambda at: abs(at[0] - ax) + abs(at[1] - ay), default=(ax, ay))
    return all((bx - ax) * (y - ay) == (by - ay) * (x - ax) for x, y in rest)


def _from_tree(top: pyclipper.PyPolyNode) -> Area:
    """Return Clipper's tree as an area: outlines hold holes, and those hold further outlines."""
    parts, todo = [], list(top.Childs)
    while todo:
        outline = todo.pop()
        parts.append([[(x, y) for x, y in node.Contour] for node in (outline, *outline.Childs)])
        todo += [inner for hole in outline.Childs for inner in hole.Childs]
    return Area(parts)


def _cut_open(rings: Sequence[Ring]) -> Ring:
    """Return an outline with its holes as one line: from the leftmost corner of each hole a cut goes left to the rest.

    The leftmost hole comes first, so that a cut never has to pass one that isn't joined yet.
    """
    line = list(rings[0])
    for hole in sorted((hole for hole in rings[1:] if hole), key=min):
        first = hole.index(min(hole))
        x, y = hole[first]
        hits = [(round(ax + (bx - ax) * (y - ay) / (by - ay)), k)
                for k, ((ax, ay), (bx, by)) in enumerate(pairwise((*line, line[0])), 1)
                if ay != by and min(ay, by) <= y <= max(ay, by)]
        at, k = max((hit for hit in hits if hit[0] <= x), default=(None, 0))
        if at is None:
            raise ValueError("a hole outside its outline")
        line[k:k] = [(at, y), *hole[first:], *hole[:first], (x, y), (at, y)]
    return line
