"""Areas made of polygons with holes, and the geometry done with them, by KiCad's own library (needs pcbnew).

Coordinates and lengths are whole nanometres, as in KiCad. An Area never changes: whatever is done to one gives a new
one. Every distance the package reports is measured with these, so its twin without KiCad (own_areas.py) must give the
same answers. Other modules get their areas from areas.py, which chooses between the two.
"""
from __future__ import annotations

import functools
import itertools
import math
from collections.abc import Iterable, Iterator, Sequence
from typing import Any

from creepaware._internal.kicad.module import pcbnew

FINE = 2000   # nm, how far a polygon may stray from a round shape, unless told otherwise
Bounds = tuple[int, int, int, int]     # left, top, right, bottom
Ring = list[tuple[int, int]]          # the corners of a closed line


class Area:
    """Any number of separate pieces, each with holes or without. It is true when there is any."""

    def __init__(self, raw: Any = None) -> None:
        """Take a pcbnew.SHAPE_POLY_SET that nobody changes afterwards; None: nothing."""
        self.raw = pcbnew.SHAPE_POLY_SET() if raw is None else raw

    def __bool__(self) -> bool:
        """Return True if there is any piece."""
        return bool(self.raw.OutlineCount())

    # what it is

    @functools.cached_property
    def parts(self) -> list[list[Ring]]:
        """Return the corners of every piece: its outline, then its holes."""
        return [[_corners(self.raw.Outline(i)), *(_corners(self.raw.Hole(i, k)) for k in range(self.raw.HoleCount(i)))]
                for i in range(self.raw.OutlineCount())]

    @property
    def rings(self) -> Iterator[Ring]:
        """Return the corners of every outline and hole."""
        return itertools.chain.from_iterable(self.parts)

    @property
    def corners(self) -> int:
        """Return how many corners there are, which is what makes an area slow to work with."""
        return int(self.raw.TotalVertices())

    @functools.cached_property
    def box(self) -> Bounds:
        """Return the box round all of it (all 0 for nothing)."""
        box = self.raw.BBox()
        return box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom()

    @property
    def middle(self) -> tuple[int, int]:
        """Return the middle of that box."""
        at = self.raw.BBox().Centre()
        return at.x, at.y

    @property
    def size(self) -> float:
        """Return how large it is, without its holes (nm2)."""
        return float(self.raw.Area())

    def outline_sizes(self) -> list[float]:
        """Return how large each piece is with its holes filled (nm2)."""
        return [abs(float(self.raw.Outline(k).Area())) for k in range(self.raw.OutlineCount())]

    def pieces(self) -> list[Area]:
        """Return the separate pieces, each with its holes: other copper may stand in one."""
        out = []
        for i in range(self.raw.OutlineCount()):
            piece = pcbnew.SHAPE_POLY_SET(self.raw.Outline(i))
            for k in range(self.raw.HoleCount(i)):
                piece.AddHole(self.raw.Hole(i, k), 0)
            out.append(Area(piece))
        return out

    # measuring

    def holds(self, x: float, y: float) -> bool:
        """Return True if a place lies inside."""
        return bool(self.raw.Contains(_at(x, y)))

    def distance(self, x: float, y: float) -> float:
        """Return how far a place is away, 0 inside."""
        return math.sqrt(self.raw.SquaredDistance(_at(x, y), False))

    def reaches(self, x: float, y: float, within: int) -> bool:
        """Return True if a place lies inside, or nearer than within."""
        return bool(self.raw.Collide(_at(x, y), within))

    def crossed(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        """Return True if a straight line comes upon any of it."""
        return bool(self.raw.Collide(pcbnew.SEG(_at(x1, y1), _at(x2, y2)), 0))

    def may_meet(self, other: Area, within: int) -> bool:
        """Return False if the boxes round both show that they are further apart than within, or one is nothing."""
        return bool(self and other and self.raw.BBox(within).Intersects(other.raw.BBox()))

    # new areas

    def joined(self, *others: Area) -> Area:
        """Return all that is in this or any of the others."""
        out = pcbnew.SHAPE_POLY_SET(self.raw)
        for other in others:
            out.BooleanAdd(other.raw)
        return Area(out)

    def common(self, other: Area) -> Area:
        """Return what is in both."""
        out = pcbnew.SHAPE_POLY_SET(self.raw)
        out.BooleanIntersection(other.raw)
        return Area(out)

    def less(self, other: Area) -> Area:
        """Return what of this is not in the other."""
        out = pcbnew.SHAPE_POLY_SET(self.raw)
        out.BooleanSubtract(other.raw)
        return Area(out)

    def grown(self, by: int, error: int = FINE, sharp: bool = False) -> Area:
        """Return it larger by so much on every side; slow for a big pour. sharp: with pointed corners, not round."""
        out = pcbnew.SHAPE_POLY_SET(self.raw)
        out.Inflate(by, _style(sharp), error)
        return Area(out)

    def shrunk(self, by: int, error: int = FINE, sharp: bool = False) -> Area:
        """Return it smaller by so much on every side."""
        out = pcbnew.SHAPE_POLY_SET(self.raw)
        out.Deflate(by, _style(sharp), error)
        return Area(out)

    def merged(self) -> Area:
        """Return it with pieces that overlap made one."""
        out = pcbnew.SHAPE_POLY_SET(self.raw)
        out.Simplify()
        return Area(out)

    def unbroken(self) -> Area:
        """Return it without holes: each becomes part of the outline, by a cut as thin as nothing."""
        out = pcbnew.SHAPE_POLY_SET(self.raw)
        out.Fracture()
        return Area(out)

    def plainer(self, by: int) -> Area:
        """Return it with fewer corners, its edge moved by no more than that."""
        out = pcbnew.SHAPE_POLY_SET(self.raw)
        out.SimplifyOutlines(by)
        return Area(out)


def polygon(corners: Iterable[tuple[int, int]]) -> Area:
    """Return the area inside a line through these corners."""
    out = pcbnew.SHAPE_POLY_SET()
    out.NewOutline()
    for x, y in corners:
        out.Append(x, y)
    return Area(out)


def rectangle(x0: int, y0: int, x1: int, y1: int) -> Area:
    """Return a box as an area."""
    return polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1)))


def piece_of(rings: Sequence[Ring]) -> Area:
    """Return one piece from its outline and its holes."""
    out = pcbnew.SHAPE_POLY_SET()
    for number, ring in enumerate(rings):
        chain = pcbnew.SHAPE_LINE_CHAIN()
        for x, y in ring:
            chain.Append(x, y)
        chain.SetClosed(True)
        if number:
            out.AddHole(chain, 0)
        else:
            out.AddOutline(chain)
    return Area(out)


def side_by_side(areas: Iterable[Area]) -> Area:
    """Return the pieces of several areas as one, as they are: those that overlap stay apart until merged()."""
    out = pcbnew.SHAPE_POLY_SET()
    for area in areas:
        out.Append(area.raw)
    return Area(out)


def _style(sharp: bool) -> Any:
    return pcbnew.CORNER_STRATEGY_ALLOW_ACUTE_CORNERS if sharp else pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS


def _at(x: float, y: float) -> Any:
    return pcbnew.VECTOR2I(round(x), round(y))


def _corners(chain: Any) -> Ring:
    """Return the corners of a pcbnew.SHAPE_LINE_CHAIN."""
    return [(p.x, p.y) for p in (chain.CPoint(k) for k in range(chain.PointCount()))]
