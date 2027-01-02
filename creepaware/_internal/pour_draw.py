"""Draw a planned pour into a KiCad board: its zones, not filled, and its stitching vias (needs pcbnew)."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from creepaware._internal.areas import Area
from creepaware._internal.board_model import LAYERS
from creepaware._internal.geometry import Polygon, nm
from creepaware._internal.kicad import board as kb
from creepaware._internal.kicad import writer
from creepaware._internal.own_pours import pours
from creepaware._internal.pour_plan import MIN_PIECE, Plan
from creepaware._internal.pour_shape import shape_of
from creepaware._internal.sigroute import Router
from creepaware._internal.smooth_edges import Circle

SIDES = ("top", "bottom")
MIN_THICK = 0.25   # mm, the zones' own minimum width: far below the neck, so KiCad's fill keeps every neck


def draw(board: Any, router: Router, net: str, planned: Plan, rings: Sequence[Polygon],
         limits: Sequence[Area] | None = None) -> int:
    """Add the zones (not filled) and the stitching vias of a planned pour to board; return how many zones.

    rings: the board's outline, then its cut-outs. limits: per layer, what the copper has to stay in.
    """
    dia, drill = router.rules.via(net)
    spots, zones = [router.grid.centre(c) for c in planned.vias], 0
    whole: list[Circle] = [((nm(x), nm(y)), nm(dia) // 2) for x, y in spots]   # no cut of the smoothing goes into a via
    whole += [(v.at, v.width(kb.TOP) // 2) for v in kb.tracks(board) if isinstance(v, kb.Via) and v.net == net]
    # KiCad wants another priority where zones of one net overlap; those of other nets never do: the plan avoids them
    taken = {zone.priority for zone in pours(board) if zone.net == net}
    level = next(n for n in range(len(taken) + 1) if n not in taken)
    for layer in LAYERS:
        limit = limits[layer] if limits else None
        for piece in shape_of(router, net, layer, planned.cells[layer], rings, whole, limit).pieces():
            if piece.size < MIN_PIECE * 1e12:   # nm2
                continue
            writer.add_pour(board, net, layer, piece, f"{net} pour, {SIDES[layer]}", level, MIN_THICK)
            zones += 1
    for spot in spots:
        writer.add_via(board, net, spot, dia, drill)
    return zones
