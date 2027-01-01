"""Fill a board so that a pour joins every pad as well as it can: each pin's thermal spokes at their best angle.

KiCad draws four spokes a pad and drops those that meet no copper, so a pad near a pour's edge or a track loses some.
Whether a spoke would end on copper can be read, for each of ANGLES, from the board filled once. fill() turns the pins
to where that promises most, has KiCad fill the board again and counts. What was counted goes before what was promised,
so a pin that got less than it should tries its next best angle or goes back. Better means fewer pads KiCad finds
joined too weakly, then more whole spokes on the pin's weakest layer, then more in all, then more that are cut. A turned
spoke may take the copper a neighbour's ended at: where a pad stays too weak for that, the pins round it go back. It may
also have been all that joined a piece of the pour to the rest: the turned pins near one cut loose go back at once. Pads
of one number on a part are one pin and turn together: a big capacitor has two a leg, so close that the spokes of one
end at the other. Needs pcbnew and kicad-cli.
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creepaware._internal import gap_check, progress
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_copper import item_of
from creepaware._internal.board_files import load_board
from creepaware._internal.drawings import ref_of
from creepaware._internal.errors import BoardError
from creepaware._internal.final_checks import joined_groups
from creepaware._internal.geometry import Pt
from creepaware._internal.own_pours import pours

# Degrees; four spokes look the same every 90. Of angles equally good the first is taken: the tidy ones lead.
ANGLES = tuple(sorted((7.5 * k for k in range(12)), key=lambda a: (a % 45 != 0, a % 15 != 0, a)))
TRIES = 2              # times pins are turned to where more is promised
BACK = 2               # times after that they may go back to where more was counted
NEAR = 5.0             # mm between the middles of two pads whose spokes may be in each other's way, or to loose copper
FULL = 4               # spokes KiCad draws round a pad
RING = (0.4, 0.6)      # part of the gap round a pad where its spokes are counted
WHOLE = 0.9            # part of a spoke's width that must be there for it to count as whole
SOLID = 2.0            # spokes' widths: a wider piece is no spoke, the pad is joined without relief
END = 0.03             # mm past the gap in which a spoke has to find copper
LANDS = 0.55           # part of its width that must find some: about what decides it for KiCad
CUT = 0.1              # less than this part of a spoke's width is no spoke at all
ENOUGH = 2             # spokes on a layer, cut ones too, below which a promised joint counts as weak: KiCad's default


@dataclass(frozen=True)
class Joint:
    """How the pour joins one pad."""

    whole: Mapping[str, int]   # layer: whole spokes
    weak: bool                 # too few spokes for KiCad, or none and not joined
    some: int = 0              # spokes on all layers, cut ones too


@dataclass(frozen=True)
class State:
    """How the board was joined with its pads at these angles."""

    joints: Mapping[str, Joint]    # pad id: how the pour joins it
    angles: Mapping[str, float]
    apart: int                     # groups of the net that are loose from the rest


Known = Mapping[str, Mapping[float, Joint]]   # pad id: {angle: how it is joined there, counted or promised}


def score(joints: Iterable[Joint]) -> tuple[int, int, int, int]:
    """Return how well the pads of a pin are joined; more is better."""
    joints = list(joints)
    each = [n for joint in joints for n in joint.whole.values()]
    return -sum(joint.weak for joint in joints), min(each, default=0), sum(each), sum(joint.some for joint in joints)


def fill(pcb: Path, net: str, book: kr.RuleBook) -> tuple[dict[str, Any], dict[str, float]]:
    """Fill the zones of a board file with the thermal spokes of net's pads in a zone of it at their best angle.

    book: the board's rules, which may set the spokes' size. Return KiCad's last DRC report and {pad: degrees} of those
    turned.
    """
    board = load_board(pcb)   # kept: its pads go with it
    zones = [z for z in pours(board) if z.GetNetname() == net]
    pads = [p for p in board.GetPads() if p.GetNetname() == net and any(_touch(zone, p) for zone in zones)]
    own = {_id(pad): float(pad.GetThermalSpokeAngleDegrees()) for pad in pads}
    pins: dict[str, list[str]] = defaultdict(list)
    for pad in pads:   # pads without a number have nothing to do with each other
        pins[f"{_id(pad.GetParentFootprint())} {pad.GetNumber()}" if pad.GetNumber() else _id(pad)].append(_id(pad))

    report = gap_check.fill(pcb, joints=True)
    now = joints_of(load_board(pcb), report, net, own, book)
    angles: Mapping[str, float] = own
    if any(joint.weak or min(joint.whole.values(), default=FULL) < FULL for joint in now.values()):
        progress.say("looking for better angles for the thermal spokes", stage=True)
        filled = load_board(pcb)
        apart = loose(filled, net)
        before = set[str]().union(*apart)   # no turn is to blame for these
        turns = Turns(list(pins.values()), {_id(p): (p.GetX() / 1e6, p.GetY() / 1e6) for p in pads}, own, now,
                      promised(filled, net, own, book), len(apart))
        while turns.next():
            turn(pcb, turns.angles)
            report = gap_check.fill(pcb, joints=True)
            filled = load_board(pcb)
            now, apart = joints_of(filled, report, net, own, book), loose(filled, net)
            lost = set[str]().union(*apart) - before
            turns.counted(now, len(apart), cut_loose(
                filled, net, [pad for pad, angle in turns.angles.items() if angle != own[pad]], lost) if lost else ())
        angles = turns.best()
        if angles != turns.angles:   # the last turn lost more than it gained
            turn(pcb, angles)
            gap_check.fill(pcb, joints=True)
    # teardrops fit the pour as it was before the last fill
    report = gap_check.settle(pcb) if gap_check.teardrops(load_board(pcb)) else gap_check.judged(pcb)
    names = {_id(pad): f"{ref_of(pad.GetParentFootprint())}.{pad.GetNumber()}" for pad in pads}
    return report, {names[pad]: angle for pad, angle in angles.items() if angle != own[pad]}


class Turns:
    """Which pads to turn next, by what was promised and what was counted so far."""

    def __init__(self, pins: list[list[str]], places: Mapping[str, Pt], own: Mapping[str, float],
                 now: Mapping[str, Joint], promise: Known, apart: int = 0) -> None:
        """Start with the pads as they are. pins: the ids of each one's pads. places: where the pads are, mm.

        apart: groups of the net that are loose from the rest now.
        """
        self.pins, self.places, self.own, self.promise = pins, places, own, promise
        self.angles: Mapping[str, float] = own
        self.seen: dict[str, dict[float, Joint]] = {pad: {} for pad in own}   # how each was joined where it has been
        self.states: list[State] = []
        self.held: set[str] = set()   # pads that went back for a neighbour's sake, or for copper they had cut loose
        self.cut: set[str] = set()    # pads whose last turn cut copper loose
        self.counted(now, apart)

    def counted(self, now: Mapping[str, Joint], apart: int = 0, cut: Iterable[str] = ()) -> None:
        """Take in how the pads are joined at the angles they have, and which of them cut copper loose there."""
        self.states.append(State(now, self.angles, apart))
        self.cut = set(cut)
        for pad, joint in now.items():
            self.seen[pad][self.angles[pad]] = joint

    def next(self) -> bool:
        """Set the angles to try next; return False when there is nothing left to try."""
        done = len(self.states) - 1
        if done == TRIES + BACK:
            return False
        trying = done < TRIES
        loose = [pin for pin in self.pins if not self.cut.isdisjoint(pin)]
        self.held.update(*loose)
        known = {pad: {**self.promise[pad], **seen} for pad, seen in self.seen.items()} if trying else self.seen
        more = best([pin for pin in self.pins if self.held.isdisjoint(pin)], self.angles, known)
        if not trying:
            first, now = self.states[0].joints, self.states[-1].joints
            for lost in (pad for pad in now if now[pad].weak and not first[pad].weak and pad not in more):
                more |= self._back(lost)
        self.angles = {**self.angles, **more, **{pad: self.own[pad] for pin in loose for pad in pin}}
        return self.angles != self.states[-1].angles

    def _back(self, lost: str) -> dict[str, float]:
        """Return the first angles of the pins near a pad, its own too, and hold them there."""
        near = [pin for pin in self.pins if any(math.dist(self.places[lost], self.places[pad]) < NEAR for pad in pin)]
        self.held.update(*near)
        return {pad: self.own[pad] for pin in near for pad in pin}

    def best(self) -> Mapping[str, float]:
        """Return the angles at which the board as a whole was joined best, the first of equals.

        Copper cut loose counts before any joint: no number of spokes makes up for it.
        """
        def total(state: State) -> tuple[int, int, int]:
            joints = state.joints.values()
            return -state.apart, -sum(j.weak for j in joints), sum(n for j in joints for n in j.whole.values())
        return max(self.states, key=total).angles


def best(pins: Iterable[Sequence[str]], angles: Mapping[str, float], known: Known) -> dict[str, float]:
    """Return {pad: angle} for the pads of the pins (each the ids of its pads) that gain by turning from angles."""
    out: dict[str, float] = {}
    for pads in pins:
        def at(angle: float, pads: Sequence[str] = pads) -> tuple[int, int, int, int]:
            return score(known[pad][angle] for pad in pads)

        shared = [angle for angle in known[pads[0]] if all(angle in known[pad] for pad in pads)]
        if shared and at(top := max(shared, key=at)) > score(known[pad][angles[pad]] for pad in pads):
            out |= dict.fromkeys(pads, top)
    return out


def turn(pcb: Path, angles: Mapping[str, float]) -> None:
    """Set the angle (degrees) of the thermal spokes of these pads of a board file; its fill stays as it was."""
    board = load_board(pcb)
    for pad in board.GetPads():
        if (key := _id(pad)) in angles:
            pad.SetThermalSpokeAngleDegrees(angles[key])
    if not board.Save(str(pcb)):   # KiCad raises nothing
        raise BoardError(f"KiCad could not write {pcb}")


def joints_of(board: Any, report: dict[str, Any], net: str, pads: Iterable[str], book: kr.RuleBook) -> dict[str, Joint]:
    """Return how a zone of net joins each of these pads of a filled board; report: what KiCad's DRC says of it.

    An unconnected item names a pad on either side of what is missing, so one that has spokes may be there for the
    other's sake. A pad joined without relief counts as having every spoke: it can't gain by turning.
    """
    def named(faults: Iterable[dict[str, Any]]) -> set[str]:
        return {str(item.get("uuid")) for v in faults for item in v.get("items", [])}

    starved = named(v for v in report.get("violations", []) if v.get("type") == "starved_thermal")
    apart = named(report.get("unconnected_items", []))
    whole: dict[str, dict[str, int]] = {pad: {} for pad in pads}
    some = dict.fromkeys(whole, 0)
    for key, pad, layer, zones in _in_pour(board, net, whole):
        widths: list[float] = []
        for zone in zones:
            gap, width = relief(pad, zone, book, board.GetLayerName(layer))
            met = _around(pad, layer, RING[0] * gap, RING[1] * gap)
            met.BooleanIntersection(zone.GetFilledPolysList(layer))
            spoke = width * (RING[1] - RING[0]) * gap   # mm2 of a spoke in the ring
            widths += [abs(met.Outline(k).Area()) / 1e12 / spoke for k in range(met.OutlineCount())]
        solid = max(widths, default=0.0) >= SOLID
        whole[key][board.GetLayerName(layer)] = FULL if solid else sum(w >= WHOLE for w in widths)
        some[key] += FULL if solid else sum(w >= CUT for w in widths)
    return {pad: Joint(layers, pad in starved or (pad in apart and not some[pad]), some[pad])
            for pad, layers in whole.items()}


def loose(board: Any, net: str) -> list[set[str]]:
    """Return the ids of the pads, tracks and vias of net that copper doesn't join to most of it, a set per group."""
    things = [pad for pad in board.GetPads() if pad.IsOnCopperLayer()] + list(board.GetTracks())
    board.BuildConnectivity()
    groups = joined_groups(board.GetConnectivity(), [thing for thing in things if thing.GetNetname() == net])
    return [{_id(thing) for thing in group} for group in sorted(groups, key=len)[:-1]]


def cut_loose(board: Any, net: str, moved: Iterable[str], lost: set[str]) -> set[str]:
    """Return those of the pads moved (turned) that may have cut loose what is lost: these, and the pads near them.

    lost: pads, tracks and vias, of loose(). Near is NEAR from the pad to a piece of the filled pour that they lie in: a
    spoke can carry a narrow bridge of the pour beside the pad, and both are gone when it turns.
    """
    pieces: dict[int, list[Any]] = defaultdict(list)
    zones = [zone for zone in pours(board) if zone.GetNetname() == net]
    for thing in (t for t in (*board.GetPads(), *board.GetTracks()) if _id(t) in lost):
        for layer in thing.GetLayerSet().CuStack():
            shape = thing.GetEffectiveShape(layer)
            pieces[layer] += [piece for zone in zones if zone.IsOnLayer(layer)
                              for piece in _pieces(zone.GetFilledPolysList(layer)) if piece.Collide(shape)]
    return {key for key, pad, layer, _zones in _in_pour(board, net, moved) if key in lost or any(
        piece.Collide(pad.GetEffectiveShape(layer), round(NEAR * 1e6)) for piece in pieces[layer])}


def _pieces(copper: Any) -> Iterator[Any]:
    """Yield each piece of a KiCad shape as a shape of its own, with its holes."""
    import pcbnew

    for k in range(copper.OutlineCount()):
        piece = pcbnew.SHAPE_POLY_SET(copper.Outline(k))
        for h in range(copper.HoleCount(k)):
            piece.AddHole(copper.Hole(k, h), 0)
        yield piece


def promised(board: Any, net: str, pads: Iterable[str], book: kr.RuleBook) -> dict[str, dict[float, Joint]]:
    """Return how each of these pads would be joined at each of ANGLES, by where its spokes end on this filled board."""
    parts: dict[str, dict[float, dict[str, list[float]]]] = {pad: {angle: {} for angle in ANGLES} for pad in pads}
    for key, pad, layer, zones in _in_pour(board, net, parts):
        ends = []
        for zone in zones:
            gap, width = relief(pad, zone, book, board.GetLayerName(layer))
            copper = _around(pad, layer, gap, gap + END)
            copper.BooleanIntersection(zone.GetFilledPolysList(layer))
            ends.append((copper, width))
        for angle in ANGLES:
            parts[key][angle][board.GetLayerName(layer)] = [
                part for copper, width in ends for part in _landing(pad, layer, copper, width, angle)]

    def joint(layers: dict[str, list[float]]) -> Joint:
        some = [sum(part >= CUT for part in found) for found in layers.values()]
        return Joint({name: sum(part >= LANDS for part in found) for name, found in layers.items()},
                     any(n < ENOUGH for n in some), sum(some))

    return {pad: {angle: joint(layers) for angle, layers in at.items()} for pad, at in parts.items()}


def _landing(pad: Any, layer: int, copper: Any, width: float, angle: float) -> list[float]:
    """Return the part of the width of each spoke of a pad at this angle that ends on the copper given."""
    import pcbnew

    middle, half, box = pad.ShapePos(layer), pcbnew.FromMM(width / 2), copper.BBox()
    box.Merge(middle)   # the copper may be one small piece on one side
    far = 2 * (box.GetWidth() + box.GetHeight())
    start, out = math.radians(angle) + pad.GetOrientation().AsRadians(), []
    for k in range(FULL):
        ux, uy = math.cos(start + k * math.tau / FULL), -math.sin(start + k * math.tau / FULL)   # KiCad's y goes down
        spoke = pcbnew.SHAPE_POLY_SET()
        spoke.NewOutline()
        for along, side in ((0, -half), (far, -half), (far, half), (0, half)):
            spoke.Append(int(middle.x + ux * along - uy * side), int(middle.y + uy * along + ux * side))
        spoke.BooleanIntersection(copper)
        out.append(spoke.Area() / 1e12 / (width * END))
    return out


def relief(pad: Any, zone: Any, book: kr.RuleBook, layer: str) -> tuple[float, float]:
    """Return the gap round a pad in a zone and the width of its spokes (mm), from where KiCad takes them.

    That is the pad's own setting, else the last rule that fits, else the zone's.
    """
    import pcbnew

    a, b = item_of(pad), item_of(zone)

    def size(own: int | None, kind: str, default: int) -> float:
        rule = None if own is not None else book.relief(kind, a, b, layer)
        return rule if rule is not None else float(pcbnew.ToMM(default if own is None else own))

    gap = size(pad.GetLocalThermalGapOverride(), "thermal_relief_gap", zone.GetThermalReliefGap())
    width = size(pad.GetLocalThermalSpokeWidthOverride(), "thermal_spoke_width", zone.GetThermalReliefSpokeWidth())
    least = 0.001   # mm: a gap or width of 0 has no spokes to count, and must not divide by 0
    return max(gap, least), max(width, float(pcbnew.ToMM(zone.GetMinThickness())), least)


def _id(thing: Any) -> str:
    """Return the id that tells a pad or part of a board from all others."""
    return str(thing.m_Uuid.AsString())


def _touch(zone: Any, pad: Any) -> bool:
    """Return whether a zone's outline and a pad share a place on a copper layer."""
    return any(pad.IsOnLayer(layer) and zone.Outline().Collide(pad.GetEffectiveShape(layer))
               for layer in zone.GetLayerSet().CuStack())


def _in_pour(board: Any, net: str, pads: Iterable[str]) -> Iterator[tuple[str, Any, int, list[Any]]]:
    """Yield the id of each of these pads, the pad, and each layer where it lies in zones of net, with those zones."""
    zones, wanted = [z for z in pours(board) if z.GetNetname() == net], set(pads)
    for pad in board.GetPads():
        if (key := _id(pad)) in wanted:
            for layer in pad.GetLayerSet().CuStack():
                if around := [z for z in zones if z.IsOnLayer(layer) and _touch(z, pad)]:
                    yield key, pad, layer, around


def _around(pad: Any, layer: int, near: float, far: float) -> Any:
    """Return all that is between near and far (mm) from a pad on a layer, as one KiCad shape."""
    import pcbnew

    inner, out = pcbnew.SHAPE_POLY_SET(), pcbnew.SHAPE_POLY_SET()
    for shape, by in ((inner, near), (out, far)):
        pad.TransformShapeToPolygon(shape, layer, pcbnew.FromMM(by), pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
    out.BooleanSubtract(inner)
    return out
