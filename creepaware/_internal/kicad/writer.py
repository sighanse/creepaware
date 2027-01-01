"""Add tracks, vias, zones and parts to a KiCad board, or make a new one (needs pcbnew); in mm, side 0 top, 1 bottom."""
from __future__ import annotations

from typing import Any

from creepaware._internal.areas import Area
from creepaware._internal.geometry import Pt, nm
from creepaware._internal.kicad.board import LAYERS
from creepaware._internal.kicad.convert import given
from creepaware._internal.kicad.module import pcbnew


def _at(at: Pt) -> Any:
    return pcbnew.VECTOR2I(nm(at[0]), nm(at[1]))


def _put(board: Any, item: Any, net: str) -> None:
    item.SetNet(board.FindNet(net))
    board.Add(item)


def add_track(board: Any, net: str, side: int, ends: tuple[Pt, Pt], width: float) -> None:
    """Add a straight piece of track."""
    track = pcbnew.PCB_TRACK(board)
    track.SetStart(_at(ends[0]))
    track.SetEnd(_at(ends[1]))
    track.SetWidth(nm(width))
    track.SetLayer(LAYERS[side])
    _put(board, track, net)


def add_via(board: Any, net: str, at: Pt, width: float, drill: float) -> None:
    """Add a via through the board."""
    via = pcbnew.PCB_VIA(board)
    via.SetPosition(_at(at))
    via.SetWidth(nm(width))
    via.SetDrill(nm(drill))
    via.SetLayerPair(*LAYERS)
    _put(board, via, net)


def add_zone(board: Any, net: str, side: int, outline: Area, name: str) -> Any:
    """Add a zone with KiCad's own settings, not filled; return KiCad's object."""
    zone = pcbnew.ZONE(board)
    zone.SetLayer(LAYERS[side])
    zone.Outline().BooleanAdd(given(outline))
    zone.SetZoneName(name)
    _put(board, zone, net)
    return zone


def add_pour(board: Any, net: str, side: int, outline: Area, name: str, priority: int, least: float) -> None:
    """Add a zone whose outline itself keeps the distances, not filled. least: the width below which it is empty."""
    zone = add_zone(board, net, side, outline, name)
    zone.SetAssignedPriority(priority)
    zone.SetMinThickness(nm(least))
    zone.SetLocalClearance(0)     # the board's rules hold on top
    zone.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)


def new_board(x0: float, y0: float, x1: float, y1: float) -> Any:
    """Return an empty board with this box as its outline."""
    board = pcbnew.BOARD()
    edge = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
    edge.SetStart(_at((x0, y0)))
    edge.SetEnd(_at((x1, y1)))
    edge.SetLayer(pcbnew.Edge_Cuts)
    board.Add(edge)
    return board


def add_part(board: Any, ref: str, at: Pt, pads: list[tuple[str, Pt]], size: Pt, drill: float) -> None:
    """Add a part with pads alike, numbered from 1, each given as its net and place; drill 0: no holes."""
    part = pcbnew.FOOTPRINT(board)
    part.SetReference(ref)
    part.Reference().SetLayer(pcbnew.F_Fab)
    part.SetPosition(_at(at))
    for number, (net, place) in enumerate(pads, 1):
        pad = pcbnew.PAD(part)
        pad.SetNumber(str(number))
        pad.SetSize(_at(size))
        pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH if drill else pcbnew.PAD_ATTRIB_SMD)
        pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE if drill else pcbnew.PAD_SHAPE_RECT)
        pad.SetLayerSet(pcbnew.PAD.PTHMask() if drill else pcbnew.PAD.SMDMask())
        if drill:
            pad.SetDrillSize(_at((drill, drill)))
        pad.SetPosition(_at(place))
        if board.FindNet(net) is None:
            board.Add(pcbnew.NETINFO_ITEM(board, net))
        pad.SetNet(board.FindNet(net))
        part.Add(pad)
    board.Add(part)
