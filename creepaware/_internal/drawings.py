"""Read the text, lines and shapes drawn on a board's copper and solder mask layers (needs pcbnew).

On copper they are copper like any other, with or without a net; on a mask layer they are openings that leave the
copper under them bare. The router (board_reader.py) uses both, the distance check (gap_check.py) the copper, so both
see the same copper.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from creepaware._internal.kicad import board as kb
from creepaware._internal.kicad.shapes import Area

# net ("" for none), 0 top or 1 bottom, an area that covers it, reference of the part it is in or ""
Drawing = tuple[str, int, Area, str]


def _outlines(items: list[kb.Drawn], layers: tuple[int, int]) -> Iterator[Drawing]:
    """Yield the visible items that are on one of two layers (top, bottom)."""
    for item in items:
        if item.visible:
            for side, layer in enumerate(layers):
                if item.on(layer) and (shape := item.covered(layer)):
                    yield item.net, side, shape, item.ref


def on_copper(board: Any) -> Iterator[Drawing]:
    """Yield what is drawn on copper, by the board itself and in its parts; only a shape given a net has one."""
    yield from _outlines([*kb.drawings(board), *(item for part in kb.parts(board) for item in part.drawn)], kb.LAYERS)


def bare(board: Any) -> Iterator[Drawing]:
    """Yield the drawn openings in the solder mask, each with the net whose copper may lie bare in it.

    An opening over pads of one net belongs to that net (a bigger bare area round a pad); one over none belongs to no
    net, so nothing may cross it. Left out: openings over pads of several nets (a solder jumper, a row of fine pins),
    which would lock those pads in, and the openings of parts that KiCad lets bridge. KiCad's own check judges those.
    """
    parts = kb.parts(board)
    items = [*kb.drawings(board), *(item for part in parts if not part.mask_bridges for item in part.drawn)]
    pads = [pad for part in parts for pad in part.pads]
    for own, side, shape, ref in _outlines(items, kb.MASKS):
        layer = kb.LAYERS[side]
        nets = {pad.net for pad in pads if pad.on(layer) and pad.near(shape.box) and pad.touches(shape, layer)}
        nets |= {own} - {""}
        if len(nets) < 2:
            yield next(iter(nets), ""), side, shape, ref
