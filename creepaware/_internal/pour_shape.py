"""Give a planned pour its edge: true circles and straight lines instead of the grid's steps (needs pcbnew).

The grid says where copper goes (pour_plan.py); its edge is then drawn round the very shapes it keeps off, each made
wider by the distance the rules ask. Where a slot or the way over the board's edge decides, there is no such shape:
there the edge stays that of the cells, with its steps cut off (smooth_edges.py).
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Any

from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt, Shape
from creepaware._internal.pour_plan import grown, runs
from creepaware._internal.sigroute import Router
from creepaware._internal.smooth_edges import Circle as Whole
from creepaware._internal.smooth_edges import smooth

ROUND = 0.01    # mm a drawn circle may reach past the true one; every corner more makes KiCad's fill slower
SPARE = 0.002   # mm kept on top of every distance, for KiCad's rounding to whole nm
REACH = 8       # cells along a straight side that a cut-off step may run
THIN = 0.03     # mm, a narrow end or a sharp corner is taken away where rounding it takes more than this


def _polygon(points: Iterable[Pt]) -> Any:
    """Return points (mm) as a KiCad outline."""
    import pcbnew

    out = pcbnew.SHAPE_POLY_SET()
    out.NewOutline()
    for x, y in points:
        out.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
    return out


def _bar(a: Pt, b: Pt, r: float) -> list[Pt]:
    """Return the corners of a line from a to b with round ends, no part of which lies inside the true one."""
    half = max(4, math.ceil(math.pi / 2 / math.acos(r / (r + ROUND))))   # sides of half a circle
    r /= math.cos(math.pi / 2 / half)
    along = math.atan2(b[1] - a[1], b[0] - a[0])
    return [(x + r * math.cos(along + turn + k * math.pi / half), y + r * math.sin(along + turn + k * math.pi / half))
            for (x, y), turn in ((b, -math.pi / 2), (a, math.pi / 2)) for k in range(half + 1)]


def widened(shape: Shape, by: float) -> Any:
    """Return all that is nearer than by (mm) to shape, and hardly more, as one KiCad shape."""
    import pcbnew

    match shape:
        case Circle(x, y, r):
            return _polygon(_bar((x, y), (x, y), r + by))
        case Capsule(x1, y1, x2, y2, r):
            return _polygon(_bar((x1, y1), (x2, y2), r + by))
        case Polygon(pts):
            out = _polygon(pts)
            out.Simplify()   # one that crosses itself has no clear inside to grow from
            if by > 0:   # as a whole: a zone's round edge has thousands of sides, and a bar round each takes minutes
                # KiCad's corners lie on the true curve: the sides between them cut it, by a little more than it is told
                out.Inflate(pcbnew.FromMM(by + ROUND), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS,
                            pcbnew.FromMM(0.8 * ROUND))
            return out


def _squares(cells: bytes, router: Router, grow: float) -> Any:
    """Return the squares of the cells that are 1, each reaching grow (mm) further, as one KiCad shape."""
    grid = router.grid
    out = _polygon(())
    for first, end, row in runs(cells, grid.nx):
        x0, x1 = grid.x0 + first * grid.cell - grow, grid.x0 + end * grid.cell + grow
        y0, y1 = grid.y0 + row * grid.cell - grow, grid.y0 + (row + 1) * grid.cell + grow
        out.Append(_polygon(((x0, y0), (x1, y0), (x1, y1), (x0, y1))))
    out.Simplify()
    return out


def pieces(shape: Any) -> list[Any]:
    """Return each outline of shape with its holes on its own: KiCad's files hold one outline per zone."""
    import pcbnew

    out = []
    for i in range(shape.OutlineCount()):
        piece = pcbnew.SHAPE_POLY_SET(shape.Outline(i))
        for h in range(shape.HoleCount(i)):
            piece.AddHole(shape.Hole(i, h), 0)
        out.append(piece)
    return out


def smoothed(piece: Any, cell: float, neck: float, whole: Sequence[Whole]) -> Any:
    """Return a piece made of cells of this size (mm) with the steps in its edges cut off (smooth_edges.py).

    What is narrower than neck (mm) keeps its steps, and so does the edge round the circles of whole (nm).
    """
    import pcbnew

    chains = [piece.Outline(0), *(piece.Hole(0, h) for h in range(piece.HoleCount(0)))]
    rings = [[(c.CPoint(k).x, c.CPoint(k).y) for k in range(c.PointCount())] for c in chains]
    out = pcbnew.SHAPE_POLY_SET()
    for number, ring in enumerate(smooth(rings, pcbnew.FromMM(cell * 1.01), pcbnew.FromMM(cell * REACH),
                                         pcbnew.FromMM(neck), whole)):
        chain = pcbnew.SHAPE_LINE_CHAIN()
        for x, y in ring:
            chain.Append(x, y)
        chain.SetClosed(True)
        if number:
            out.AddHole(chain, 0)
        else:
            out.AddOutline(chain)
    return out


def shape_of(router: Router, net: str, layer: int, cells: bytes, rings: Sequence[Polygon],
             whole: Sequence[Whole]) -> Any:
    """Return the copper of a pour of net on a layer as one KiCad shape.

    cells: where the plan has copper. rings: the board's outline, then its cut-outs. whole: the net's vias (nm).
    """
    import pcbnew

    cell, neck = router.grid.cell, router.rules.width(net)
    shapes, winding = router.pour_edges(net, layer)
    out = _squares(cells, router, grown(router, net))
    if any(winding):   # no shape to draw these edges round
        steps, out = out, pcbnew.SHAPE_POLY_SET()
        for piece in pieces(steps):
            out.BooleanAdd(smoothed(piece, cell, neck, whole))
    # Past the cells' edge by more than the steps are deep; what the edge is drawn round is then taken off exactly.
    wide = _squares(cells, router, grown(router, net) + 1.5 * cell)
    if any(winding):
        wide.BooleanSubtract(_squares(winding, router, 1.5 * cell))
    out.BooleanAdd(wide)
    off = pcbnew.SHAPE_POLY_SET()
    for shape, keep in shapes:
        off.Append(widened(shape, keep + SPARE))
    for ring in rings[1:]:
        off.Append(_polygon(ring.pts))
    off.Simplify()
    out.BooleanIntersection(_polygon(rings[0].pts))
    out.BooleanSubtract(off)
    out.BooleanSubtract(_thin(out, 0.45 * neck))
    out.Simplify()
    return out


def _thin(shape: Any, half: float) -> Any:
    """Return the parts of shape that no disc of radius half (mm) inside it covers: ends running out between two edges.

    The rest of its edge stays as it is, without the many corners that shrinking and growing it would leave.
    """
    import pcbnew

    corners, error = pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, pcbnew.FromMM(ROUND)
    round_ = pcbnew.SHAPE_POLY_SET(shape)
    round_.Deflate(pcbnew.FromMM(half), corners, error)
    round_.Inflate(pcbnew.FromMM(half + THIN), corners, error)
    out = pcbnew.SHAPE_POLY_SET(shape)
    out.BooleanSubtract(round_)
    return out
