"""Make random boards for the router: parts, pads, cut-outs, net classes and rules of every kind it reads.

A board is made so that it breaks none of its rules before it is routed: what KiCad's DRC finds afterwards, the tracks
did. The same seed gives the same board.
"""
from __future__ import annotations

import json
import math
import random
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pcbnew

CORNER = 50.0             # mm, the board's place on the sheet, both ways
MAINS = ("LIVE", "NEUTRAL", "SWITCHED")
LOW = (*(f"N{i}" for i in range(1, 15)), "GND", "+5V", "BUS[0]")
QUIET = 0.9               # mm, the widest gap a rule asks between low-voltage nets (rule "quiet net")
TRIES = 400               # places tried for a part before it is left out


def mm(x: float, y: float) -> Any:
    """Return a place or size in mm as KiCad takes it."""
    return pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))


@dataclass
class Gaps:
    """The distances a board asks for, in mm."""

    low: float            # between low-voltage nets
    mains: float          # between mains nets
    apart: float          # between mains and low voltage, along the surface
    air: float            # the same through the air
    edge: float
    hole: float
    holes: float          # hole to hole


@dataclass
class Sheet:
    """A board being made, with the boxes (x0, y0, x1, y1, mains) already taken."""

    rng: random.Random
    gaps: Gaps
    width: float
    height: float
    board: Any = field(default_factory=pcbnew.BOARD)
    taken: list[tuple[float, float, float, float, bool]] = field(default_factory=list)

    def place(self, w: float, h: float, mains: bool) -> tuple[float, float] | None:
        """Return the middle of a free place for a w x h box far enough from the others, or None."""
        side = self.gaps.edge + 0.6
        if w + 2 * side > self.width or h + 2 * side > self.height:
            return None
        for _ in range(TRIES):
            x = round(self.rng.uniform(side + w / 2, self.width - side - w / 2), 3)
            y = round(self.rng.uniform(side + h / 2, self.height - side - h / 2), 3)
            if all(self._clear((x - w / 2, y - h / 2, x + w / 2, y + h / 2), mains, box) for box in self.taken):
                self.taken.append((x - w / 2, y - h / 2, x + w / 2, y + h / 2, mains))
                return CORNER + x, CORNER + y
        return None

    def _clear(self, a: tuple[float, float, float, float], mains: bool,
               b: tuple[float, float, float, float, bool]) -> bool:
        gap = 0.4 + (max(self.gaps.apart, self.gaps.air) if mains != b[4] else self.gaps.mains if mains
                     else QUIET)
        return math.hypot(max(a[0] - b[2], b[0] - a[2], 0.0), max(a[1] - b[3], b[1] - a[3], 0.0)) > gap

    def net(self, name: str) -> Any:
        """Return a net of the board, made when it is new."""
        if self.board.FindNet(name) is None:
            self.board.Add(pcbnew.NETINFO_ITEM(self.board, name))
        return self.board.FindNet(name)


def _pad(sheet: Sheet, part: Any, at: tuple[float, float], size: tuple[float, float], net: str, through: bool) -> None:
    """Add a pad to part: at from its middle, of a random shape no larger than size."""
    rng, pad = sheet.rng, pcbnew.PAD(part)
    pad.SetNumber(str(len(part.Pads()) + 1))
    w, h = size
    shape = rng.choice([pcbnew.PAD_SHAPE_CIRCLE, pcbnew.PAD_SHAPE_RECT, pcbnew.PAD_SHAPE_ROUNDRECT,
                        pcbnew.PAD_SHAPE_OVAL])
    if shape == pcbnew.PAD_SHAPE_CIRCLE:
        w = h = min(w, h)
    pad.SetShape(shape)
    pad.SetSize(mm(w, h))
    if through:
        pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
        drill = round(min(w, h) * rng.uniform(0.4, 0.6), 2)
        slot = w > 1.4 * h and rng.random() < 0.5   # an oval hole
        if slot:
            pad.SetDrillShape(pcbnew.PAD_DRILL_SHAPE_OBLONG)
        pad.SetDrillSize(mm(drill + (w - h if slot else 0.0), drill))
        pad.SetLayerSet(pcbnew.PAD.PTHMask())
    else:
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pcbnew.PAD.SMDMask())
    pad.SetPosition(part.GetPosition() + mm(*at))
    pad.SetNet(sheet.net(net))
    part.Add(pad)


def _part(sheet: Sheet, ref: str, mains: bool) -> None:
    """Put a random part on the board where there is room: a two-pin one, a chip, a header; turned, maybe below."""
    rng, own = sheet.rng, sheet.gaps.mains if mains else QUIET
    kind = rng.choice(("two", "two", "header") if mains else ("two", "two", "two", "chip", "header"))
    through = kind == "header" or (kind == "two" and rng.random() < (0.7 if mains else 0.25))
    w, h = (rng.uniform(1.8, 3.2), rng.uniform(1.5, 2.2)) if through else (rng.uniform(0.7, 1.8), rng.uniform(0.7, 1.8))
    if mains:
        w, h = w + 0.4, h + 0.4
    if through:
        own = max(own, sheet.gaps.holes, sheet.gaps.hole)
    places: list[tuple[float, float]]
    if kind == "two":
        step = w + own + rng.uniform(0.1, 3.0)
        places = [(-step / 2, 0.0), (step / 2, 0.0)]
    elif kind == "header":
        step = max(h, 2.0) + own + rng.uniform(0.1, 0.6)
        places = [(0.0, step * i) for i in range(rng.randint(2, 3 if mains else 6))]
    else:
        pins, step, w, h = rng.randint(3, 8), rng.choice((0.65, 0.8, 1.27)), 1.5, 0.35
        far = rng.uniform(4.0, 6.0)
        places = [(side * far / 2, step * i) for side in (-1, 1) for i in range(pins)]
        if step - h < max(sheet.gaps.low, 0.15):
            return
    low = min(y for _x, y in places)
    high = max(y for _x, y in places)
    places = [(x, y - (low + high) / 2) for x, y in places]
    turn = rng.choice((0.0, 90.0, 180.0, 270.0, rng.uniform(0.0, 360.0)))
    reach_x, reach_y = max(x for x, _y in places) + w / 2, max(y for _x, y in places) + h / 2
    co, si = abs(math.cos(math.radians(turn))), abs(math.sin(math.radians(turn)))
    at = sheet.place(2 * (reach_x * co + reach_y * si), 2 * (reach_x * si + reach_y * co), mains)
    if at is None:
        return
    part = pcbnew.FOOTPRINT(sheet.board)
    part.SetReference(ref)
    part.Reference().SetLayer(pcbnew.F_Fab)
    part.SetPosition(mm(*at))
    nets = MAINS if mains else [n for n in LOW if kind != "chip" or n not in ("N2", "N4")]   # their gap is too wide
    for place in places:
        _pad(sheet, part, place, (w, h), rng.choice(nets), through)
    if rng.random() < 0.3:
        part.Flip(part.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
    part.SetOrientationDegrees(turn)
    sheet.board.Add(part)


def _screw_hole(sheet: Sheet, ref: str) -> None:
    """Put a hole without copper on the board where there is room."""
    d = sheet.rng.uniform(1.0, 3.5)
    at = sheet.place(d + 1.0, d + 1.0, mains=False)
    if at is None:
        return
    part = pcbnew.FOOTPRINT(sheet.board)
    part.SetReference(ref)
    part.Reference().SetLayer(pcbnew.F_Fab)
    part.SetPosition(mm(*at))
    pad = pcbnew.PAD(part)
    pad.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
    pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    pad.SetSize(mm(d, d))
    pad.SetDrillSize(mm(d, d))
    pad.SetLayerSet(pcbnew.PAD.UnplatedHoleMask())
    pad.SetPosition(part.GetPosition())
    part.Add(pad)
    sheet.board.Add(part)


def _draw(sheet: Sheet, kind: Any, start: tuple[float, float], end: tuple[float, float]) -> None:
    line = pcbnew.PCB_SHAPE(sheet.board, kind)
    line.SetStart(mm(*start))
    line.SetEnd(mm(*end))
    line.SetLayer(pcbnew.Edge_Cuts)
    line.SetWidth(pcbnew.FromMM(0.1))
    sheet.board.Add(line)


def _cut_out(sheet: Sheet) -> None:
    """Mill a slot or a round opening where there is room."""
    rng = sheet.rng
    w, h = rng.choice(((1.2, rng.uniform(3, 14)), (rng.uniform(3, 14), 1.2), (3.0, 3.0)))
    room = 2 * sheet.gaps.edge
    at = sheet.place(w + room, h + room, rng.random() < 0.5)
    if at is None:
        return
    if w == h and rng.random() < 0.7:
        _draw(sheet, pcbnew.SHAPE_T_CIRCLE, at, (at[0] + w / 2, at[1]))
    else:
        _draw(sheet, pcbnew.SHAPE_T_RECT, (at[0] - w / 2, at[1] - h / 2), (at[0] + w / 2, at[1] + h / 2))


def _outline(sheet: Sheet) -> None:
    """Draw the board's edge: a rectangle, or one with a notch cut into its top or a corner cut off."""
    w, h, rng = sheet.width, sheet.height, sheet.rng
    corners = [(0.0, 0.0), (w, 0.0), (w, h), (0.0, h)]
    kind = rng.choice(("plain", "notch", "corner"))
    if kind == "notch":
        x, wide, deep = rng.uniform(0.3, 0.6) * w, rng.uniform(1.5, 5.0), rng.uniform(0.2, 0.5) * h
        corners[1:1] = [(x, 0.0), (x, deep), (x + wide, deep), (x + wide, 0.0)]
        edge = sheet.gaps.edge
        sheet.taken.append((x - edge, 0.0, x + wide + edge, deep + edge, False))
    elif kind == "corner":
        cut = rng.uniform(3.0, 8.0)
        corners[2:3] = [(w, h - cut), (w - cut, h)]
        sheet.taken.append((w - cut, h - cut, w, h, False))
    for a, b in zip(corners, (*corners[1:], corners[0]), strict=True):
        _draw(sheet, pcbnew.SHAPE_T_SEGMENT, (CORNER + a[0], CORNER + a[1]), (CORNER + b[0], CORNER + b[1]))


def _areas(sheet: Sheet, pour: bool) -> None:
    """Add an area where no track may run, by chance, and a GND pour on the bottom."""
    rng = sheet.rng
    if rng.random() < 0.35:
        w, h = rng.uniform(2, 8), rng.uniform(2, 8)
        at = sheet.place(w, h, False)
        if at:
            _zone(sheet, (at[0] - w / 2, at[1] - h / 2, at[0] + w / 2, at[1] + h / 2), "")
    if pour and sheet.board.FindNet("GND"):
        _zone(sheet, (CORNER + 1, CORNER + 1, CORNER + sheet.width - 1, CORNER + sheet.height - 1), "GND")


def _zone(sheet: Sheet, box: tuple[float, float, float, float], net: str) -> None:
    zone = pcbnew.ZONE(sheet.board)
    if net:
        zone.SetLayer(pcbnew.B_Cu)
        zone.SetNet(sheet.net(net))
    else:
        zone.SetIsRuleArea(True)
        zone.SetLayerSet(pcbnew.LSET.AllCuMask())
        zone.SetDoNotAllowTracks(True)
        zone.SetDoNotAllowVias(True)
        zone.SetDoNotAllowPads(False)
        zone.SetDoNotAllowFootprints(False)
        zone.SetDoNotAllowZoneFills(True)
    outline = zone.Outline()
    outline.NewOutline()
    for x, y in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])):
        outline.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
    sheet.board.Add(zone)


def keep_some(routed: Path, drawn: Path, seed: int) -> None:
    """Write a routed board with only some of its tracks and vias left, as if drawn by hand: whole nets, or pieces."""
    rng, board = random.Random(seed), pcbnew.LoadBoard(str(routed))  # noqa: S311 (test boards, not crypto)
    share: dict[str, float] = {}   # net -> how much of it stays
    for item in sorted(board.GetTracks(), key=lambda t: (t.GetNetname(), t.GetX(), t.GetY(), t.GetEnd().x, t.GetEnd().y,
                                                         t.GetLayer())):
        if rng.random() >= share.setdefault(item.GetNetname(), rng.choice((0.0, 0.5, 0.8, 1.0))):
            board.Delete(item)
    board.Save(str(drawn))
    for ext in (".kicad_pro", ".kicad_dru"):
        if routed.with_suffix(ext).exists():
            shutil.copyfile(routed.with_suffix(ext), drawn.with_suffix(ext))


def _rules(rng: random.Random, gaps: Gaps, nets: set[str]) -> str:
    """Return custom rules: the mains distances, and some of the other kinds the router reads."""
    pair = "A.NetClass == 'Mains' && B.NetClass"
    text = [] if not nets & set(MAINS) else [f"""(rule "Mains to mains"
  (condition "{pair} == 'Mains' && A.NetName != B.NetName")
  (constraint clearance (min {gaps.mains / 2:.3f}mm))
  (constraint creepage (min {gaps.mains:.3f}mm)))""",
            f"""(rule "Mains to low voltage"
  (condition "{pair} != 'Mains'")
  (constraint clearance (min {gaps.air:.3f}mm))
  (constraint creepage (min {gaps.apart:.3f}mm)))"""]
    more = [
        """(rule "wide on the bottom" (layer B.Cu)
  (condition "A.NetName == 'N1' && A.Type == 'Track'") (constraint track_width (min 0.5mm)))""",
        f"""(rule "quiet net"
  (condition "A.NetName == 'N2' && B.NetName != 'N2'") (constraint clearance (min {rng.uniform(0.3, QUIET):.2f}mm)))""",
        """(rule "big vias"
  (condition "A.Type == 'Via' && A.NetName == 'N3'") (constraint via_diameter (min 1.1mm))
  (constraint hole_size (min 0.5mm)))""",
        f"""(rule "no via in a pad"
  (condition "A.Type == 'Via' && B.Type == 'Pad' && B.Pad_Type == 'SMD'")
  (constraint physical_hole_clearance (min {rng.uniform(0.05, 0.4):.2f}mm)))""",
        f"""(rule "drills"
  (condition "A.Type == 'Via'") (constraint hole_clearance (min {rng.uniform(0.2, 0.5):.2f}mm))
  (constraint hole_to_hole (min {rng.uniform(0.25, 0.7):.2f}mm)))""",
        f"""(rule "off the edge"
  (condition "A.NetClass == 'Mains'") (constraint edge_clearance (min {gaps.edge:.2f}mm)))""",
        f"""(rule "top only" (layer F.Cu)
  (condition "A.NetName == 'N4'") (constraint clearance (min {rng.uniform(0.3, 0.7):.2f}mm)))"""]
    return "\n".join(["(version 1)", *text, *rng.sample(more, rng.randint(0, len(more)))]) + "\n"


def make(path: Path, seed: int) -> None:
    """Write a random board to path, unrouted and its pour unfilled, with its .kicad_pro and .kicad_dru."""
    rng = random.Random(seed)  # noqa: S311 (test boards)
    apart = rng.uniform(2.0, 8.0)
    pour = rng.random() < 0.4   # KiCad fills to the clearance, so with a pour that is as long as the creepage
    gaps = Gaps(low=rng.choice((0.15, 0.2, 0.25)), mains=rng.uniform(1.0, 4.0), apart=apart,
                air=apart * (1.0 if pour else rng.uniform(0.5, 1.0)), edge=rng.choice((0.25, 0.5, 1.0)),
                hole=rng.choice((0.2, 0.25, 0.4)), holes=rng.choice((0.25, 0.5)))
    sheet = Sheet(rng, gaps, rng.uniform(25, 60), rng.uniform(20, 50))
    _outline(sheet)
    for i in range(rng.randint(0, 5)):
        _part(sheet, f"M{i}", mains=True)
    for _ in range(rng.randint(0, 3)):
        _cut_out(sheet)
    for i in range(rng.randint(0, 3)):
        _screw_hole(sheet, f"H{i}")
    for i in range(rng.randint(4, 16)):
        _part(sheet, f"U{i}", mains=False)
    _areas(sheet, pour)
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.board.Save(str(path))
    nets = {pad.GetNetname() for pad in sheet.board.GetPads()}
    via = rng.uniform(0.5, 0.9)
    classes = [{"name": "Default", "clearance": gaps.low, "track_width": rng.choice((0.2, 0.25, 0.35)),
                "via_diameter": round(via, 2), "via_drill": round(via * rng.uniform(0.4, 0.6), 2)},
               {"name": "Mains", "clearance": gaps.low, "track_width": rng.uniform(0.6, 2.0),
                "via_diameter": 1.6, "via_drill": 0.8}]
    least = {"min_clearance": 0.1, "min_copper_edge_clearance": gaps.edge, "min_hole_clearance": gaps.hole,
             "min_hole_to_hole": gaps.holes, "min_track_width": 0.15, "min_via_diameter": 0.4,
             "min_through_hole_diameter": 0.2, "min_via_annular_width": 0.05}
    settings = {"meta": {"filename": path.with_suffix(".kicad_pro").name, "version": 3},
                "board": {"design_settings": {"rules": least}},
                "net_settings": {"meta": {"version": 4}, "classes": classes,
                                 "netclass_patterns": [{"netclass": "Mains", "pattern": net} for net in MAINS]}}
    path.with_suffix(".kicad_pro").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    path.with_suffix(".kicad_dru").write_text(_rules(rng, gaps, nets), encoding="utf-8")


def options(seed: int) -> list[str]:
    """Return random options for creepaware route, to go with the board of this seed."""
    rng = random.Random(-seed - 1)  # noqa: S311 (test boards)
    out = [["--cell", str(rng.choice((0.1, 0.127, 0.2, 0.25, 0.33)))], ["--auto", "--jobs", "1"]][rng.random() < 0.15]
    for chance, more in ((0.5, ["--negotiate"]), (0.4, ["--planes", "0.4"]), (0.2, ["--tries", "2", "--jobs", "1"]),
                         (0.3, ["--order", "2"]), (0.3, ["--neck", "LIVE=0.5", "N1?=0.15"]),
                         (0.3, ["--edge-room"])):
        if rng.random() < chance:
            out += more
    return out
