"""The thermal spokes of a pour's pads: counted as they are drawn, and turned only where that gains some."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import gap_check, thermal_spokes  # noqa: E402 (after the skip)
from creepaware._internal import kicad_rules as kr  # noqa: E402
from creepaware._internal.board_files import load_board  # noqa: E402
from creepaware._internal.kicad import board as kb  # noqa: E402
from creepaware._internal.thermal_spokes import Joint  # noqa: E402

RULES = """(version 1)
(rule "wide" (condition "A.Type == 'Pad' && A.memberOfFootprint('C*')")
  (constraint thermal_spoke_width (min 0.3mm) (opt 1mm)) (constraint thermal_relief_gap (min 0.6mm)))
(rule "not here" (condition "A.memberOfFootprint('X1')") (constraint thermal_spoke_width (opt 2mm)))
"""


def book(rules: str = "") -> kr.RuleBook:
    """Return a rule book of these custom rules alone."""
    return kr.RuleBook({"Default": kr.NetClass("Default", 0.2, 0.2, 0.6, 0.3)}, rules=kr.parse_rules(rules))


def joint(top: int, bottom: int, weak: bool = False) -> Joint:
    """Return a pad joined by this many whole spokes at the top and bottom."""
    return Joint({"F.Cu": top, "B.Cu": bottom}, weak)


def turned(at: float, **known: dict[float, Joint]) -> dict[str, float]:
    """Return best() of pads that are pins of their own, all at one angle now."""
    return thermal_spokes.best([[pad] for pad in known], dict.fromkeys(known, at), known)


def test_a_pin_turns_only_for_more_spokes() -> None:
    """The weakest layer counts first, then the sum; a tie keeps the angle."""
    assert turned(10.0, a={0.0: joint(3, 3), 30.0: joint(4, 1), 10.0: joint(2, 2)},
                  b={0.0: joint(3, 3), 30.0: joint(4, 2), 10.0: joint(3, 3)},
                  c={0.0: joint(3, 0), 30.0: joint(1, 0), 10.0: joint(2, 0)},
                  d={0.0: joint(3, 3), 30.0: joint(1, 1), 10.0: joint(4, 2)}) == {"a": 0.0, "c": 0.0, "d": 0.0}


def test_the_pads_of_a_pin_turn_together() -> None:
    """An angle good for one pad and bad for its neighbour of the same number is not taken."""
    known = {"big": {5.0: joint(3, 3), 0.0: joint(4, 4), 60.0: joint(4, 4)},
             "small": {5.0: joint(3, 3), 0.0: joint(1, 1), 60.0: joint(3, 3)}}
    assert thermal_spokes.best([["big", "small"]], {"big": 5.0, "small": 5.0}, known) == {"big": 60.0, "small": 60.0}


def test_what_kicad_finds_too_weak_counts_first() -> None:
    """More whole spokes don't make up for a joint KiCad's DRC refuses."""
    assert turned(5.0, a={5.0: joint(0, 0), 0.0: joint(1, 1, weak=True)}) == {}
    assert turned(5.0, a={5.0: joint(1, 1, weak=True), 0.0: joint(0, 0)}) == {"a": 0.0}


def test_tidy_angles_lead() -> None:
    """Of angles equally good the first is taken: 0 and 45 before 15, and that before 7.5 degrees."""
    assert thermal_spokes.ANGLES[:2] == (0.0, 45.0)
    assert set(thermal_spokes.ANGLES[2:6]) == {15.0, 30.0, 60.0, 75.0}
    assert len(set(thermal_spokes.ANGLES)) == 12


def pad_in_zone(bars: int, width: float = 0.5, gap: float = 0.5, *, solid: bool = False) -> Any:
    """Return a board with a round 3 mm pad C1.1 in a filled zone that meets it with this many bars."""
    board = pcbnew.BOARD()
    net = pcbnew.NETINFO_ITEM(board, "GND")
    board.Add(net)
    part = pcbnew.FOOTPRINT(board)
    part.SetReference("C1")
    pad = pcbnew.PAD(part)
    pad.SetNumber("1")
    pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    pad.SetSize(pcbnew.VECTOR2I_MM(3, 3))
    pad.SetDrillSize(pcbnew.VECTOR2I_MM(1, 1))
    pad.SetLayerSet(pcbnew.LSET.AllCuMask())
    pad.SetNet(net)
    part.Add(pad)
    board.Add(part)
    half = width / 2
    boxes = [(-half, 1.4, half, 5), (-half, -5, half, -1.4), (1.4, -half, 5, half), (-5, -half, -1.4, half)][:bars]
    copper = pcbnew.SHAPE_POLY_SET()
    for x0, y0, x1, y1 in [(-5, -5, 5, 5)] if solid else boxes:
        copper.NewOutline()
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            copper.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
    zone = pcbnew.ZONE(board)
    zone.SetLayer(pcbnew.F_Cu)
    zone.SetNet(net)
    zone.SetThermalReliefGap(pcbnew.FromMM(gap))
    zone.SetThermalReliefSpokeWidth(pcbnew.FromMM(0.5))
    outline = pcbnew.SHAPE_POLY_SET()
    outline.NewOutline()
    for x, y in ((-5, -5), (5, -5), (5, 5), (-5, 5)):
        outline.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
    zone.Outline().BooleanAdd(outline)
    zone.SetFilledPolysList(pcbnew.F_Cu, copper)
    board.Add(zone)
    return board


def joined(board: Any, rules: str = "", report: dict[str, Any] | None = None) -> list[Joint]:
    """Return how every pad of GND is joined."""
    pads = [pad.m_Uuid.AsString() for pad in board.GetPads()]
    return list(thermal_spokes.joints_of(board, report or {}, "GND", pads, book(rules)).values())


def counted(board: Any, rules: str = "") -> list[dict[str, int]]:
    """Return the whole spokes of every pad of GND."""
    return [dict(joint.whole) for joint in joined(board, rules)]


def test_a_pad_named_for_the_other_side_is_not_weak() -> None:
    """KiCad names a pad on each side of what is not joined; one with spokes isn't the one to turn."""
    for bars, kind, weak in ((0, "apart", True), (3, "apart", False), (1, "starved_thermal", True),
                             (0, "clearance", False)):
        board = pad_in_zone(bars)
        items = [{"items": [{"uuid": "zone"}, {"uuid": next(iter(board.GetPads())).m_Uuid.AsString()}], "type": kind}]
        report = {"unconnected_items": items} if kind == "apart" else {"violations": items}
        assert joined(board, report=report) == [Joint({"F.Cu": bars}, weak, bars)]


@pytest.mark.parametrize("bars", [0, 1, 2, 3, 4])
def test_spokes_are_counted(bars: int) -> None:
    """Each bar across the gap is one spoke; the side without a zone has none to count."""
    assert counted(pad_in_zone(bars)) == [{"F.Cu": bars}]


def test_a_cut_spoke_is_not_whole() -> None:
    """Half the width is no whole spoke, by the zone's own width or by the rule that sets it."""
    assert counted(pad_in_zone(3, width=0.25)) == [{"F.Cu": 0}]
    assert counted(pad_in_zone(3, width=0.5), RULES) == [{"F.Cu": 0}]
    assert counted(pad_in_zone(3, width=1.0), RULES) == [{"F.Cu": 3}]


def test_a_solid_joint_lacks_nothing() -> None:
    """Copper all round the pad is no relief, so there is nothing to turn."""
    assert counted(pad_in_zone(0, solid=True)) == [{"F.Cu": thermal_spokes.FULL}]


def test_where_the_spokes_sizes_come_from() -> None:
    """The pad's own setting goes first, then the last rule that fits, then the zone's."""
    board = pad_in_zone(4)
    raw, zone = next(iter(board.GetPads())), kb.Zone(next(iter(board.Zones())))
    pad = kb.Pad(raw)
    assert thermal_spokes.relief(pad, zone, book(), "F.Cu") == (0.5, 0.5)
    assert thermal_spokes.relief(pad, zone, book(RULES), "F.Cu") == (0.6, 1.0)
    raw.SetLocalThermalSpokeWidthOverride(pcbnew.FromMM(0.8))
    assert thermal_spokes.relief(pad, zone, book(RULES), "F.Cu") == (0.6, 0.8)


SHAPES = {
    "circle": (pcbnew.PAD_SHAPE_CIRCLE, 2.0, 0.0), "circle beside its hole": (pcbnew.PAD_SHAPE_CIRCLE, 2.0, 0.3),
    "oval": (pcbnew.PAD_SHAPE_OVAL, 2.6, 0.0), "round oval": (pcbnew.PAD_SHAPE_OVAL, 2.0, 0.0),
    "rectangle": (pcbnew.PAD_SHAPE_RECT, 2.6, 0.0), "rounded": (pcbnew.PAD_SHAPE_ROUNDRECT, 2.6, 0.0),
    "trapezoid": (pcbnew.PAD_SHAPE_TRAPEZOID, 2.6, 0.0), "chamfered": (pcbnew.PAD_SHAPE_CHAMFERED_RECT, 2.6, 0.0)}


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zone")
def test_spokes_point_where_kicad_draws_them(tmp_path: Path) -> None:
    """For every shape of pad, turned and on either side, each bar at the pad's angle lies on a spoke KiCad drew."""
    board = pad_in_zone(0)
    first, zone = next(iter(board.GetFootprints())), next(iter(board.Zones()))
    cases = [(name, turn, flip, angle) for name in SHAPES for turn in (0, 30, 270) for flip in (False, True)
             for angle in (7.5, 60.0)]
    for k, (name, turn, flip, angle) in enumerate(cases):
        part = first.Duplicate(False).Cast()
        part.SetReference(f"U{k}")
        pad = next(iter(part.Pads()))
        shape, high, beside = SHAPES[name]
        pad.SetShape(shape)
        pad.SetSize(pcbnew.VECTOR2I_MM(2.0, high))
        pad.SetOffset(pcbnew.F_Cu, pcbnew.VECTOR2I_MM(beside, 0))
        pad.SetThermalSpokeAngleDegrees(angle)
        part.SetPosition(pcbnew.VECTOR2I_MM(8 * (k % 12), 8 * (k // 12)))
        part.SetOrientationDegrees(turn)
        if flip:
            part.Flip(part.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
        board.Add(part)
    board.Delete(first)
    outline = pcbnew.SHAPE_POLY_SET()
    outline.NewOutline()
    for x, y in ((-5, -5), (93, -5), (93, 8 * (len(cases) // 12) + 5), (-5, 8 * (len(cases) // 12) + 5)):
        outline.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
    zone.Outline().RemoveAllContours()
    zone.Outline().BooleanAdd(outline)
    pcb = tmp_path / "shapes.kicad_pcb"
    pcbnew.SaveBoard(str(pcb), board)
    gap_check.fill(pcb, joints=True)
    filled = load_board(pcb)
    pads = {pad.id: pad for pad in kb.pads(filled)}
    wrong = [cases[int(pad.ref[1:])] for _key, pad, layer, zones in thermal_spokes.in_pour(filled, "GND", pads)
             if thermal_spokes.missing(pad, layer, zones, book(), "F.Cu")]
    assert len(pads) == len(cases)
    assert wrong == []


def two_parts(folder: Path) -> tuple[Path, list[str]]:
    """Write a board with the pads C1.1 and C2.1 in a zone of GND; return it and the pads' ids."""
    board = pad_in_zone(4)
    other = next(iter(board.GetFootprints())).Duplicate(False).Cast()
    other.SetReference("C2")
    other.Move(pcbnew.VECTOR2I_MM(1, 0))
    board.Add(other)
    path = folder / "b.kicad_pcb"
    board.Save(str(path))
    at = {part.GetReference(): next(iter(part.Pads())).m_Uuid.AsString()
          for part in pcbnew.LoadBoard(str(path)).GetFootprints()}
    return path, [at["C1"], at["C2"]]


def angles_of(path: Path) -> list[float]:
    """Return the angle of the spokes of C1.1 and C2.1."""
    parts = sorted(pcbnew.LoadBoard(str(path)).GetFootprints(), key=lambda part: str(part.GetReference()))
    return [float(next(iter(part.Pads())).GetThermalSpokeAngleDegrees()) for part in parts]


@pytest.mark.parametrize("orientation", [0.0, 90.0, 30.0])
def test_spokes_are_promised_where_copper_is(orientation: float) -> None:
    """Copper on two sides, 0.7 mm wide past the gap: only spokes at that angle end on it, turned part or not."""
    board = pad_in_zone(2, width=0.7)
    part = next(iter(board.GetFootprints()))
    part.SetOrientationDegrees(orientation)
    pad = next(iter(part.Pads())).m_Uuid.AsString()
    got = thermal_spokes.promised(board, "GND", [pad], book())[pad]
    straight = (-orientation) % 90
    assert got[straight] == Joint({"F.Cu": 2}, False, 2)
    assert got[(straight + 45) % 90] == Joint({"F.Cu": 0}, True, 0)


def test_a_spoke_is_promised_where_its_copper_is_all_there_is() -> None:
    """One small piece on one side of a pad is found as well as copper all round it."""
    board = pad_in_zone(1, width=0.7)
    pad = next(iter(board.GetPads())).m_Uuid.AsString()
    assert thermal_spokes.promised(board, "GND", [pad], book())[pad][0.0].whole == {"F.Cu": 1}


def test_cut_spokes_decide_between_equals() -> None:
    """KiCad asks for two spokes and takes cut ones, so they count where the whole ones are as many."""
    assert turned(5.0, a={5.0: Joint({"F.Cu": 1}, False, 1), 0.0: Joint({"F.Cu": 1}, False, 2)}) == {"a": 0.0}


def test_what_is_counted_goes_before_what_was_promised() -> None:
    """A pin that gets less than promised tries its next best angle, then goes back to where it had most."""
    turns = thermal_spokes.Turns([["a"]], {"a": (0, 0)}, {"a": 5.0}, {"a": joint(2, 2)},
                                 {"a": {0.0: joint(4, 4), 45.0: joint(3, 3), 15.0: joint(3, 2)}})
    tried = []
    for got in (joint(1, 1), joint(2, 1), joint(2, 2)):
        assert turns.next()
        tried.append(turns.angles["a"])
        turns.counted({"a": got})
    assert tried == [0.0, 45.0, 5.0]
    assert not turns.next()
    assert turns.best() == {"a": 5.0}


def test_only_the_neighbours_of_a_pad_left_too_weak_go_back() -> None:
    """One that no angle helps after its neighbour turned costs that neighbour's gain, not the rest of the board's."""
    pads = {"far": (50.0, 0.0), "next": (2.0, 0.0), "lost": (0.0, 0.0)}
    promise = {pad: {0.0: joint(4, 4)} for pad in ("far", "next")} | {"lost": {0.0: joint(1, 0)}}
    good, taken = joint(4, 4), joint(1, 1, weak=True)
    own = dict.fromkeys(pads, 5.0)
    turns = thermal_spokes.Turns([[pad] for pad in pads], pads, own,
                                 {"far": joint(2, 2), "next": joint(2, 2), "lost": joint(1, 1)}, promise)
    assert turns.next()
    assert turns.angles == {"far": 0.0, "next": 0.0, "lost": 5.0}
    turns.counted({"far": good, "next": good, "lost": taken})
    while turns.next():
        back = turns.angles["next"] == 5.0
        turns.counted({"far": good, "next": joint(2, 2) if back else good, "lost": joint(1, 1) if back else taken})
    assert turns.best() == {"far": 0.0, "next": 5.0, "lost": 5.0}


def test_a_pin_that_cut_copper_loose_goes_back_at_once() -> None:
    """The spoke it had held a piece of the pour: it keeps its angle from then on, and the other pin keeps its gain."""
    own = {"a": 5.0, "a2": 5.0, "b": 5.0}
    turns = thermal_spokes.Turns([["a", "a2"], ["b"]], dict.fromkeys(own, (0.0, 0.0)), own,
                                 dict.fromkeys(own, joint(3, 3)), {pad: {0.0: joint(4, 4)} for pad in own})
    assert turns.next()
    assert set(turns.angles.values()) == {0.0}
    turns.counted(dict.fromkeys(own, joint(4, 4)), 1, {"a"})
    assert turns.next()
    assert turns.angles == {"a": 5.0, "a2": 5.0, "b": 0.0}
    turns.counted({"a": joint(3, 3), "a2": joint(3, 3), "b": joint(4, 4)})
    assert not turns.next()
    assert turns.best() == {"a": 5.0, "a2": 5.0, "b": 0.0}


def test_loose_copper_counts_before_spokes() -> None:
    """The board with every spoke and a piece cut loose is worse than one with a weak joint."""
    turns = thermal_spokes.Turns([["a"]], {"a": (0.0, 0.0)}, {"a": 5.0}, {"a": joint(1, 1, weak=True)},
                                 {"a": {0.0: joint(4, 4)}})
    assert turns.next()
    turns.counted({"a": joint(4, 4)}, 1)
    assert turns.best() == {"a": 5.0}


def test_a_board_that_only_loses_stays_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever was promised, the board is left with the angles it was joined best at."""
    path, ids = two_parts(tmp_path)
    thermal_spokes.turn(path, dict.fromkeys(ids, 30.0))
    counts = iter([joint(2, 2), *[joint(1, 1, weak=True)] * 9])

    def count(*_: object) -> dict[str, Joint]:
        return dict.fromkeys(ids, next(counts))

    monkeypatch.setattr(thermal_spokes, "joints_of", count)
    monkeypatch.setattr(thermal_spokes, "promised", lambda *_: {pad: {0.0: joint(4, 4)} for pad in ids})
    monkeypatch.setattr(gap_check, "fill", lambda _, **_kw: {})
    monkeypatch.setattr(gap_check, "judged", lambda _: {})
    assert thermal_spokes.fill(path, "GND", book()) == ({}, {})
    assert angles_of(path) == [30.0, 30.0]


def at_the_edge(path: Path, orientation: float) -> None:
    """Write a board with C1.1 at the left edge of its zone, where a spoke straight to the left ends in nothing."""
    board = pad_in_zone(0)
    zone = next(iter(board.Zones()))
    for k, (x, y) in enumerate(((-1.9, -5), (5, -5), (5, 5), (-1.9, 5))):
        zone.Outline().SetVertex(k, pcbnew.VECTOR2I_MM(x, y))
    edge = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
    edge.SetLayer(pcbnew.Edge_Cuts)
    edge.SetStart(pcbnew.VECTOR2I_MM(-10, -10))
    edge.SetEnd(pcbnew.VECTOR2I_MM(10, 10))
    board.Add(edge)
    part = next(iter(board.GetFootprints()))
    part.SetOrientationDegrees(orientation)
    next(iter(part.Pads())).SetThermalSpokeAngleDegrees(0)
    board.Save(str(path))


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill")
@pytest.mark.parametrize("orientation", [0.0, 20.0, 90.0])
def test_kicad_draws_the_promised_spokes(tmp_path: Path, orientation: float) -> None:
    """What one fill promises of other angles is what KiCad then draws, also on a part that is turned itself."""
    path = tmp_path / "edge.kicad_pcb"
    at_the_edge(path, orientation)
    gap_check.fill(path)
    pad = next(iter(pcbnew.LoadBoard(str(path)).GetPads())).m_Uuid.AsString()
    promise = thermal_spokes.promised(pcbnew.LoadBoard(str(path)), "GND", [pad], book())[pad]
    assert len({joint.whole["F.Cu"] for joint in promise.values()}) > 1
    for angle in (0.0, 15.0, 45.0, 75.0):
        thermal_spokes.turn(path, {pad: angle})
        gap_check.fill(path)
        assert counted(pcbnew.LoadBoard(str(path))) == [promise[angle].whole], angle


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill")
def test_a_pad_gets_more_spokes(tmp_path: Path) -> None:
    """A pad whose spokes end in nothing is turned, and the board is left filled that way."""
    path = tmp_path / "edge.kicad_pcb"
    at_the_edge(path, 0.0)
    gap_check.fill(path)
    before = counted(pcbnew.LoadBoard(str(path)))[0]["F.Cu"]
    _report, turned = thermal_spokes.fill(path, "GND", book())
    assert before < counted(pcbnew.LoadBoard(str(path)))[0]["F.Cu"]
    assert list(turned) == ["C1.1"]


def with_a_finger(path: Path) -> None:
    """Write a board where C1.1 has 3 spokes at 0 degrees and 4 at 45, and the one to the right joins C2.1 to the rest.

    C2.1 lies at the end of a finger of the zone, with slots along it that reach C1.1's gap. A notch takes the spoke up.
    """
    board = pad_in_zone(0)
    part, zone = next(iter(board.GetFootprints())), next(iter(board.Zones()))
    next(iter(part.Pads())).SetThermalSpokeAngleDegrees(0)
    other = part.Duplicate(False).Cast()
    other.SetReference("C2")
    other.Move(pcbnew.VECTOR2I_MM(12, 0))
    board.Add(other)
    shape = zone.Outline()
    shape.RemoveAllContours()
    shape.NewOutline()
    for x, y in ((-6, -6), (-0.4, -6), (-0.4, -1.8), (0.4, -1.8), (0.4, -6), (6, -6), (6, -1), (1.7, -1),
                 (1.7, -0.5), (9, -0.5), (9, -3), (15, -3), (15, 3), (9, 3), (9, 0.5), (1.7, 0.5),
                 (1.7, 1), (6, 1), (6, 6), (-6, 6)):
        shape.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
    edge = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
    edge.SetLayer(pcbnew.Edge_Cuts)
    edge.SetStart(pcbnew.VECTOR2I_MM(-20, -20))
    edge.SetEnd(pcbnew.VECTOR2I_MM(20, 20))
    board.Add(edge)
    board.Save(str(path))


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill")
def test_no_copper_is_cut_loose_for_a_spoke(tmp_path: Path) -> None:
    """The pad that holds the finger keeps its three spokes, though it would get four at 45 degrees."""
    path = tmp_path / "finger.kicad_pcb"
    with_a_finger(path)
    assert not gap_check.fill(path)["unconnected_items"]
    pads = {part.GetReference(): next(iter(part.Pads())).m_Uuid.AsString()
            for part in pcbnew.LoadBoard(str(path)).GetFootprints()}
    thermal_spokes.turn(path, {pads["C1"]: 45.0})
    assert gap_check.fill(path)["unconnected_items"]   # the trap is one
    board = pcbnew.LoadBoard(str(path))
    assert len(thermal_spokes.loose(board, "GND")) == 1
    assert thermal_spokes.cut_loose(board, "GND", [pads["C1"]], {pads["C2"]}) == {pads["C1"]}   # the finger is near it
    assert not thermal_spokes.cut_loose(board, "GND", [], {pads["C2"]})   # only what was turned is to blame

    with_a_finger(path)
    report, turned = thermal_spokes.fill(path, "GND", book())
    assert not report["unconnected_items"]
    assert "C1.1" not in turned
