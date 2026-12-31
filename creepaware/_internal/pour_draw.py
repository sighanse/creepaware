"""Draw a planned pour into a KiCad board: its zones, not filled, and its stitching vias (needs pcbnew)."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from creepaware._internal.board_model import LAYERS
from creepaware._internal.geometry import Polygon
from creepaware._internal.own_pours import pours
from creepaware._internal.pour_plan import MIN_PIECE, Plan
from creepaware._internal.pour_shape import pieces, shape_of
from creepaware._internal.sigroute import Router
from creepaware._internal.smooth_edges import Circle

SIDES = ("top", "bottom")
MIN_THICK = 0.25   # mm, the zones' own minimum width: far below the neck, so KiCad's fill keeps every neck


def draw(board: Any, router: Router, net: str, planned: Plan, rings: Sequence[Polygon]) -> int:
    """Add the zones (not filled) and the stitching vias of a planned pour to board; return how many zones.

    rings: the board's outline, then its cut-outs.
    """
    import pcbnew

    grid = router.grid
    dia, drill = (pcbnew.FromMM(size) for size in router.rules.via(net))
    spots = [pcbnew.VECTOR2I(*(pcbnew.FromMM(v) for v in grid.centre(c))) for c in planned.vias]
    whole: list[Circle] = [((p.x, p.y), dia // 2) for p in spots]   # no cut of the smoothing goes into a via
    whole += [((v.GetPosition().x, v.GetPosition().y), v.GetWidth(pcbnew.F_Cu) // 2) for v in board.GetTracks()
              if isinstance(v, pcbnew.PCB_VIA) and v.GetNetname() == net]
    code, zones = board.FindNet(net), 0
    # KiCad wants another priority where zones of one net overlap; those of other nets never do: the plan avoids them
    taken = {zone.GetAssignedPriority() for zone in pours(board) if zone.GetNetname() == net}
    level = next(n for n in range(len(taken) + 1) if n not in taken)
    for layer in LAYERS:
        for piece in pieces(shape_of(router, net, layer, planned.cells[layer], rings, whole)):
            if piece.Area() < MIN_PIECE * 1e12:   # nm2
                continue
            zone = pcbnew.ZONE(board)
            zone.SetLayer((pcbnew.F_Cu, pcbnew.B_Cu)[layer])
            zone.SetNet(code)
            zone.Outline().BooleanAdd(piece)
            zone.SetAssignedPriority(level)
            zone.SetMinThickness(pcbnew.FromMM(MIN_THICK))
            zone.SetLocalClearance(0)     # the outline keeps the distances; the board's rules hold on top
            zone.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
            zone.SetZoneName(f"{net} pour, {SIDES[layer]}")
            board.Add(zone)
            zones += 1
    for spot in spots:
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(spot)
        via.SetWidth(dia)
        via.SetDrill(drill)
        via.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        via.SetNet(code)
        board.Add(via)
    return zones
