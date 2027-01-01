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


def mark_layer(board: Any, name: str) -> int | None:
    """Return one of KiCad's user layers with this name, empty: the one that has it, or else one not in use.

    None when there is none left, or another layer has the name.
    """
    user = [getattr(pcbnew, f"User_{k}") for k in range(1, 46)]
    on = board.GetEnabledLayers()
    if (layer := next((k for k in on.Seq() if board.GetLayerName(k) == name), None)) is not None:
        if layer not in user:
            return None
        for item in [d for d in board.GetDrawings() if d.GetLayer() == layer]:
            board.Delete(item)
        return int(layer)
    if (layer := next((k for k in user if not on.Contains(k)), None)) is None:
        return None
    on.AddLayer(layer)
    board.SetEnabledLayers(on)
    return int(layer) if board.SetLayerName(layer, name) else None


def add_circle(board: Any, layer: int, at: Pt, radius: float, width: float) -> None:
    """Draw a circle on a layer that isn't copper."""
    shape = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_CIRCLE)
    shape.SetCenter(_at(at))
    shape.SetEnd(_at((at[0] + radius, at[1])))
    _draw(board, shape, layer, width)


def add_line(board: Any, layer: int, ends: tuple[Pt, Pt], width: float) -> None:
    """Draw a straight line on a layer that isn't copper."""
    shape = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_SEGMENT)
    shape.SetStart(_at(ends[0]))
    shape.SetEnd(_at(ends[1]))
    _draw(board, shape, layer, width)


def _draw(board: Any, shape: Any, layer: int, width: float) -> None:
    shape.SetLayer(layer)
    shape.SetWidth(nm(width))
    board.Add(shape)


def add_text(board: Any, layer: int, at: Pt, text: str, high: float) -> None:
    """Write a line of text on a layer that isn't copper; at: the middle of its left end."""
    item = pcbnew.PCB_TEXT(board)
    item.SetText(text)
    item.SetPosition(_at(at))
    item.SetLayer(layer)
    item.SetTextSize(_at((high, high)))
    item.SetTextThickness(nm(high * 0.15))
    item.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
    board.Add(item)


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
