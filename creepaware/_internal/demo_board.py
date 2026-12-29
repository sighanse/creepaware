"""Write a small invented board to try the router and the distance check on (needs pcbnew).

A relay switches a mains load from a 12 V input: three mains nets on the left, the low-voltage side with its GND pour
on the right. It is made up for the tools and their tests, not a circuit to build.

  python creepaware demo                                 # out/demo/demo.kicad_pcb with its net classes and rules
  python creepaware route out/demo/demo.kicad_pcb --out out/demo/routed.kicad_pcb --planes --poured
  python creepaware demo --fill out/demo/routed.kicad_pcb  # fill the GND pour round the tracks
  python creepaware check out/demo/routed.kicad_pcb          # none too close

--close draws the pour nearer the mains side: KiCad fills it to the 5 mm clearance, so only the creepage rule (6.4 mm)
is broken, and gap_check.py finds it.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creepaware._internal import BESIDE
from creepaware._internal.errors import BoardError, as_exit
from creepaware._internal.gap_check import settle

OUT = BESIDE / "out" / "demo" / "demo.kicad_pcb"
CORNER = (50.0, 40.0)        # mm, the board's place on the sheet
SIZE = (80.0, 60.0)          # mm
POUR_X, CLOSE_X = 36.0, 28.0   # mm from the left, where the GND pour starts: far enough, and too near (--close)
MAINS = ("LINE", "NEUTRAL", "LINE_SW")
CLASSES = [
    {"name": "Default", "clearance": 0.2, "track_width": 0.3, "via_diameter": 0.8, "via_drill": 0.4},
    {"name": "Mains", "clearance": 0.2, "track_width": 2.0, "via_diameter": 1.6, "via_drill": 0.8}]
RULES = """(version 1)
(rule "Mains to mains"
  (condition "A.NetClass == 'Mains' && B.NetClass == 'Mains' && A.NetName != B.NetName")
  (constraint clearance (min 2.5mm))
  (constraint creepage (min 3.0mm)))
(rule "Mains to low voltage"
  (condition "A.NetClass == 'Mains' && B.NetClass != 'Mains'")
  (constraint clearance (min 5.0mm))
  (constraint creepage (min 6.4mm)))
(rule "C1 own pads"
  (condition "A.memberOfFootprint('C1') && B.memberOfFootprint('C1')")
  (constraint creepage (min 2.5mm)))
"""


@dataclass(frozen=True)
class Part:
    """A part: its place on the board (mm), its pads (net, x, y from there) and their size; drill 0: SMD, on top."""

    ref: str
    x: float
    y: float
    pads: tuple[tuple[str, float, float], ...]
    size: tuple[float, float]
    drill: float = 0.0


PARTS = (
    Part("J1", 8, 10, (("LINE", 0, 0), ("NEUTRAL", 0, 10)), (3.0, 3.0), 1.5),        # mains in
    Part("J2", 8, 38, (("LINE_SW", 0, 0), ("NEUTRAL", 0, 10)), (3.0, 3.0), 1.5),     # load
    Part("C1", 17, 11, (("LINE", 0, 0), ("NEUTRAL", 0, 4.6)), (2.0, 2.0), 0.9),
    Part("R4", 18, 50, (("LINE_SW", 0, 0), ("NEUTRAL", 10, 0)), (2.0, 2.0), 0.9),
    Part("K1", 26, 10, (("LINE", 0, 0), ("LINE_SW", 0, 14), ("+12V", 16, 0), ("COIL", 16, 14)), (2.6, 2.6), 1.3),
    Part("D1", 50, 17, (("+12V", 0, -1.7), ("COIL", 0, 1.7)), (1.2, 1.2)),
    Part("Q1", 52, 28, (("BASE", 1.1, -0.95), ("GND", 1.1, 0.95), ("COIL", -1.1, 0)), (1.2, 0.7)),
    Part("R1", 60, 27, (("BASE", -1.0, 0), ("DRIVE", 1.0, 0)), (1.0, 1.4)),
    Part("R2", 58, 33, (("BASE", 0, -1.0), ("GND", 0, 1.0)), (1.4, 1.0)),
    Part("R3", 52, 42, (("+12V", -1.0, 0), ("LED_A", 1.0, 0)), (1.0, 1.4)),
    Part("D2", 60, 42, (("LED_A", -1.0, 0), ("GND", 1.0, 0)), (1.0, 1.4)),
    Part("J3", 74, 18, (("+12V", 0, 0), ("GND", 0, 2.54), ("DRIVE", 0, 5.08), ("GND", 0, 7.62)), (1.7, 1.7), 1.0))


def _add_part(board: Any, part: Part) -> None:
    """Put part on the board, its pads joined to their nets."""
    import pcbnew
    mm = pcbnew.FromMM
    fp = pcbnew.FOOTPRINT(board)
    fp.SetReference(part.ref)
    fp.Reference().SetLayer(pcbnew.F_Fab)
    fp.SetPosition(pcbnew.VECTOR2I(mm(CORNER[0] + part.x), mm(CORNER[1] + part.y)))
    for number, (net, x, y) in enumerate(part.pads, 1):
        pad = pcbnew.PAD(fp)
        pad.SetNumber(str(number))
        pad.SetSize(pcbnew.VECTOR2I(mm(part.size[0]), mm(part.size[1])))
        if part.drill:
            pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
            pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
            pad.SetDrillSize(pcbnew.VECTOR2I(mm(part.drill), mm(part.drill)))
            pad.SetLayerSet(pcbnew.PAD.PTHMask())
        else:
            pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
            pad.SetShape(pcbnew.PAD_SHAPE_RECT)
            pad.SetLayerSet(pcbnew.PAD.SMDMask())
        pad.SetPosition(pcbnew.VECTOR2I(mm(CORNER[0] + part.x + x), mm(CORNER[1] + part.y + y)))
        if board.FindNet(net) is None:
            board.Add(pcbnew.NETINFO_ITEM(board, net))
        pad.SetNet(board.FindNet(net))
        fp.Add(pad)
    board.Add(fp)


def make(path: Path, pour_x: float = POUR_X) -> None:
    """Write the board, unrouted and its pour unfilled, with its .kicad_pro and .kicad_dru, to path."""
    import pcbnew
    mm = pcbnew.FromMM
    board = pcbnew.BOARD()
    edge = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
    edge.SetStart(pcbnew.VECTOR2I(mm(CORNER[0]), mm(CORNER[1])))
    edge.SetEnd(pcbnew.VECTOR2I(mm(CORNER[0] + SIZE[0]), mm(CORNER[1] + SIZE[1])))
    edge.SetLayer(pcbnew.Edge_Cuts)
    board.Add(edge)
    for part in PARTS:
        _add_part(board, part)
    for layer, side in ((pcbnew.F_Cu, "top"), (pcbnew.B_Cu, "bottom")):
        zone = pcbnew.ZONE(board)
        zone.SetLayer(layer)
        zone.SetNet(board.FindNet("GND"))
        zone.SetZoneName(f"GND {side}")
        shape = zone.Outline()
        shape.NewOutline()
        for x, y in ((pour_x, 1.0), (SIZE[0] - 1.0, 1.0), (SIZE[0] - 1.0, SIZE[1] - 1.0), (pour_x, SIZE[1] - 1.0)):
            shape.Append(mm(CORNER[0] + x), mm(CORNER[1] + y))
        board.Add(zone)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not board.Save(str(path)):
        raise BoardError(f"KiCad could not write {path}")
    settings = {"meta": {"filename": path.with_suffix(".kicad_pro").name, "version": 3},
                "net_settings": {"meta": {"version": 4}, "classes": CLASSES,
                                 "netclass_patterns": [{"netclass": "Mains", "pattern": net} for net in MAINS]}}
    path.with_suffix(".kicad_pro").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    path.with_suffix(".kicad_dru").write_text(RULES, encoding="utf-8")


@as_exit(1)
def main(argv: list[str] | None = None) -> int:
    """Write the board, or fill a routed copy of it; exit 0."""
    ap = argparse.ArgumentParser(prog="creepaware demo", description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--out", type=Path, default=OUT, help="board to write (default: %(default)s)")
    ap.add_argument("--overwrite", action="store_true", help="replace the files that --out names")
    ap.add_argument("--close", action="store_true", help="draw the GND pour too near the mains side")
    ap.add_argument("--fill", type=Path, metavar="BOARD", help="fill the zones of BOARD in place, write no new board")
    args = ap.parse_args(argv)
    if args.fill:
        if not args.fill.is_file():
            ap.error(f"no such board: {args.fill}")
        settle(args.fill)
        print(f"filled {args.fill}")
        return 0
    if args.out.suffix != ".kicad_pcb":
        ap.error("--out must be a .kicad_pcb")
    there = [p for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru") if (p := args.out.with_suffix(ext)).exists()]
    if there and not args.overwrite and not args.out.resolve().is_relative_to(OUT.parents[1]):
        ap.error(f"--out would replace {', '.join(p.name for p in there)}: name another file, or say --overwrite")
    make(args.out, CLOSE_X if args.close else POUR_X)
    print(f"wrote {args.out}, its .kicad_pro and its .kicad_dru")
    return 0
