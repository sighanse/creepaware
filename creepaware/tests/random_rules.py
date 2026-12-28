"""Make boards of copper pairs almost touching, under random custom rules (see test_random_rules.py).

KiCad's DRC names the distance it asks for each pair, whichever rule or class it comes from. The same seed gives the
same board.
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pcbnew

from creepaware.tests.random_boards import mm

PITCH, SIDE = 14.0, 7      # mm between the pairs, which stand in SIDE rows of SIDE; no rule reaches from one to another
GAP = 0.05                 # mm between the two of a pair
NETS = ("N1", "N2", "LIVE", "live", "/pwr/LIVE", "GND", "Net-(U1-Pad3)", "D[0]", "+5V")
CLASSES = {"Mains": 0.5, "HV": 0.8, "Low Volt": 0.15}   # and their clearances
PATTERNS = ("LIV.", "(LIVE|GND)", "N*", "^/pwr/.*$", "*IVE", "[", "Net-(U1-*)")
REFS = ("U1", "U2", "U12", "J3", "R1", "r1")
PADS = {"smd": "SMD", "tht": "Through-hole", "edge": "Edge connector", "npth": "NPTH, mechanical"}   # A.Pad_Type
OTHERS = (*PADS, "track", "arc", "via", "drawing", "text")
TRACK, VIA, DRILL = 0.4, 1.0, 0.5   # mm, the first of a pair
LEAST = {"min_clearance": 0.1, "min_copper_edge_clearance": 0.5, "min_hole_clearance": 0.25, "min_hole_to_hole": 0.25,
         "min_track_width": 0.15, "min_via_diameter": 0.4, "min_through_hole_diameter": 0.2,
         "min_via_annular_width": 0.05}


@dataclass(frozen=True)
class Pair:
    """Two items of a board: a track or via (the first), and any copper (the other), with their KiCad ids."""

    first: str
    other: str
    via: bool
    kind: str
    net: str
    other_net: str
    ref: str
    layer: int   # 0 front, 1 back: of the one that is on one layer only


def _word(rng: random.Random, words: tuple[str, ...]) -> str:
    """Return one of words in quotes, sometimes in another case or with a wildcard."""
    w = rng.choice(words)
    return "'" + rng.choices((w, w.lower(), w.upper(), w[:max(1, len(w) // 2)] + "*", "*" + w[-2:], w[:-1] + "?"),
                             (55, 15, 10, 10, 5, 5))[0] + "'"


def _atom(rng: random.Random) -> str:
    """Return a random question about one or both items."""
    s, eq = rng.choice("AB"), rng.choice(("==", "==", "!="))
    names = (*CLASSES, "Default")
    return rng.choice((
        f"{s}.NetClass {eq} {_word(rng, names)}", f"{_word(rng, names)} {eq} {s}.NetClass",
        f"{s}.hasNetclass({_word(rng, names)})",
        f"{s}.NetClass {eq} {_word(rng, ('Mains,Default', 'Mains,HV,Default'))}",
        f"{s}.hasExactNetclass({_word(rng, (*names, 'Mains,HV', 'Mains,Default', 'Default,Mains'))})",
        f"{s}.NetName {eq} {_word(rng, NETS)}", f"{_word(rng, NETS)} {eq} {s}.NetName", f"{s}.netname {eq} 'live'",
        f"{s}.Type {eq} {_word(rng, ('Pad', 'Track', 'Via', 'Zone', 'Graphic', 'Text'))}",
        f"{s}.Pad_Type {eq} {_word(rng, tuple(PADS.values()))}", f"{s}.isPlated()",
        f"{s}.memberOfFootprint({_word(rng, (*REFS, 'test:PART', 'test:P*', 'PART'))})",
        f"{s}.Hole_Size_X {rng.choice(('<', '<=', '>', '>=', '=='))} {rng.choice(('0.5mm', '0.6mm', '20mil', '0mm'))}",
        f"A.NetName {eq} B.NetName", f"A.Net {eq} B.Net", f"A.NetClass {eq} B.NetClass",
        f"{s}.Layer {eq} 'F.Cu'", f"{s}.existsOnLayer('F.Cu')", f"{s}.Width > 0.3mm",   # not known to the reader
    ))


def _condition(rng: random.Random, depth: int) -> str:
    """Return a random condition of up to 2 ** depth questions."""
    if not depth or rng.random() < 0.3:
        atom = _atom(rng)
        return f"!({atom})" if rng.random() < 0.1 else atom
    one, two, op = _condition(rng, depth - 1), _condition(rng, depth - 1), rng.choice(("&&", "&&", "||"))
    return f"({one}) {op} ({two})" if rng.random() < 0.6 else f"{one} {op} {two}"


def rules(rng: random.Random) -> str:
    """Return the text of a random rule file that KiCad takes."""
    out = ["(version 1)"]
    for k in range(rng.randint(1, 5)):
        layer = rng.choice(("",) * 4 + (' (layer "F.Cu")', " (layer B.Cu)", " (layer outer)", " (layer inner)"))
        rule = f'(rule "r{k}"{layer}'
        if rng.random() < 0.95:
            rule += f'\n  (condition "{_condition(rng, rng.randint(0, 2))}")'
        for kind in rng.sample(("clearance", "creepage", "hole_clearance", "hole_to_hole", "physical_hole_clearance",
                                "physical_clearance"), rng.randint(1, 3), counts=(3, 3, 1, 1, 1, 1)):
            gap = round(rng.uniform(0.3, 3.5), 2)
            if f"constraint {kind} " not in rule:   # twice in one rule, and KiCad drops the file
                length = rng.choice((f"{gap}mm", f"{gap} mm", f"{gap / 0.0254:.2f}mil", f"{gap / 25.4:.5f}in"))
                rule += f"\n  (constraint {kind} (min {length}))"
        out.append(rule + ")")
    return "\n".join(out) + "\n"


def _first(board: Any, rng: random.Random, x: float, y: float, layer: int) -> Any:
    """Add a track or via whose copper ends at x; return it."""
    if rng.random() < 0.6:
        item = pcbnew.PCB_TRACK(board)
        item.SetWidth(pcbnew.FromMM(TRACK))
        item.SetStart(mm(x - TRACK / 2, y - 1))
        item.SetEnd(mm(x - TRACK / 2, y + 1))
        item.SetLayer(layer)
    else:
        item = pcbnew.PCB_VIA(board)
        item.SetPosition(mm(x - VIA / 2, y))
        item.SetWidth(pcbnew.FromMM(VIA))
        item.SetDrill(pcbnew.FromMM(DRILL))
    board.Add(item)
    return item


def _pad(board: Any, kind: str, ref: str, x: float, y: float, layer: int) -> Any:
    """Add a part with one round pad whose copper begins at x; return the pad."""
    part = pcbnew.FOOTPRINT(board)
    part.SetReference(ref)
    part.SetFPID(pcbnew.LIB_ID("test", "PART"))
    part.SetPosition(mm(x + 1, y))
    part.Reference().SetVisible(False)
    part.Value().SetVisible(False)
    part.SetLayer(layer)
    pad = pcbnew.PAD(part)
    pad.SetNumber("1")
    pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    pad.SetSize(mm(2, 2))
    pad.SetAttribute({"smd": pcbnew.PAD_ATTRIB_SMD, "tht": pcbnew.PAD_ATTRIB_PTH, "edge": pcbnew.PAD_ATTRIB_CONN,
                      "npth": pcbnew.PAD_ATTRIB_NPTH}[kind])
    layers = pcbnew.LSET()
    for copper in (pcbnew.F_Cu, pcbnew.B_Cu) if kind in {"tht", "npth"} else (layer,):
        layers.AddLayer(copper)
    pad.SetLayerSet(layers)
    if kind in {"tht", "npth"}:
        pad.SetDrillSize(mm(1, 1))
    part.Add(pad)
    pad.SetPosition(mm(x + 1, y))
    board.Add(part)
    return pad


def _other(board: Any, kind: str, x: float, y: float, layer: int) -> Any:
    """Add a track, arc, via, drawing or text whose copper begins at x; return it."""
    if kind == "via":
        item = pcbnew.PCB_VIA(board)
        item.SetPosition(mm(x + 0.6, y))
        item.SetWidth(pcbnew.FromMM(1.2))
        item.SetDrill(pcbnew.FromMM(0.6))
    elif kind == "text":
        item = pcbnew.PCB_TEXT(board)
        item.SetText("H")
        item.SetTextSize(mm(1.5, 1.5))
        item.SetTextThickness(pcbnew.FromMM(0.3))
        item.SetLayer(layer)
        item.SetPosition(mm(x, y))
        item.Move(mm(pcbnew.ToMM(pcbnew.FromMM(x) - item.GetEffectiveTextShape().BBox().GetLeft()), 0))
    elif kind == "drawing":
        item = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
        item.SetStart(mm(x, y - 1))
        item.SetEnd(mm(x + 1, y + 1))
        item.SetFilled(True)
        item.SetWidth(0)
    else:
        item = pcbnew.PCB_TRACK(board) if kind == "track" else pcbnew.PCB_ARC(board)
        bend = 0.0 if kind == "track" else 0.3
        item.SetWidth(pcbnew.FromMM(TRACK))
        item.SetStart(mm(x + TRACK / 2 + bend, y - 1))
        item.SetEnd(mm(x + TRACK / 2 + bend, y + 1))
        if bend:
            item.SetMid(mm(x + TRACK / 2, y))
    if kind != "via":
        item.SetLayer(layer)
    board.Add(item)
    return item


def make(path: Path, seed: int) -> list[Pair]:
    """Write a board with its project and rule file; return its pairs, row by row."""
    rng = random.Random(seed)  # noqa: S311 (a test board, no secret)
    board = pcbnew.NewBoard(str(path))
    outline = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
    outline.SetLayer(pcbnew.Edge_Cuts)
    outline.SetStart(mm(0, 0))
    outline.SetEnd(mm(PITCH * SIDE, PITCH * SIDE))
    board.Add(outline)
    nets = {name: pcbnew.NETINFO_ITEM(board, name) for name in NETS}
    for net in nets.values():
        board.Add(net)
    pairs = []
    for i in range(SIDE * SIDE):
        x, y = (i % SIDE + 0.5) * PITCH, (i // SIDE + 0.5) * PITCH
        side, kind, ref = rng.randrange(2), rng.choice(OTHERS), rng.choice(REFS)
        layer = (pcbnew.F_Cu, pcbnew.B_Cu)[side]
        one, two = rng.choice(NETS), "" if kind in {"npth", "text"} else rng.choice((*NETS, ""))
        first = _first(board, rng, x, y, layer)
        first.SetNet(nets[one])
        other = (_pad(board, kind, ref, x + GAP, y, layer) if kind in PADS else
                 _other(board, kind, x + GAP, y, layer))
        if two:
            other.SetNet(nets[two])
        pairs.append(Pair(first.m_Uuid.AsString(), other.m_Uuid.AsString(), isinstance(first, pcbnew.PCB_VIA), kind,
                          one, two, ref if kind in PADS else "", side))
    board.Save(str(path))
    classes = [{"name": name, "clearance": gap, "track_width": TRACK, "via_diameter": VIA, "via_drill": DRILL,
                "priority": k} for k, (name, gap) in enumerate({"Default": 0.2, **CLASSES}.items())]
    classes[0]["priority"] = 2**31 - 1
    patterns = [{"netclass": name, "pattern": net} for net in NETS
                for name in rng.sample(tuple(CLASSES), rng.choice((0, 0, 1, 1, 2)))]
    patterns += [{"netclass": rng.choice(tuple(CLASSES)), "pattern": p} for p in rng.sample(PATTERNS, 2)]
    path.with_suffix(".kicad_pro").write_text(json.dumps({
        "meta": {"filename": path.stem + ".kicad_pro", "version": 3},
        "board": {"design_settings": {"rules": LEAST}},
        "net_settings": {"meta": {"version": 4}, "classes": classes, "netclass_patterns": patterns}}),
        encoding="utf-8")
    path.with_suffix(".kicad_dru").write_text(rules(rng), encoding="utf-8")
    return pairs
