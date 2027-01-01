"""Read the copper of a KiCad board as polygons per net and side, and measure between them (needs pcbnew).

gap_check.py measures with it. Lengths are in mm, coordinates in KiCad's units (nm).
"""
from __future__ import annotations

import functools
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from typing import Any, TypeVar

from creepaware._internal import drawings, surface
from creepaware._internal import kicad_rules as kr
from creepaware._internal.errors import BoardError

SLACK = 0.02         # mm, resolution of the measured gap
ROUND = 0.005        # mm, what the outlines of two round shapes (ARC each, drawn outside) may take off a gap
GROWN = 256          # grown nets kept in memory, see close_pieces()
SPARE = 0.01         # mm, added to a first look that may find too much but nothing too little
ARC = 2000           # nm, how far a polygon may stray from a round shape
NO_NET = "(no net"  # how the names of copper without a net start: a rule sees the empty name
Sides = dict[int, Any]               # layer -> pcbnew.SHAPE_POLY_SET
Copper = dict[str, Sides]            # by net
Key = TypeVar("Key", bound=Hashable)  # what the copper is kept by
Zones = list[tuple[Any, int]]        # (pcbnew.ZONE, layer)


def filled(zone: Any, layer: int) -> bool:
    """Return True if a zone has copper on a layer: KiCad says "has fills" of an emptied zone too."""
    return bool(zone.HasFilledPolysForLayer(layer) and zone.GetFilledPolysList(layer).OutlineCount())


def unfilled(zones: Zones) -> list[str]:
    """Return the names of the zones without copper on one of their layers, a part's own with its reference."""
    return sorted({(z.GetZoneName() or z.GetNetname()) + (f" (of {part})" if (part := drawings.part_of(z)) else "")
                   for z, layer in zones if not filled(z, layer)})


def zones_of(board: Any) -> Zones:
    """Return every copper zone with each layer it is on."""
    import pcbnew
    return [(z, layer) for z in drawings.zones(board) if not z.GetIsRuleArea()
            for layer in (pcbnew.F_Cu, pcbnew.B_Cu) if z.IsOnLayer(layer)]


def item_of(thing: Any) -> kr.Item:
    """Return a pad, track, via or zone as a rule sees it."""
    import pcbnew
    net, part = thing.GetNetname(), drawings.part_of(thing)
    if isinstance(thing, pcbnew.PAD):
        kind = {pcbnew.PAD_ATTRIB_PTH: "Through-hole", pcbnew.PAD_ATTRIB_CONN: "Edge connector",
                pcbnew.PAD_ATTRIB_NPTH: "NPTH, mechanical"}.get(thing.GetAttribute(), "SMD")
        hole = pcbnew.ToMM(thing.GetDrillSizeX()), pcbnew.ToMM(thing.GetDrillSizeY())
        return kr.Item(net, "Pad", part, kind == "Through-hole", kind, hole)
    if isinstance(thing, pcbnew.PCB_VIA):
        return kr.Item(net, "Via")
    return kr.Item(net, "Zone" if isinstance(thing, pcbnew.ZONE) else "Track", part, plated=False)


def name_of(thing: Any) -> str:
    """Return the net of a pad, track or via; one without a net gets a name of its own, from its place."""
    import pcbnew
    x, y = pcbnew.ToMM(thing.GetX()), pcbnew.ToMM(thing.GetY())
    return str(thing.GetNetname()) or f"{NO_NET} at {x:.1f}, {y:.1f})"


def pieces_of(board: Any, zones: Zones | None = None) -> Iterator[tuple[str, kr.Item, int, Any]]:
    """Yield each piece of copper: its net, what a rule sees of it, its layer and its shape.

    Pads, tracks, vias, filled zones, text and drawings. Copper without a net has a name that starts with NO_NET, one
    for each pad, track and zone, one for all drawings. zones: see copper_of().
    """
    import pcbnew
    layers = (pcbnew.F_Cu, pcbnew.B_Cu)
    if zones is None:
        zones = zones_of(board)
    if empty := unfilled(zones):   # its copper would be missing from the check
        raise BoardError(f"zones not filled: {', '.join(empty)}. Use `check --fill`, or fill them in KiCad (press B) "
                         "and save. One that stays empty has no room, joins nothing or belongs to a part (kicad-cli "
                         "doesn't fill those): remove it")
    for thing in [*(p for f in board.GetFootprints() for p in f.Pads()), *board.GetTracks()]:
        name, item = name_of(thing), item_of(thing)
        for layer in layers:
            shape = pcbnew.SHAPE_POLY_SET()
            if plated(thing):
                thing.TransformHoleToPolygon(shape, 0, ARC, pcbnew.ERROR_OUTSIDE)
            if thing.IsOnLayer(layer):
                thing.TransformShapeToPolygon(shape, layer, 0, ARC, pcbnew.ERROR_OUTSIDE)
            if shape.OutlineCount():
                yield name, item, layer, shape
    for net, side, shape, part in drawings.on_copper(board):
        item = kr.Item(net or "", "Graphic", part, plated=False)
        yield net or f"{NO_NET}, text or drawing)", item, layers[side], shape
    yield from poured(zones)


def poured(zones: Zones) -> Iterator[tuple[str, kr.Item, int, Any]]:
    """Yield the copper of filled zones, as pieces_of() does."""
    for zone, layer in zones:
        yield (zone.GetNetname() or f"{NO_NET}, zone {zone.GetZoneName()})", item_of(zone), layer,
               zone.GetFilledPolysList(layer))


def both_sides() -> Sides:
    """Return a polygon set without copper for each layer."""
    import pcbnew
    return {layer: pcbnew.SHAPE_POLY_SET() for layer in (pcbnew.F_Cu, pcbnew.B_Cu)}


def copper_of(board: Any, zones: Zones | None = None) -> Copper:
    """Return the copper of every net, joined per side.

    zones: the only zones to take, each with a layer it has copper on; None: all of them, and stop when one is not
    filled. Drawings without a net count as one net of their own.
    """
    out: Copper = {}
    for name, _item, layer, shape in pieces_of(board, zones):
        out.setdefault(name, both_sides())[layer].Append(shape)
    for shapes in out.values():
        for shape in shapes.values():
            shape.Simplify()
    return out


def plated(item: Any) -> bool:
    """Return True for a pad with a plated hole: its wall is copper on both sides, also past the pad."""
    import pcbnew
    return isinstance(item, pcbnew.PAD) and item.GetAttribute() == pcbnew.PAD_ATTRIB_PTH and item.HasHole()


def bare_hole(pad: Any) -> bool:
    """Return True for an unplated hole without copper round it, which KiCad keeps as a pad."""
    import pcbnew
    return bool(pad.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH and pad.GetSizeX() <= pad.GetDrillSizeX()
                and pad.GetSizeY() <= pad.GetDrillSizeY())


def cut_area(board: Any) -> Any:
    """Return where copper stays: the board without its cut-outs. Unplated holes stay: a pad may lie round one."""
    import pcbnew
    area = pcbnew.SHAPE_POLY_SET()
    board.GetBoardPolygonOutlines(area, False, None, False, False)
    return area


def trimmed(area: Any, shape: Any) -> Any:
    """Return what of a copper shape is on the board (area: see cut_area); the rest is milled away.

    Left there it would be measured from a place no way over the board leads to, and seem far from everything.
    """
    off = less(shape, area)
    return less(shape, off) if off.OutlineCount() else shape   # untouched as a rule, to the last corner


def outline(board: Any) -> Any:
    """Return the board's area: its outline without the cut-outs and unplated holes; stop unless it is one board."""
    import pcbnew
    whole = pcbnew.SHAPE_POLY_SET()
    if not board.GetBoardPolygonOutlines(whole, False, None, False, True):
        raise BoardError("the board outline is not closed")
    if whole.OutlineCount() != 1:
        raise BoardError(f"{whole.OutlineCount()} separate boards in the file: only one can be measured")
    return whole


def apart(a: Any, b: Any, grow: float) -> bool:
    """Return True if the boxes round two shapes already show that they are further apart than grow (mm)."""
    import pcbnew
    return not (a.OutlineCount() and b.OutlineCount() and a.BBox(pcbnew.FromMM(grow)).Intersects(b.BBox()))


def grown(shape: Any, grow: float) -> Any:
    """Return a shape grown by grow (mm) on every side; slow for a big pour."""
    import pcbnew
    wide = pcbnew.SHAPE_POLY_SET(shape)
    wide.Inflate(pcbnew.FromMM(grow), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, ARC)
    return wide


def common(a: Any, b: Any) -> Any:
    """Return what two shapes have in common."""
    import pcbnew
    out = pcbnew.SHAPE_POLY_SET(a)
    out.BooleanIntersection(b)
    return out


def less(a: Any, b: Any) -> Any:
    """Return what of shape a lies outside b."""
    import pcbnew
    out = pcbnew.SHAPE_POLY_SET(a)
    out.BooleanSubtract(b)
    return out


def meet(a: Any, b: Any, grow: float) -> Any:
    """Return the part of b closer than grow (mm) to a."""
    import pcbnew
    return pcbnew.SHAPE_POLY_SET() if apart(a, b, grow) else common(grown(a, grow), b)


def spots(shape: Any) -> list[Any]:
    """Return the separate pieces of a shape, with their holes: the copper of another net may stand in one."""
    import pcbnew
    out = []
    for i in range(shape.OutlineCount()):
        piece = pcbnew.SHAPE_POLY_SET(shape.Outline(i))
        for k in range(shape.HoleCount(i)):
            piece.AddHole(shape.Hole(i, k), 0)
        out.append(piece)
    return out


def close_pieces(copper: Mapping[Key, Sides]) -> Callable[[Key, Key, int, float], list[Any]]:
    """Return a function that gives the pieces of net b closer than some mm to net a on a layer: (a, b, layer, mm).

    Growing a big pour is what takes the time in this check, so it is never grown whole for a simpler net. That one is
    grown first: mostly nothing of the pour is near it, and what is near is all that can be closer than asked. Each net
    is grown whole once per distance at most.
    """
    @functools.lru_cache(maxsize=GROWN)
    def wide(net: Key, layer: int, grow: float) -> Any:
        return grown(copper[net][layer], grow)

    def close(a: Key, b: Key, layer: int, grow: float) -> list[Any]:
        one, two = copper[a][layer], copper[b][layer]
        if apart(one, two, grow):
            return []
        if two.TotalVertices() < one.TotalVertices():
            near = common(wide(b, layer, grow + SPARE), one)
            return spots(common(grown(near, grow), two)) if near.OutlineCount() else []
        return spots(common(wide(a, layer, grow), two))
    return close


def distance(a: Any, b: Any, most: float) -> tuple[float, Any]:
    """Return the gap (mm, to SLACK, never too large) between two shapes known to be closer than most, and where it is.

    The place is the middle of what of b is that close to a; of several such pieces, the first from the left.
    """
    a = common(surface.around(b, most), a)   # the rest can't be the nearest, and growing a whole pour is slow
    low, high, near = 0.0, most, b
    while high - low > SLACK:
        mid = (low + high) / 2
        if (found := meet(a, b, mid)).OutlineCount():
            high, near = mid, found
        else:
            low = mid
    return low, min((piece.BBox().Centre() for piece in spots(near)), key=lambda at: (at.x, at.y))


def pads_of(board: Any, refs: Iterable[str], grow: float = SPARE) -> dict[str, Copper]:
    """Return the pads of some parts as copper per part, grown by a hair (grow, mm): then copper_of()'s lies inside.

    By net, a pad without one under name_of(). Parts of the same reference count as one: no rule can tell them apart.
    """
    import pcbnew
    layers = (pcbnew.F_Cu, pcbnew.B_Cu)
    out: dict[str, Copper] = {ref: {} for ref in refs}
    for part in board.GetFootprints():
        for pad in part.Pads() if drawings.ref_of(part) in out else ():
            if not bare_hole(pad):
                own = out[drawings.ref_of(part)].setdefault(name_of(pad), both_sides())
                for layer in layers:
                    if plated(pad):
                        pad.TransformHoleToPolygon(own[layer], pcbnew.FromMM(grow), ARC, pcbnew.ERROR_OUTSIDE)
                    if pad.IsOnLayer(layer):
                        pad.TransformShapeToPolygon(own[layer], layer, pcbnew.FromMM(grow), ARC, pcbnew.ERROR_OUTSIDE)
    return out


def split(one: Any, two: Any, parts: Sequence[tuple[str, Any, Any]]) -> Iterator[tuple[Any, Any, str]]:
    """Yield two shapes of different nets as pairs to measure: a part's pads with each other, then all the rest.

    parts: each a name and its pads of the first and of the second net. Only its pads may use a part's own rule: a
    track or a pour that joins one, or another part's pad beside it, is copper like any other.
    """
    for k, (ref, first, second) in enumerate(parts):
        own, other = common(first, one), common(second, two)
        if own.OutlineCount() and other.OutlineCount():
            yield own, other, ref
            yield from split(one, less(two, second), parts[k + 1:])
            yield from split(less(one, first), other, parts[k + 1:])
            return
    yield one, two, ""


def in_rules(net: str) -> str:
    """Return the net name a rule sees: empty for copper without a net."""
    return "" if net.startswith(NO_NET) else net
