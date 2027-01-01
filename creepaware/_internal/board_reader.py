"""Read a KiCad board (pcbnew) into the router's model: copper, holes, outline, rule areas, slots and walls.

Where a shape is made simpler it is made larger, never smaller, so the distances kept are never too short.
"""
from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Iterator
from typing import Any

from creepaware._internal import board_copper, drawings, notices, surface
from creepaware._internal.areas import Area, Ring, polygon, side_by_side
from creepaware._internal.board_model import LAYERS, Board, Obstacle, Pad
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt, Shape, arc_points, bbox, mm, nm
from creepaware._internal.kicad import board as kb
from creepaware._internal.slots import Slots, simpler
from creepaware._internal.walls import Walls

ARC_STEP = 0.5          # mm, longest chord when an arc track is read as straight pieces (geometry.arc_points)
SLOT_EASE = 0.05        # mm, how much smaller a slot is taken than drawn
NOTCH_OUT = 5.0         # mm, how far a notch in the edge is drawn past the edge, see _notches()
SHALLOW = 0.5           # mm, a notch less deep (or less wide) than this hardly lengthens a way: left out
KINDS = {kb.SMD: "pad", kb.THROUGH: "pad_tht", kb.EDGE: "pad_edge", kb.UNPLATED: "pad_npth"}   # of obstacles
RING_ERROR = 0.02       # mm, how far the corners of _ring() may lie outside a round pad, and those of _inside() inside


def _poly(ring: Ring) -> Polygon:
    """Return the corners of one of KiCad's shapes as a Polygon."""
    return Polygon(tuple((mm(x), mm(y)) for x, y in ring))


def _outlines(area: Area) -> list[Polygon]:
    """Return the outline of every piece, its holes filled."""
    return [_poly(piece[0]) for piece in area.parts]


def pad_shape(pad: kb.Pad, layer: int) -> Shape:
    """Return a pad's copper on a layer as a simple shape that covers it.

    Circle and oval pads are exact (Circle, Capsule); rectangles, rounded and chamfered rectangles become their
    four corners (covers the rounding: a little conservative); other shapes take KiCad's outline polygon.
    """
    ang, (cx, cy), (w, h) = math.radians(pad.degrees), map(mm, pad.at), (mm(v) / 2 for v in pad.extent(layer))
    co, si = math.cos(ang), math.sin(ang)

    def rot(x: float, y: float) -> Pt:   # KiCad's y points down and angles turn clockwise on screen
        return cx + x * co + y * si, cy - x * si + y * co

    match pad.form(layer):
        case "circle":
            return Circle(cx, cy, w)
        case "oval":
            r = min(w, h)
            a, b = (rot(-(w - r), 0), rot(w - r, 0)) if w >= h else (rot(0, -(h - r)), rot(0, h - r))
            return Capsule(*a, *b, r)
        case "rect" | "rounded":
            return Polygon((rot(-w, -h), rot(w, -h), rot(w, h), rot(-w, h)))
    return _cover(pad.true_outline(layer))


def _cover(area: Area) -> Polygon:
    """Return the outline of a pad drawn by hand; one round all of them when it has several pieces."""
    pieces = _outlines(area)
    return pieces[0] if len(pieces) == 1 else Polygon(tuple(_hull(p for piece in pieces for p in piece.pts)))


def _inside(pad: kb.Pad, layer: int) -> Polygon | None:
    """Return the copper of a pad whose corners pad_shape() fills up, never too large; None for the exact ones."""
    return _outlines(pad.copper(layer, error=nm(RING_ERROR), inside=True))[0] if pad.rounded(layer) else None


def _ring(pad: kb.Pad, layer: int) -> Polygon:
    """Return the outline of the copper round an unplated hole, as corners outside it.

    The hole is one of the board's slots. Measured from its middle, as a Circle is, every way would seem to go round
    it. A pad no larger than its hole (KiCad's mounting holes) counts too: a screw may bring metal there.
    One outline goes round all pieces of a pad drawn by hand.
    """
    return _cover(pad.copper(layer, error=nm(RING_ERROR)))


def _barrel(pad: kb.Pad, sides: frozenset[int]) -> Iterator[tuple[int, Polygon]]:
    """Yield (side, outline) of a plated hole where it reaches past its pad's copper: its wall is copper there too."""
    hole = pad.hole(error=nm(RING_ERROR))
    for side, layer in enumerate(kb.LAYERS):
        if side not in sides or hole.less(pad.copper(layer)).shrunk(nm(RING_ERROR)):
            yield side, _outlines(hole)[0]


def _edges(ring: Ring) -> list[Obstacle]:
    """Return the sides of a closed outline chain as edge obstacles (bare segments)."""
    pts = _poly(ring).pts
    return [Obstacle("", frozenset(LAYERS), Capsule(*a, *b, 0.0), "edge")
            for a, b in zip(pts, (*pts[1:], pts[0]), strict=True)]


def _turn(a: Pt, b: Pt, c: Pt) -> float:
    """Return more than 0 where the way a, b, c turns one way, less where it turns the other, 0 when it is straight."""
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _hull(points: Iterable[Pt]) -> list[Pt]:
    """Return the corners of the smallest convex outline round some points (Andrew's method)."""
    def half(row: list[Pt]) -> list[Pt]:
        out: list[Pt] = []
        for p in row:
            while len(out) > 1 and _turn(out[-2], out[-1], p) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]
    row = sorted(set(points))
    return half(row) + half(row[::-1])


def _area(pts: Iterable[Pt]) -> Area:
    """Return the area inside corners given in mm."""
    return polygon((nm(x), nm(y)) for x, y in pts)


def _notches(area: Area) -> list[tuple[Pt, ...]]:
    """Return the notches in the edge of a board's area, each drawn NOTCH_OUT further out than the edge.

    Without that a way could run straight across a notch's open side, where there is no board. A way round the
    outside of what is drawn is longer than 2 * NOTCH_OUT, so a notch gives no credit for more than that. The inner
    corner of an L-shaped board counts as a notch too.
    """
    out, rims = [], [rim.pts for rim in _outlines(area)]
    solid = side_by_side(_area(rim) for rim in rims).merged()   # without the cut-outs inside, which are no notches
    for rim in rims:
        for gap in _area(_hull(rim)).less(solid).shrunk(nm(SHALLOW / 2)).parts:   # a shallow one is gone now
            notch = polygon(gap[0]).grown(nm(NOTCH_OUT)).less(solid)
            # with a hole it would lie all round some board: slots.py takes no holes, so it gives no credit then
            out += [_poly(piece[0]).pts for piece in notch.parts if len(piece) == 1]
    return out


def read_slots(board: Any, degree: int = surface.DEGREE) -> Slots:
    """Return what lengthens the way between two pieces of copper: cut-outs, unplated holes, notches in the edge.

    Those narrower than dirt bridges (degree: pollution degree) are left out, so they give no credit. Each is a little
    smaller than drawn, for fewer corners.
    """
    area, closed = kb.area_of(board, holes=True)
    if not closed:
        return Slots()
    area, ease = surface.without_grooves(area, surface.groove_of(board, degree)), nm(SLOT_EASE)
    cuts = [*(_poly(hole).pts for piece in area.parts for hole in piece[1:]), *_notches(area)]
    return Slots([gone.pts for pts in cuts
                  for gone in _outlines(_area(simpler(pts, SLOT_EASE)).shrunk(ease, ease, sharp=True))])


def _box_area(shape: Shape) -> float:
    """Return the area (mm2) of the box round a shape."""
    x0, y0, x1, y1 = bbox(shape)
    return (x1 - x0) * (y1 - y0)


def _layers(item: kb.Item) -> frozenset[int]:
    """Return the router's layers (0 top, 1 bottom) an item is on."""
    return frozenset(side for side, layer in enumerate(kb.LAYERS) if item.on(layer))


def _pad_gaps(pad: kb.Pad, layers: frozenset[int]) -> tuple[float, float]:
    """Return a pad's own clearance (else its part's) and how far its mask opening reaches past it, in mm."""
    return mm(pad.clearance), mm(pad.mask_margin(layers))


def _read_pads(board: Any) -> tuple[list[Obstacle], list[Pad]]:
    """Return the pads' copper and holes as obstacles, and the pads routes may start or end in."""
    obstacles: list[Obstacle] = []
    pads: list[Pad] = []
    # In a fixed order: KiCad shuffles the parts of a file at every save, and the router settles ties by pad order.
    for part in sorted(kb.parts(board), key=lambda part: (part.name, *part.at)):
        ref = part.ref
        for pad in sorted(part.pads, key=lambda pad: (pad.number, *pad.at)):
            net, layers = pad.net, _layers(pad)
            drill = Circle(mm(pad.at[0]), mm(pad.at[1]), mm(pad.widest_hole) / 2)
            bare, tht, kind = pad.kind == kb.UNPLATED and drill.r > 0, pad.kind == kb.THROUGH, KINDS[pad.kind]
            if bare:
                obstacles.append(Obstacle("", frozenset(LAYERS), drill, "npth", ref))
            shapes = {side: (_ring if bare else pad_shape)(pad, kb.LAYERS[side]) for side in sorted(layers)}
            if tht and drill.r:
                obstacles.append(Obstacle(net, frozenset(LAYERS), drill, "hole", ref))
                obstacles += [Obstacle(net, frozenset({side}), wall, kind, ref, len(pads) if shapes else -1,
                                       *_pad_gaps(pad, layers))
                              for side, wall in _barrel(pad, frozenset(shapes))]
            if not shapes:
                continue
            for shape in set(shapes.values()):   # one obstacle per distinct copper shape
                on = frozenset(lay for lay, s in shapes.items() if s == shape)
                obstacles.append(Obstacle(net, on, shape, kind, ref, len(pads), *_pad_gaps(pad, on)))
            least = min(shapes, key=lambda lay: _box_area(shapes[lay]))   # tracks end where both sides have copper
            pads.append(Pad(net, layers, shapes[least], drill.x, drill.y, ref, tht, pad.number,
                            _inside(pad, kb.LAYERS[least])))
    return obstacles, pads


def _read_outline(board: Any) -> tuple[list[Obstacle], list[Shape]]:
    """Return the board outline and its cut-outs as edge obstacles, and the sides of the outline alone."""
    outline, closed = kb.area_of(board, holes=False)
    if not closed or not outline:
        notices.warn("the board outline (Edge.Cuts) is open or missing: routing without board-edge clearance")
    sides = [[_edges(ring) for ring in part] for part in outline.parts]
    return ([side for part in sides for ring in part for side in ring],
            [side.shape for part in sides for side in part[0]])


def outline_rings(board: Any) -> list[Polygon]:
    """Return the board's outline, then its cut-outs and unplated holes; BoardError unless it is one closed board."""
    return [_poly(ring) for ring in board_copper.outline(board).rings]


def _read_zones(board: Any) -> list[Obstacle]:
    """Return rule areas as what they keep off, and filled copper zones as copper."""
    out: list[Obstacle] = []
    for zone in kb.zones(board):
        layers = _layers(zone)
        if zone.rule_area:
            kinds = ["keepout"] if all(zone.forbids.values()) else [kind for kind, no in zone.forbids.items() if no]
            out += [Obstacle("", layers, shape, kind) for kind in kinds for shape in _outlines(zone.outline)]
            continue
        for side in sorted(layers):   # filled copper (holes in a fill are ignored: safe)
            out += [Obstacle(zone.net, frozenset({side}), shape, "zone", zone.ref)
                    for shape in _outlines(zone.fill(kb.LAYERS[side]))]
    return out


def _read_copper(board: Any) -> list[Obstacle]:
    """Return the tracks, arcs and vias already on the board as obstacles (a via's drill as a hole too).

    Tracks on inner layers are left out (the router has two layers); an arc becomes straight pieces at most
    ARC_STEP long, wider than the arc by how far it bulges past them.
    """
    out: list[Obstacle] = []
    for t in kb.tracks(board):
        net = t.net
        if isinstance(t, kb.Via):
            x, y = map(mm, t.at)
            wide = max(t.width(layer) for layer in kb.LAYERS)   # it may have a size of its own on each side
            out.append(Obstacle(net, frozenset(LAYERS), Circle(x, y, mm(wide) / 2), "via"))
            if t.drill > 0:
                out.append(Obstacle(net, frozenset(LAYERS), Circle(x, y, mm(t.widest_hole) / 2), "hole"))
            continue
        layers = _layers(t)
        if not layers:
            continue
        w = mm(t.width) / 2
        pts: list[Pt] = [(mm(x), mm(y)) for x, y in (t.start, t.end)]
        if isinstance(t, kb.Arc):
            pts = arc_points(pts[0], (mm(t.mid[0]), mm(t.mid[1])), pts[1], ARC_STEP)
            r = mm(t.radius)
            w += r - math.sqrt(max(0.0, r * r - math.dist(pts[0], pts[1]) ** 2 / 4))
        out += [Obstacle(net, layers, Capsule(*p, *q, w), "track") for p, q in itertools.pairwise(pts)]
    return out


def _read_walls(board: Any) -> Walls | None:
    """Return the walls that lead to the other side: the board's edge, cut-outs, unplated holes, however narrow."""
    area, closed = kb.area_of(board, holes=True)
    if not closed:
        return None
    return Walls([[_poly(ring).pts for ring in piece] for piece in area.parts], mm(kb.thickness(board)))


def _read_drawings(board: Any) -> list[Obstacle]:
    """Return what is drawn on copper, and the openings drawn in the solder mask, as obstacles.

    A ring keeps its open middle.
    """
    out: list[Obstacle] = []
    for kind, found in (("drawing", drawings.on_copper(board)), ("mask", drawings.bare(board))):
        for net, side, shape, ref in found:
            out += [Obstacle(net, frozenset({side}), line, kind, ref) for line in _outlines(shape.unbroken())]
    return out


def read_board(board: Any, degree: int = surface.DEGREE) -> Board:
    """Return the routing model of a pcbnew board: area, obstacles (pads, holes, edges, rule areas, copper), pads."""
    obstacles, pads = _read_pads(board)
    edges, rim = _read_outline(board)
    obstacles += edges + _read_zones(board) + _read_copper(board) + _read_drawings(board)
    x0, y0, x1, y1 = map(mm, kb.edges_box(board))
    return Board((x0, y0, x1, y1), obstacles, pads, read_slots(board, degree), _read_walls(board), rim)


def reserved(board: Any) -> list[Obstacle]:
    """Return the copper zone outlines of another pcbnew board (the planned power pours) as copper of their nets.

    Read unfilled, as drawn: the signals then keep their spacing (creepage included) from where the pours will
    be, and the pours, filled after the routing, keep the room they were planned with.
    """
    # every outline of a zone, holes ignored (they are reserved too: conservative)
    return [Obstacle(zone.net, _layers(zone), shape, "zone") for zone in kb.zones(board)
            if zone.net and not zone.rule_area and _layers(zone) for shape in _outlines(zone.outline)]
