"""Read a KiCad board (pcbnew) into the router's model: copper, holes, outline, rule areas, slots and walls.

Where a shape is made simpler it is made larger, never smaller, so the distances kept are never too short.
"""
from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Iterator
from typing import Any

from creepaware._internal import board_copper, drawings, notices, surface
from creepaware._internal.board_model import LAYERS, Board, Obstacle, Pad
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt, Shape, arc_points, bbox
from creepaware._internal.slots import Slots, simpler
from creepaware._internal.walls import Walls

ARC_STEP = 0.5          # mm, longest chord when an arc track is read as straight pieces (geometry.arc_points)
SLOT_EASE = 0.05        # mm, how much smaller a slot is taken than drawn
NOTCH_OUT = 5.0         # mm, how far a notch in the edge is drawn past the edge, see _notches()
SHALLOW = 0.5           # mm, a notch less deep (or less wide) than this hardly lengthens a way: left out
RING_ERROR = 0.02       # mm, how far the corners of _ring() may lie outside a round pad, and those of _inside() inside


def _mm(v: int) -> float:
    """Return a KiCad internal length in mm."""
    return v / 1e6


def _poly(chain: Any) -> Polygon:
    """Return a SHAPE_LINE_CHAIN as a Polygon."""
    return Polygon(tuple((_mm(chain.CPoint(i).x), _mm(chain.CPoint(i).y)) for i in range(chain.PointCount())))


def pad_shape(pad: Any, lid: int, pcbnew: Any) -> Shape:
    """Return a pad's copper on a layer as a simple shape that covers it.

    Circle and oval pads are exact (Circle, Capsule); rectangles, rounded and chamfered rectangles become their
    four corners (covers the rounding: a little conservative); other shapes take KiCad's outline polygon.
    """
    shape, size = pad.GetShape(lid), pad.GetSize(lid)
    c, ang = pad.GetPosition(), math.radians(pad.GetOrientationDegrees())
    cx, cy, w, h = _mm(c.x), _mm(c.y), _mm(size.x) / 2, _mm(size.y) / 2
    co, si = math.cos(ang), math.sin(ang)

    def rot(x: float, y: float) -> Pt:   # KiCad's y points down and angles turn clockwise on screen
        return cx + x * co + y * si, cy - x * si + y * co

    if pad.GetOffset(lid).x or pad.GetOffset(lid).y:
        return _cover(pad.GetEffectivePolygon(lid, pcbnew.ERROR_OUTSIDE))
    if shape == pcbnew.PAD_SHAPE_CIRCLE:
        return Circle(cx, cy, w)
    if shape == pcbnew.PAD_SHAPE_OVAL:
        r = min(w, h)
        a, b = (rot(-(w - r), 0), rot(w - r, 0)) if w >= h else (rot(0, -(h - r)), rot(0, h - r))
        return Capsule(*a, *b, r)
    if shape in (pcbnew.PAD_SHAPE_RECT, pcbnew.PAD_SHAPE_ROUNDRECT, pcbnew.PAD_SHAPE_CHAMFERED_RECT):
        return Polygon((rot(-w, -h), rot(w, -h), rot(w, h), rot(-w, h)))
    return _cover(pad.GetEffectivePolygon(lid, pcbnew.ERROR_OUTSIDE))


def _cover(outlines: Any) -> Polygon:
    """Return the outline of a pad drawn by hand; one round all of them when it has several pieces."""
    pieces = [_poly(outlines.Outline(k)) for k in range(outlines.OutlineCount())]
    return pieces[0] if len(pieces) == 1 else Polygon(tuple(_hull(p for piece in pieces for p in piece.pts)))


def _inside(pad: Any, lid: int, pcbnew: Any) -> Polygon | None:
    """Return the copper of a pad whose corners pad_shape() fills up, never too large; None for the exact ones."""
    if pad.GetShape(lid) not in (pcbnew.PAD_SHAPE_ROUNDRECT, pcbnew.PAD_SHAPE_CHAMFERED_RECT):
        return None
    outline = pcbnew.SHAPE_POLY_SET()
    pad.TransformShapeToPolygon(outline, lid, 0, pcbnew.FromMM(RING_ERROR), pcbnew.ERROR_INSIDE)
    return _poly(outline.Outline(0))


def _ring(pad: Any, lid: int, pcbnew: Any) -> Polygon:
    """Return the outline of the copper round an unplated hole, as corners outside it.

    The hole is one of the board's slots. Measured from its middle, as a Circle is, every way would seem to go round
    it. A pad no larger than its hole (KiCad's mounting holes) counts too: a screw may bring metal there.
    One outline goes round all pieces of a pad drawn by hand.
    """
    outline = pcbnew.SHAPE_POLY_SET()
    pad.TransformShapeToPolygon(outline, lid, 0, pcbnew.FromMM(RING_ERROR), pcbnew.ERROR_OUTSIDE)
    return _cover(outline)


def _barrel(pad: Any, layers: frozenset[int], pcbnew: Any) -> Iterator[tuple[int, Polygon]]:
    """Yield (layer, outline) of a plated hole where it reaches past its pad's copper: its wall is copper there too."""
    hole = pcbnew.SHAPE_POLY_SET()
    pad.TransformHoleToPolygon(hole, 0, pcbnew.FromMM(RING_ERROR), pcbnew.ERROR_OUTSIDE)
    for layer, lid in ((0, pcbnew.F_Cu), (1, pcbnew.B_Cu)):
        rest = pcbnew.SHAPE_POLY_SET(hole)
        if layer in layers:
            pad.TransformShapeToPolygon(copper := pcbnew.SHAPE_POLY_SET(), lid, 0, surface.FINE, pcbnew.ERROR_OUTSIDE)
            rest.BooleanSubtract(copper)
            rest.Deflate(pcbnew.FromMM(RING_ERROR), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, surface.FINE)
        if rest.OutlineCount():
            yield layer, _poly(hole.Outline(0))


def _edges(chain: Any) -> list[Obstacle]:
    """Return the sides of a closed outline chain as edge obstacles (bare segments)."""
    pts = _poly(chain).pts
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


def _polygon(pts: Iterable[Pt], pcbnew: Any) -> Any:
    """Return corners in mm as a KiCad polygon set."""
    out = pcbnew.SHAPE_POLY_SET()
    out.NewOutline()
    for x, y in pts:
        out.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
    return out


def _notches(area: Any, pcbnew: Any) -> list[tuple[Pt, ...]]:
    """Return the notches in the edge of a board's area, each drawn NOTCH_OUT further out than the edge.

    Without that a way could run straight across a notch's open side, where there is no board. A way round the
    outside of what is drawn is longer than 2 * NOTCH_OUT, so a notch gives no credit for more than that. The inner
    corner of an L-shaped board counts as a notch too.
    """
    out, solid = [], pcbnew.SHAPE_POLY_SET()   # solid: without the cut-outs inside, which are no notches
    for i in range(area.OutlineCount()):
        solid.Append(_polygon(_poly(area.Outline(i)).pts, pcbnew))
    solid.Simplify()
    for i in range(area.OutlineCount()):
        gaps = _polygon(_hull(_poly(area.Outline(i)).pts), pcbnew)
        gaps.BooleanSubtract(solid)
        gaps.Deflate(pcbnew.FromMM(SHALLOW / 2), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, surface.FINE)
        for k in range(gaps.OutlineCount()):   # a shallow one is gone now
            notch = pcbnew.SHAPE_POLY_SET(gaps.Outline(k))
            notch.Inflate(pcbnew.FromMM(NOTCH_OUT), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, surface.FINE)
            notch.BooleanSubtract(solid)
            # with a hole it would lie all round some board: slots.py takes no holes, so it gives no credit then
            out += [_poly(notch.Outline(n)).pts for n in range(notch.OutlineCount()) if not notch.HoleCount(n)]
    return out


def read_slots(board: Any, pcbnew: Any, degree: int = surface.DEGREE) -> Slots:
    """Return what lengthens the way between two pieces of copper: cut-outs, unplated holes, notches in the edge.

    Those narrower than dirt bridges (degree: pollution degree) are left out, so they give no credit. Each is a little
    smaller than drawn, for fewer corners.
    """
    area = pcbnew.SHAPE_POLY_SET()
    if not board.GetBoardPolygonOutlines(area, False, None, False, True):   # True: with the unplated holes
        return Slots()
    area, ease = surface.without_grooves(area, surface.groove_of(board, degree)), pcbnew.FromMM(SLOT_EASE)
    out = []
    for pts in (*(_poly(area.Hole(i, k)).pts for i in range(area.OutlineCount()) for k in range(area.HoleCount(i))),
                *_notches(area, pcbnew)):
        gone = _polygon(simpler(pts, SLOT_EASE), pcbnew)
        gone.Deflate(ease, pcbnew.CORNER_STRATEGY_ALLOW_ACUTE_CORNERS, ease)
        out += [_poly(gone.Outline(n)).pts for n in range(gone.OutlineCount())]
    return Slots(out)


def _box_area(shape: Shape) -> float:
    """Return the area (mm2) of the box round a shape."""
    x0, y0, x1, y1 = bbox(shape)
    return (x1 - x0) * (y1 - y0)


def _layers(item: Any, pcbnew: Any) -> frozenset[int]:
    """Return the router's layers (0 top, 1 bottom) an item is on."""
    return frozenset(i for i, lid in enumerate((pcbnew.F_Cu, pcbnew.B_Cu)) if item.IsOnLayer(lid))


def _pad_gaps(footprint: Any, pad: Any, layers: frozenset[int], pcbnew: Any) -> tuple[float, float]:
    """Return a pad's own clearance (else its footprint's) and how far its mask opening reaches past it, in mm."""
    own = pad.GetLocalClearance()
    if own is None:
        own = footprint.GetLocalClearance()
    opening = max((pad.GetSolderMaskExpansion(mask) for side, mask in enumerate((pcbnew.F_Mask, pcbnew.B_Mask))
                   if side in layers and pad.IsOnLayer(mask)), default=0)
    return _mm(own or 0), _mm(max(opening, 0))


def _read_pads(board: Any, pcbnew: Any) -> tuple[list[Obstacle], list[Pad]]:
    """Return the pads' copper and holes as obstacles, and the pads routes may start or end in."""
    obstacles: list[Obstacle] = []
    pads: list[Pad] = []
    # In a fixed order: KiCad shuffles the parts of a file at every save, and the router settles ties by pad order.
    for fp in sorted(board.GetFootprints(), key=lambda f: (f.GetReference(), f.GetPosition().x, f.GetPosition().y)):
        ref = drawings.ref_of(fp)
        for pad in sorted(fp.Pads(), key=lambda q: (q.GetNumber(), q.GetPosition().x, q.GetPosition().y)):
            net, layers, attr = pad.GetNetname(), _layers(pad, pcbnew), pad.GetAttribute()
            pos = pad.GetPosition()
            drill = Circle(_mm(pos.x), _mm(pos.y), _mm(surface.widest_hole(pad)) / 2)
            if attr == pcbnew.PAD_ATTRIB_NPTH and drill.r:
                obstacles.append(Obstacle("", frozenset(LAYERS), drill, "npth", ref))
            tht = attr == pcbnew.PAD_ATTRIB_PTH
            kind = {pcbnew.PAD_ATTRIB_PTH: "pad_tht", pcbnew.PAD_ATTRIB_CONN: "pad_edge",
                    pcbnew.PAD_ATTRIB_NPTH: "pad_npth"}.get(attr, "pad")
            of = _ring if attr == pcbnew.PAD_ATTRIB_NPTH and drill.r else pad_shape
            shapes = {lay: of(pad, lid, pcbnew) for lay, lid in ((0, pcbnew.F_Cu), (1, pcbnew.B_Cu))
                      if lay in layers}
            if tht and drill.r:
                obstacles.append(Obstacle(net, frozenset(LAYERS), drill, "hole", ref))
                obstacles += [Obstacle(net, frozenset({side}), wall, kind, ref, len(pads) if shapes else -1,
                                       *_pad_gaps(fp, pad, layers, pcbnew))
                              for side, wall in _barrel(pad, frozenset(shapes), pcbnew)]
            if not shapes:
                continue
            for shape in set(shapes.values()):   # one obstacle per distinct copper shape
                on = frozenset(lay for lay, s in shapes.items() if s == shape)
                obstacles.append(Obstacle(net, on, shape, kind, ref, len(pads),
                                          *_pad_gaps(fp, pad, on, pcbnew)))
            least = min(shapes, key=lambda lay: _box_area(shapes[lay]))   # tracks end where both sides have copper
            pads.append(Pad(net, layers, shapes[least], _mm(pos.x), _mm(pos.y), ref, tht, pad.GetNumber(),
                            _inside(pad, (pcbnew.F_Cu, pcbnew.B_Cu)[least], pcbnew)))
    return obstacles, pads


def _read_outline(board: Any, pcbnew: Any) -> list[Obstacle]:
    """Return the board outline and its cut-outs as edge obstacles."""
    outline = pcbnew.SHAPE_POLY_SET()
    closed = board.GetBoardPolygonOutlines(outline, False)
    if not closed or outline.OutlineCount() == 0:
        notices.warn("the board outline (Edge.Cuts) is open or missing: routing without board-edge clearance")
    out: list[Obstacle] = []
    for i in range(outline.OutlineCount()):
        out += _edges(outline.Outline(i))
        for h in range(outline.HoleCount(i)):
            out += _edges(outline.Hole(i, h))
    return out


def outline_rings(board: Any) -> list[Polygon]:
    """Return the board's outline, then its cut-outs and unplated holes; BoardError unless it is one closed board."""
    area = board_copper.outline(board)
    return [_poly(area.Outline(0)), *(_poly(area.Hole(0, k)) for k in range(area.HoleCount(0)))]


def _read_zones(board: Any, pcbnew: Any) -> list[Obstacle]:
    """Return rule areas as what they keep off, and filled copper zones as copper."""
    out: list[Obstacle] = []
    for zone in drawings.zones(board):
        layers = frozenset(i for i, lid in enumerate((pcbnew.F_Cu, pcbnew.B_Cu)) if zone.GetLayerSet().Contains(lid))
        if zone.GetIsRuleArea():
            forbids = {"no_tracks": zone.GetDoNotAllowTracks(), "no_vias": zone.GetDoNotAllowVias(),
                       "no_pour": zone.GetDoNotAllowZoneFills()}
            kinds = ["keepout"] if all(forbids.values()) else [kind for kind, no in forbids.items() if no]
            outline = zone.Outline()
            out += [Obstacle("", layers, _poly(outline.Outline(k)), kind)
                    for kind in kinds for k in range(outline.OutlineCount())]
            continue
        for lay, lid in ((0, pcbnew.F_Cu), (1, pcbnew.B_Cu)):   # filled copper (holes in a fill are ignored: safe)
            if lay in layers and zone.HasFilledPolysForLayer(lid):
                fill = zone.GetFilledPolysList(lid)
                out += [Obstacle(zone.GetNetname(), frozenset({lay}), _poly(fill.Outline(k)), "zone",
                                 drawings.part_of(zone)) for k in range(fill.OutlineCount())]
    return out


def _read_copper(board: Any, pcbnew: Any) -> list[Obstacle]:
    """Return the tracks, arcs and vias already on the board as obstacles (a via's drill as a hole too).

    Tracks on inner layers are left out (the router has two layers); an arc becomes straight pieces at most
    ARC_STEP long, wider than the arc by how far it bulges past them.
    """
    out: list[Obstacle] = []
    for t in board.GetTracks():
        net = t.GetNetname()
        if isinstance(t, pcbnew.PCB_VIA):
            p = t.GetPosition()
            x, y = _mm(p.x), _mm(p.y)
            wide = max(t.GetWidth(pcbnew.F_Cu), t.GetWidth(pcbnew.B_Cu))   # it may have a size of its own on each side
            out.append(Obstacle(net, frozenset(LAYERS), Circle(x, y, _mm(wide) / 2), "via"))
            if t.GetDrillValue() > 0:
                out.append(Obstacle(net, frozenset(LAYERS), Circle(x, y, _mm(surface.widest_hole(t)) / 2), "hole"))
            continue
        layers = _layers(t, pcbnew)
        if not layers:
            continue
        w = _mm(t.GetWidth()) / 2
        a, b = t.GetStart(), t.GetEnd()
        pts: list[Pt] = [(_mm(a.x), _mm(a.y)), (_mm(b.x), _mm(b.y))]
        if isinstance(t, pcbnew.PCB_ARC):
            m = t.GetMid()
            pts = arc_points(pts[0], (_mm(m.x), _mm(m.y)), pts[1], ARC_STEP)
            r = _mm(t.GetRadius())
            w += r - math.sqrt(max(0.0, r * r - math.dist(pts[0], pts[1]) ** 2 / 4))
        out += [Obstacle(net, layers, Capsule(*p, *q, w), "track") for p, q in itertools.pairwise(pts)]
    return out


def _read_walls(board: Any, pcbnew: Any) -> Walls | None:
    """Return the walls that lead to the other side: the board's edge, cut-outs, unplated holes, however narrow."""
    area = pcbnew.SHAPE_POLY_SET()
    if not board.GetBoardPolygonOutlines(area, False, None, False, True):   # True: with the unplated holes
        return None
    return Walls([[_poly(ring).pts for ring in (area.Outline(i), *(area.Hole(i, k) for k in range(area.HoleCount(i))))]
                  for i in range(area.OutlineCount())], _mm(board.GetDesignSettings().GetBoardThickness()))


def _read_drawings(board: Any) -> list[Obstacle]:
    """Return what is drawn on copper, and the openings drawn in the solder mask, as obstacles.

    A ring keeps its open middle.
    """
    out: list[Obstacle] = []
    for kind, found in (("drawing", drawings.on_copper(board)), ("mask", drawings.bare(board))):
        for net, side, shape, ref in found:
            shape.Fracture()   # an outline with holes becomes one line round both
            out += [Obstacle(net, frozenset({side}), _poly(shape.Outline(k)), kind, ref)
                    for k in range(shape.OutlineCount())]
    return out


def read_board(board: Any, degree: int = surface.DEGREE) -> Board:
    """Return the routing model of a pcbnew board: area, obstacles (pads, holes, edges, rule areas, copper), pads."""
    import pcbnew

    obstacles, pads = _read_pads(board, pcbnew)
    obstacles += _read_outline(board, pcbnew) + _read_zones(board, pcbnew) + _read_copper(board, pcbnew)
    obstacles += _read_drawings(board)
    bb = board.GetBoardEdgesBoundingBox()
    area = (_mm(bb.GetX()), _mm(bb.GetY()), _mm(bb.GetX() + bb.GetWidth()), _mm(bb.GetY() + bb.GetHeight()))
    return Board(area, obstacles, pads, read_slots(board, pcbnew, degree), _read_walls(board, pcbnew))


def reserved(board: Any) -> list[Obstacle]:
    """Return the copper zone outlines of another pcbnew board (the planned power pours) as copper of their nets.

    Read unfilled, as drawn: the signals then keep their spacing (creepage included) from where the pours will
    be, and the pours, filled after the routing, keep the room they were planned with.
    """
    import pcbnew

    out: list[Obstacle] = []
    for zone in drawings.zones(board):
        if zone.GetIsRuleArea() or not zone.GetNetname():
            continue
        layers = _layers(zone, pcbnew)
        outline = zone.Outline()
        if layers:   # every outline of the zone, holes ignored (they are reserved too: conservative)
            out += [Obstacle(zone.GetNetname(), layers, _poly(outline.Outline(k)), "zone")
                    for k in range(outline.OutlineCount())]
    return out
