"""Draw a planned pour into a KiCad board, and fill it so that every pad gets enough thermal spokes (needs pcbnew)."""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from creepaware._internal import gap_check
from creepaware._internal.board_files import load_board
from creepaware._internal.board_model import LAYERS
from creepaware._internal.drawings import ref_of
from creepaware._internal.errors import BoardError
from creepaware._internal.geometry import Polygon
from creepaware._internal.own_pours import pours
from creepaware._internal.pour_plan import MIN_PIECE, Plan
from creepaware._internal.pour_shape import pieces, shape_of
from creepaware._internal.sigroute import Router
from creepaware._internal.smooth_edges import Circle

SIDES = ("top", "bottom")
MIN_THICK = 0.25   # mm, the zones' own minimum width: far below the neck, so KiCad's fill keeps every neck
# Degrees tried in turn for the spokes of a pad that gets too few: each costs a fill of the board
TURNS = (15.0, 30.0, 0.0, 60.0, 75.0, 45.0)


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


def weak_pads(report: dict[str, Any]) -> set[str]:
    """Return the ids of what KiCad's DRC names for too few thermal spokes, or for no connection.

    A pad without any spoke is only the latter.
    """
    named = [v for v in report.get("violations", []) if v.get("type") == "starved_thermal"]
    return {str(item.get("uuid")) for v in named + report.get("unconnected_items", []) for item in v.get("items", [])}


def _touch(zone: Any, pad: Any) -> bool:
    """Return whether a zone's outline and a pad share a place on a copper layer."""
    return any(pad.IsOnLayer(layer) and zone.Outline().Collide(pad.GetEffectiveShape(layer))
               for layer in zone.GetLayerSet().CuStack())


def _turn(pcb: Path, angles: dict[str, float]) -> None:
    """Set the angle (degrees) of the thermal spokes of these pads of a board file."""
    board = load_board(pcb)
    for pad in board.GetPads():
        if (key := pad.m_Uuid.AsString()) in angles:
            pad.SetThermalSpokeAngleDegrees(angles[key])
    if not board.Save(str(pcb)):   # KiCad raises nothing
        raise BoardError(f"KiCad could not write {pcb}")


def fill(pcb: Path, net: str) -> tuple[dict[str, Any], dict[str, float]]:
    """Fill the zones of a board file, turning the thermal spokes of net's pads in a zone of it that get too few.

    Return KiCad's last DRC report and {pad: degrees} of those turned. A pad keeps the first angle KiCad is content
    with; one that no angle helps keeps its own, and stays in the report.
    """
    own, names = {}, {}
    board = load_board(pcb)   # kept: its pads go with it
    zones = [z for z in pours(board) if z.GetNetname() == net]
    for pad in board.GetPads():
        if pad.GetNetname() == net and any(_touch(zone, pad) for zone in zones):
            key = pad.m_Uuid.AsString()
            own[key] = pad.GetThermalSpokeAngleDegrees()
            names[key] = f"{ref_of(pad.GetParentFootprint())}.{pad.GetNumber()}"
    report = gap_check.fill(pcb)
    left: dict[str, list[float]] = {}
    turned: dict[str, float] = {}
    while weak := sorted(weak_pads(report) & set(own)):
        for key in weak:
            left.setdefault(key, [angle for angle in TURNS if angle != own[key]])
        turn = {key: left[key].pop(0) if left[key] else own[key] for key in weak}
        turn = {key: angle for key, angle in turn.items() if turned.get(key, own[key]) != angle}
        if not turn:
            break
        _turn(pcb, turn)
        turned |= turn
        report = gap_check.fill(pcb)
    # KiCad fits its teardrops to a changed pour only in the next fill: without it old ones stay that come too close
    report = gap_check.fill(pcb)
    return report, {names[key]: angle for key, angle in turned.items() if angle != own[key]}
