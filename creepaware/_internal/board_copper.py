"""Read the copper of a KiCad board as areas per net and side, and measure between them (needs pcbnew).

gap_check.py measures with it. Lengths are in mm, coordinates in KiCad's units (nm).
"""
from __future__ import annotations

import functools
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from typing import Any, TypeVar

from creepaware._internal import drawings, surface
from creepaware._internal import kicad_rules as kr
from creepaware._internal.errors import BoardError
from creepaware._internal.geometry import nm
from creepaware._internal.kicad import board as kb
from creepaware._internal.kicad.shapes import Area, side_by_side

SLACK = 0.02         # mm, resolution of the measured gap
ROUND = 0.005        # mm, what the outlines of two round shapes (ARC each, drawn outside) may take off a gap
GROWN = 256          # grown nets kept in memory, see close_pieces()
SPARE = 0.01         # mm, added to a first look that may find too much but nothing too little
ARC = 2000           # nm, how far a polygon may stray from a round shape
NO_NET = "(no net"  # how the names of copper without a net start: a rule sees the empty name
Sides = dict[int, Area]              # by layer
Copper = dict[str, Sides]            # by net
Key = TypeVar("Key", bound=Hashable)  # what the copper is kept by
Zones = list[tuple[kb.Zone, int]]    # each with a layer


def unfilled(zones: Zones) -> list[str]:
    """Return the names of the zones without copper on one of their layers, a part's own with its reference."""
    return sorted({(z.name or z.net) + (f" (of {z.ref})" if z.ref else "") for z, layer in zones
                   if not z.filled(layer)})


def zones_of(board: Any) -> Zones:
    """Return every copper zone with each layer it is on."""
    return [(z, layer) for z in kb.zones(board) if not z.rule_area for layer in kb.LAYERS if z.on(layer)]


def item_of(thing: kb.Item) -> kr.Item:
    """Return a pad, track, via or zone as a rule sees it."""
    if isinstance(thing, kb.Pad):
        hole = thing.drill[0] / 1e6, thing.drill[1] / 1e6
        return kr.Item(thing.net, "Pad", thing.ref, thing.kind == kb.THROUGH, thing.kind, hole)
    if isinstance(thing, kb.Via):
        return kr.Item(thing.net, "Via")
    return kr.Item(thing.net, "Zone" if isinstance(thing, kb.Zone) else "Track", thing.ref, plated=False)


def name_of(thing: kb.Item) -> str:
    """Return the net of a pad, track or via; one without a net gets a name of its own, from its place."""
    return thing.net or "{} at {:.1f}, {:.1f})".format(NO_NET, *(v / 1e6 for v in thing.at))


def pieces_of(board: Any, zones: Zones | None = None) -> Iterator[tuple[str, kr.Item, int, Area]]:
    """Yield each piece of copper: its net, what a rule sees of it, its layer and its shape.

    Pads, tracks, vias, filled zones, text and drawings. Copper without a net has a name that starts with NO_NET, one
    for each pad, track and zone, one for all drawings. zones: see copper_of().
    """
    if zones is None:
        zones = zones_of(board)
    if empty := unfilled(zones):   # its copper would be missing from the check
        raise BoardError(f"zones not filled: {', '.join(empty)}. Use `check --fill`, or fill them in KiCad (press B) "
                         "and save. One that stays empty has no room, joins nothing or belongs to a part (kicad-cli "
                         "doesn't fill those): remove it")
    for thing in [*kb.pads(board), *kb.tracks(board)]:
        name, item = name_of(thing), item_of(thing)
        for layer in kb.LAYERS:
            if shape := _metal(thing, layer):
                yield name, item, layer, shape
    for net, side, shape, part in drawings.on_copper(board):
        item = kr.Item(net, "Graphic", part, plated=False)
        yield net or f"{NO_NET}, text or drawing)", item, kb.LAYERS[side], shape
    yield from poured(zones)


def _metal(thing: kb.Item, layer: int, grow: int = 0) -> Area:
    """Return the copper of a pad, track or via on a layer, the wall of a plated hole included, larger by grow (nm)."""
    found = [thing.hole(grow, ARC)] if isinstance(thing, kb.Pad) and thing.plated else []
    if thing.on(layer):
        found.append(thing.copper(layer, grow, ARC))
    return found[0] if len(found) == 1 else side_by_side(found)


def poured(zones: Zones) -> Iterator[tuple[str, kr.Item, int, Area]]:
    """Yield the copper of filled zones, as pieces_of() does."""
    for zone, layer in zones:
        yield zone.net or f"{NO_NET}, zone {zone.name})", item_of(zone), layer, zone.fill(layer)


def by_side(pieces: Mapping[int, Iterable[Area]]) -> Sides:
    """Return the pieces of copper on each layer as one area each, nothing where there is none."""
    return {layer: side_by_side(pieces.get(layer, ())).merged() for layer in kb.LAYERS}


def copper_of(board: Any, zones: Zones | None = None) -> Copper:
    """Return the copper of every net, joined per side.

    zones: the only zones to take, each with a layer it has copper on; None: all of them, and stop when one is not
    filled. Drawings without a net count as one net of their own.
    """
    found: dict[str, dict[int, list[Area]]] = {}
    for name, _item, layer, shape in pieces_of(board, zones):
        found.setdefault(name, {}).setdefault(layer, []).append(shape)
    return {name: by_side(pieces) for name, pieces in found.items()}


def cut_area(board: Any) -> Area:
    """Return where copper stays: the board without its cut-outs. Unplated holes stay: a pad may lie round one."""
    return kb.area_of(board, holes=False)[0]


def trimmed(area: Area, shape: Area) -> Area:
    """Return what of a copper shape is on the board (area: see cut_area); the rest is milled away.

    Left there it would be measured from a place no way over the board leads to, and seem far from everything.
    """
    off = shape.less(area)
    return shape.less(off) if off else shape   # untouched as a rule, to the last corner


def outline(board: Any) -> Area:
    """Return the board's area: its outline without the cut-outs and unplated holes; stop unless it is one board."""
    whole, closed = kb.area_of(board, holes=True)
    if not closed:
        raise BoardError("the board outline is not closed")
    if len(whole.parts) != 1:
        raise BoardError(f"{len(whole.parts)} separate boards in the file: only one can be measured")
    return whole


def grown(shape: Area, grow: float) -> Area:
    """Return a shape grown by grow (mm) on every side; slow for a big pour."""
    return shape.grown(nm(grow), ARC)


def meet(a: Area, b: Area, grow: float) -> Area:
    """Return the part of b closer than grow (mm) to a."""
    return grown(a, grow).common(b) if a.may_meet(b, nm(grow)) else Area()


def close_pieces(copper: Mapping[Key, Sides]) -> Callable[[Key, Key, int, float], list[Area]]:
    """Return a function that gives the pieces of net b closer than some mm to net a on a layer: (a, b, layer, mm).

    Growing a big pour is what takes the time in this check, so it is never grown whole for a simpler net. That one is
    grown first: mostly nothing of the pour is near it, and what is near is all that can be closer than asked. Each net
    is grown whole once per distance at most.
    """
    @functools.lru_cache(maxsize=GROWN)
    def wide(net: Key, layer: int, grow: float) -> Area:
        return grown(copper[net][layer], grow)

    def close(a: Key, b: Key, layer: int, grow: float) -> list[Area]:
        one, two = copper[a][layer], copper[b][layer]
        if not one.may_meet(two, nm(grow)):
            return []
        if two.corners < one.corners:
            near = wide(b, layer, grow + SPARE).common(one)
            return grown(near, grow).common(two).pieces() if near else []
        return wide(a, layer, grow).common(two).pieces()
    return close


def distance(a: Area, b: Area, most: float) -> tuple[float, tuple[int, int]]:
    """Return the gap (mm, to SLACK, never too large) between two shapes known to be closer than most, and where it is.

    The place is the middle of what of b is that close to a; of several such pieces, the first from the left.
    """
    a = surface.around(b, most).common(a)   # the rest can't be the nearest, and growing a whole pour is slow
    low, high, near = 0.0, most, b
    while high - low > SLACK:
        mid = (low + high) / 2
        if found := meet(a, b, mid):
            high, near = mid, found
        else:
            low = mid
    return low, min(piece.middle for piece in near.pieces())


def pads_of(board: Any, refs: Iterable[str], grow: float = SPARE) -> dict[str, Copper]:
    """Return the pads of some parts as copper per part, grown by a hair (grow, mm): then copper_of()'s lies inside.

    By net, a pad without one under name_of(). Parts of the same reference count as one: no rule can tell them apart.
    """
    found: dict[str, dict[str, dict[int, list[Area]]]] = {ref: {} for ref in refs}
    for part in kb.parts(board):
        for pad in part.pads if part.ref in found else ():
            if not pad.bare_hole:
                own = found[part.ref].setdefault(name_of(pad), {layer: [] for layer in kb.LAYERS})
                for layer in kb.LAYERS:
                    own[layer].append(_metal(pad, layer, nm(grow)))
    return {ref: {net: {layer: side_by_side(pieces) for layer, pieces in sides.items()} for net, sides in nets.items()}
            for ref, nets in found.items()}


def split(one: Area, two: Area, parts: Sequence[tuple[str, Area, Area]]) -> Iterator[tuple[Area, Area, str]]:
    """Yield two shapes of different nets as pairs to measure: a part's pads with each other, then all the rest.

    parts: each a name and its pads of the first and of the second net. Only its pads may use a part's own rule: a
    track or a pour that joins one, or another part's pad beside it, is copper like any other.
    """
    for k, (ref, first, second) in enumerate(parts):
        own, other = first.common(one), second.common(two)
        if own and other:
            yield own, other, ref
            yield from split(one, two.less(second), parts[k + 1:])
            yield from split(one.less(first), other, parts[k + 1:])
            return
    yield one, two, ""


def in_rules(net: str) -> str:
    """Return the net name a rule sees: empty for copper without a net."""
    return "" if net.startswith(NO_NET) else net
