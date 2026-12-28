"""Find the nets that the board's own copper zones join, so that the router can leave them to those (needs pcbnew)."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from creepaware._internal import drawings
from creepaware._internal.board_model import LAYERS, Board, islands
from creepaware._internal.geometry import Pt, ends_of


def pours(board: Any) -> list[Any]:
    """Return the board's copper zones without the teardrops."""
    return [z for z in drawings.zones(board) if not z.GetIsRuleArea() and not z.IsTeardropArea()]


def zone_nets(board: Any, model: Board) -> dict[str, bool]:
    """Return {net: whether its zones join every pad of it} for the nets with a copper zone and two pads or more.

    Judged by the outlines as drawn, with the tracks and vias already on the board: whether the filled copper really
    gets to every pad shows only after filling. Zones that only touch each other count as apart. Teardrops, which KiCad
    keeps as small zones, are part of a track and don't count.
    """
    pads: dict[str, list[int]] = {}
    for i, pad in enumerate(model.pads):
        pads.setdefault(pad.net, []).append(i)
    drawn: dict[str, list[Any]] = {}
    for zone in pours(board):
        if zone.GetNetname() and len(pads.get(zone.GetNetname(), ())) > 1:
            drawn.setdefault(zone.GetNetname(), []).append(zone)
    if not drawn:
        return {}
    laid = [isl for isl in islands(model) if isl.laid[0].net in drawn]
    return {net: _joins(zones, model, pads[net], [isl for isl in laid if isl.laid[0].net == net])
            for net, zones in sorted(drawn.items())}


def _joins(zones: Iterable[Any], model: Board, pads: list[int], laid: list[Any]) -> bool:
    """Return whether the outlines of zones and the pieces of track laid hang all the pads of one net together."""
    import pcbnew
    # each group: things that are joined, a pad by its number and a piece of track by -1, -2, ...
    groups = [{*isl.pads, ~k} for k, isl in enumerate(laid)]

    def inside(outline: Any, k: int, at: Pt) -> bool:
        return bool(outline.Contains(pcbnew.VECTOR2I(*(pcbnew.FromMM(v) for v in at)), k))

    for zone in zones:
        outline = zone.Outline()
        for k in range(outline.OutlineCount()):
            for side in LAYERS:
                if not zone.IsOnLayer((pcbnew.F_Cu, pcbnew.B_Cu)[side]):
                    continue
                groups.append(
                    {i for i in pads if side in model.pads[i].layers
                     and inside(outline, k, (model.pads[i].x, model.pads[i].y))}
                    | {~n for n, isl in enumerate(laid)
                       if any(side in ob.layers and any(inside(outline, k, at) for at in ends_of(ob.shape))
                              for ob in isl.laid)})
    whole = {pads[0]}
    while more := [g for g in groups if g & whole and not g <= whole]:
        whole = whole.union(*more)
    return whole.issuperset(pads)
