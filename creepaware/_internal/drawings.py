"""Read the text, lines and shapes drawn on a board's copper and solder mask layers, and its zones.

On copper they are copper like any other, with or without a net; on a mask layer they are openings that leave the
copper under them bare. The router (board_reader.py) uses both, the distance check (gap_check.py) the copper, so both
see the same copper. Needs pcbnew.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

NAMELESS = "(no reference)"
OVERBAR = 0.4   # of a text's height, how far a bar over it may lie past KiCad's outline of the text
FINE = 2000   # nm, how far a polygon may stray from a round shape

# net ("" for none), 0 top or 1 bottom, outline (a SHAPE_POLY_SET that covers it), reference of the part it is in or ""
Drawing = tuple[str, int, Any, str]


def zones(board: Any) -> list[Any]:
    """Return every zone, those that belong to a part included."""
    return [*board.Zones(), *(zone for part in board.GetFootprints() for zone in part.Zones())]


def ref_of(part: Any) -> str:
    """Return a part's reference; never "", which would say to a rule: of no part."""
    return part.GetReference() or NAMELESS


def part_of(item: Any) -> str:
    """Return the reference of the part an item belongs to, "" for one of the board's own."""
    part = item.GetParentFootprint()
    return ref_of(part) if part else ""


def _drawn(part: Any) -> list[Any]:
    """Return the shapes and the visible texts drawn in a footprint."""
    return [*part.GraphicalItems(), *part.GetFields()]


def _outlines(items: list[Any], layers: tuple[int, int]) -> Iterator[Drawing]:
    """Yield the visible items that are on one of two layers (top, bottom).

    A text counts as KiCad's box round it, a little more than its strokes; one in a text box with the box, as it may be
    longer; one of a dimension with its lines. KiCad's Python doesn't give the cells of a table, so a text longer than
    its cell isn't seen.
    """
    import pcbnew
    for item in items:
        if hasattr(item, "IsVisible") and not item.IsVisible():
            continue
        for side, layer in enumerate(layers):
            if item.IsOnLayer(layer):
                shape = pcbnew.SHAPE_POLY_SET()
                item.TransformShapeToPolygon(shape, layer, 0, FINE, pcbnew.ERROR_OUTSIDE)
                shape.Simplify()
                if not shape.OutlineCount():   # a dimension or a table: KiCad gives no outline, so the box round it
                    box = item.GetBoundingBox()
                    shape.NewOutline()
                    for x, y in ((box.GetLeft(), box.GetTop()), (box.GetRight(), box.GetTop()),
                                 (box.GetRight(), box.GetBottom()), (box.GetLeft(), box.GetBottom())):
                        shape.Append(x, y)
                if isinstance(item, (pcbnew.PCB_TEXTBOX, pcbnew.PCB_DIMENSION_BASE)):
                    item.TransformTextToPolySet(shape, 0, FINE, pcbnew.ERROR_OUTSIDE)
                if isinstance(item, pcbnew.EDA_TEXT) and (more := _past_outline(item)):
                    shape.Inflate(more, pcbnew.CORNER_STRATEGY_ALLOW_ACUTE_CORNERS, FINE)
                shape.Simplify()   # an empty text has no box: nothing is left
                if shape.OutlineCount():
                    yield item.GetNetname() if hasattr(item, "GetNetname") else "", side, shape, part_of(item)


def _past_outline(text: Any) -> int:
    """Return how far (nm) a text may be plotted past KiCad's outline of it.

    That outline leaves out a bar over the text, and part of the strokes when their width is left to KiCad.
    """
    bar = int(OVERBAR * text.GetTextHeight()) if "~{" in text.GetShownText(True) else 0
    return bar + (0 if text.GetTextThickness() else text.GetEffectiveTextPenWidth())


def on_copper(board: Any) -> Iterator[Drawing]:
    """Yield what is drawn on copper, by the board itself and in its parts; only a shape given a net has one."""
    import pcbnew
    items = [*board.GetDrawings(), *(item for part in board.GetFootprints() for item in _drawn(part))]
    yield from _outlines(items, (pcbnew.F_Cu, pcbnew.B_Cu))


def bare(board: Any) -> Iterator[Drawing]:
    """Yield the drawn openings in the solder mask, each with the net whose copper may lie bare in it.

    An opening over pads of one net belongs to that net (a bigger bare area round a pad); one over none belongs to no
    net, so nothing may cross it. Left out: openings over pads of several nets (a solder jumper, a row of fine pins),
    which would lock those pads in, and the openings of parts that KiCad lets bridge. KiCad's own check judges those.
    """
    import pcbnew
    copper, masks = (pcbnew.F_Cu, pcbnew.B_Cu), (pcbnew.F_Mask, pcbnew.B_Mask)
    items = list(board.GetDrawings())
    for footprint in board.GetFootprints():
        if not footprint.AllowSolderMaskBridges():
            items += _drawn(footprint)
    pads = [pad for part in board.GetFootprints() for pad in part.Pads()]
    for own, side, shape, part in _outlines(items, masks):
        box = shape.BBox()
        nets = {pad.GetNetname() for pad in pads if pad.IsOnLayer(copper[side]) and box.Intersects(pad.GetBoundingBox())
                and shape.Collide(pad.GetEffectiveShape(copper[side]), 0)}
        nets |= {own} - {""}
        if len(nets) < 2:
            yield next(iter(nets), ""), side, shape, part
