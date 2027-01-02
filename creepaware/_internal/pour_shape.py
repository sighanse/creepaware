"""Give a planned pour its edge: true circles and straight lines instead of the grid's steps (needs pcbnew).

The grid says where copper goes (pour_plan.py); its edge is then drawn round the very shapes it keeps off, each made
wider by the distance the rules ask. Where a slot or the way over the board's edge decides, there is no such shape:
there the edge stays that of the cells, with its steps cut off (smooth_edges.py).
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

from creepaware._internal.areas import Area, piece_of, polygon, rectangle, side_by_side
from creepaware._internal.board_model import LAYERS
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt, Shape, mm, nm
from creepaware._internal.grid import Grid
from creepaware._internal.kicad import board as kb
from creepaware._internal.pour_plan import Within, both, grown, on_board, runs
from creepaware._internal.sigroute import Router
from creepaware._internal.smooth_edges import Circle as Whole
from creepaware._internal.smooth_edges import smooth

ROUND = 0.01    # mm a drawn circle may reach past the true one; every corner more makes KiCad's fill slower
SPARE = 0.002   # mm kept on top of every distance, for KiCad's rounding to whole nm
REACH = 8       # cells along a straight side that a cut-off step may run
THIN = 0.03     # mm, a narrow end or a sharp corner is taken away where rounding it takes more than this


def _polygon(points: Iterable[Pt]) -> Area:
    """Return the area inside corners given in mm."""
    return polygon((nm(x), nm(y)) for x, y in points)


def _bar(a: Pt, b: Pt, r: float) -> list[Pt]:
    """Return the corners of a line from a to b with round ends, no part of which lies inside the true one."""
    half = max(4, math.ceil(math.pi / 2 / math.acos(r / (r + ROUND))))   # sides of half a circle
    r /= math.cos(math.pi / 2 / half)
    along = math.atan2(b[1] - a[1], b[0] - a[0])
    return [(x + r * math.cos(along + turn + k * math.pi / half), y + r * math.sin(along + turn + k * math.pi / half))
            for (x, y), turn in ((b, -math.pi / 2), (a, math.pi / 2)) for k in range(half + 1)]


def widened(shape: Shape, by: float) -> Area:
    """Return all that is nearer than by (mm) to shape, and hardly more."""
    match shape:
        case Circle(x, y, r):
            return _polygon(_bar((x, y), (x, y), r + by))
        case Capsule(x1, y1, x2, y2, r):
            return _polygon(_bar((x1, y1), (x2, y2), r + by))
        case Polygon(pts):
            out = _polygon(pts).merged()   # one that crosses itself has no clear inside to grow from
            # As a whole: a zone's round edge has thousands of sides, and a bar round each takes minutes. KiCad's
            # corners lie on the true curve: the sides between them cut it, by a little more than it is told.
            return out.grown(nm(by + ROUND), nm(0.8 * ROUND)) if by > 0 else out


def outlines(zones: Iterable[kb.Zone]) -> list[Area]:
    """Return per layer what the outlines of zones cover, as drawn."""
    zones = list(zones)
    return [Area().joined(*(z.outline for z in zones if z.on(kb.LAYERS[layer]))).merged() for layer in LAYERS]


def _deep_in(area: Area, by: float, grid: Grid) -> bytes:
    """Return the cells whose centre lies in area and by (mm) or more from its edge."""
    out = 0
    for rings in area.shrunk(nm(by)).parts:
        piece = on_board(grid, [Polygon(tuple((mm(x), mm(y)) for x, y in ring)) for ring in rings])
        out |= int.from_bytes(piece, "little")
    return out.to_bytes(grid.n, "little")


def within(areas: Sequence[Area], router: Router, net: str) -> Within:
    """Return the cells where necks and stitching vias of a pour of net lie wholly inside areas (one per layer)."""
    half, ring = router.rules.width(net) / 2, router.rules.via(net)[0] / 2
    return Within([_deep_in(area, half, router.grid) for area in areas],
                  both(*(_deep_in(area, ring, router.grid) for area in areas)))


def _squares(cells: bytes, router: Router, grow: float) -> Area:
    """Return the squares of the cells that are 1, each reaching grow (mm) further."""
    grid, out = router.grid, []
    for first, end, row in runs(cells, grid.nx):
        x0, x1 = grid.x0 + first * grid.cell - grow, grid.x0 + end * grid.cell + grow
        y0, y1 = grid.y0 + row * grid.cell - grow, grid.y0 + (row + 1) * grid.cell + grow
        out.append(rectangle(nm(x0), nm(y0), nm(x1), nm(y1)))
    return side_by_side(out).merged()


def smoothed(piece: Area, cell: float, neck: float, whole: Sequence[Whole]) -> Area:
    """Return a piece made of cells of this size (mm) with the steps in its edges cut off (smooth_edges.py).

    What is narrower than neck (mm) keeps its steps, and so does the edge round the circles of whole (nm).
    """
    return piece_of(smooth(piece.parts[0], nm(cell * 1.01), nm(cell * REACH), nm(neck), whole))


def shape_of(router: Router, net: str, layer: int, cells: bytes, rings: Sequence[Polygon],
             whole: Sequence[Whole], limit: Area | None = None) -> Area:
    """Return the copper of a pour of net on a layer.

    cells: where the plan has copper. rings: the board's outline, then its cut-outs. whole: the net's vias (nm).
    limit: what the copper has to stay in, if not the whole board.
    """
    cell, neck = router.grid.cell, router.rules.width(net)
    shapes, winding = router.pour_edges(net, layer)
    out = _squares(cells, router, grown(router, net))
    if any(winding):   # no shape to draw these edges round
        out = Area().joined(*(smoothed(piece, cell, neck, whole) for piece in out.pieces()))
    # Past the cells' edge by more than the steps are deep; what the edge is drawn round is then taken off exactly.
    wide = _squares(cells, router, grown(router, net) + 1.5 * cell)
    if any(winding):
        wide = wide.less(_squares(winding, router, 1.5 * cell))
    off = side_by_side([*(widened(shape, keep + SPARE) for shape, keep in shapes),
                        *(_polygon(ring.pts) for ring in rings[1:])]).merged()
    out = out.joined(wide).common(_polygon(rings[0].pts)).less(off)
    if limit is not None:
        out = out.common(limit)
    return out.less(_thin(out, 0.45 * neck)).merged()


def _thin(shape: Area, half: float) -> Area:
    """Return the parts of shape that no disc of radius half (mm) inside it covers: ends running out between two edges.

    The rest of its edge stays as it is, without the many corners that shrinking and growing it would leave.
    """
    return shape.less(shape.shrunk(nm(half), nm(ROUND)).grown(nm(half + THIN), nm(ROUND)))
