"""Why a pad has fewer thermal spokes than four: what stands where each missing one would meet the pour."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import gap_check  # noqa: E402 (after the skip)
from creepaware._internal import kicad_rules as kr  # noqa: E402
from creepaware._internal.board_files import load_board  # noqa: E402
from creepaware._internal.few_spokes import EDGE, ENDS, NO_POUR, NOT_DRAWN, few_spokes  # noqa: E402
from creepaware.tests.test_thermal_spokes import pad_in_zone  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zone")
V = pcbnew.VECTOR2I_MM


def book(rules: str = "") -> kr.RuleBook:
    """Return a rule book of these custom rules, with 0.2 mm clearance and 0.3 mm to the edge."""
    return kr.RuleBook({"Default": kr.NetClass("Default", 0.2, 0.2, 0.6, 0.3)}, rules=kr.parse_rules(rules),
                       edge_clearance=0.3)


def board_with(edge: float = 20.0) -> Any:
    """Return a board of 40 x 40 mm round C1.1, its right edge this far from the pad; the zone is 10 x 10 mm."""
    board = pad_in_zone(0)
    frame = pcbnew.PCB_SHAPE(board)
    frame.SetShape(pcbnew.SHAPE_T_RECT)
    frame.SetStart(V(-20, -20))
    frame.SetEnd(V(edge, 20))
    frame.SetLayer(pcbnew.Edge_Cuts)
    board.Add(frame)
    for pad in board.GetPads():   # upright: right, up, left, down
        pad.SetThermalSpokeAngleDegrees(0)
    return board


def track(board: Any, x0: float, y0: float, x1: float, y1: float) -> None:
    """Add a 0.3 mm track of SIG at the top."""
    net = board.FindNet("SIG") or pcbnew.NETINFO_ITEM(board, "SIG")
    board.Add(net)
    line = pcbnew.PCB_TRACK(board)
    line.SetStart(V(x0, y0))
    line.SetEnd(V(x1, y1))
    line.SetWidth(pcbnew.FromMM(0.3))
    line.SetNet(net)
    board.Add(line)


def rule_area(board: Any, layer: int, corners: tuple[float, float, float, float], *, pours: bool) -> None:
    """Add a rule area, left, top, right, bottom (mm), that forbids pours, or else tracks."""
    area = pcbnew.ZONE(board)
    area.SetIsRuleArea(True)
    area.SetDoNotAllowZoneFills(pours)
    area.SetDoNotAllowTracks(not pours)
    area.SetLayer(layer)
    left, top, right, bottom = corners
    ring = pcbnew.SHAPE_POLY_SET()
    ring.NewOutline()
    for x, y in ((left, top), (right, top), (right, bottom), (left, bottom)):
        ring.Append(V(x, y))
    area.Outline().BooleanAdd(ring)
    board.Add(area)


def drawing(board: Any, layer: int, x: float) -> None:
    """Add an upright line, 0.3 mm wide, without a net."""
    line = pcbnew.PCB_SHAPE(board)
    line.SetShape(pcbnew.SHAPE_T_SEGMENT)
    line.SetStart(V(x, -4))
    line.SetEnd(V(x, 4))
    line.SetWidth(pcbnew.FromMM(0.3))
    line.SetLayer(layer)
    board.Add(line)


def filled_on_the_left(board: Any) -> None:
    """Give the zone copper on the left of the pad alone: the other three spokes have nothing to meet."""
    copper = pcbnew.SHAPE_POLY_SET()
    copper.NewOutline()
    for x, y in ((-5, -5), (-2, -5), (-2, 5), (-5, 5)):
        copper.Append(V(x, y))
    next(zone for zone in board.Zones() if not zone.GetIsRuleArea()).SetFilledPolysList(pcbnew.F_Cu, copper)


def explained(board: Any, folder: Path, rules: str = "") -> list[tuple[int, tuple[str, ...]]]:
    """Return the spokes and causes of each pad that lacks some, after KiCad has filled the board."""
    pcb = folder / "few.kicad_pcb"
    pcbnew.SaveBoard(str(pcb), board)
    gap_check.fill(pcb, joints=True)
    return [(few.spokes, few.why) for few in few_spokes(load_board(pcb), "GND", book(rules), 0.7)]


def test_a_pad_with_all_its_spokes_is_not_named(tmp_path: Path) -> None:
    """Four whole spokes: nothing to explain."""
    assert explained(board_with(), tmp_path) == []


def test_a_track_in_the_way(tmp_path: Path) -> None:
    """A track of another net beside the pad takes one spoke."""
    board = board_with()
    track(board, 2.2, -4, 2.2, 4)
    assert explained(board, tmp_path) == [(3, ("a track of SIG",))]


def test_the_boards_edge(tmp_path: Path) -> None:
    """The pad stands so near the edge that the pour doesn't pass it there."""
    assert explained(board_with(edge=2.2), tmp_path) == [(3, (EDGE,))]


def test_an_area_without_pours(tmp_path: Path) -> None:
    """A rule area over one spoke's end is named."""
    board = board_with()
    rule_area(board, pcbnew.F_Cu, (-4, 1.6, 4, 4), pours=True)
    assert explained(board, tmp_path) == [(3, (NO_POUR,))]


def test_a_drawing_on_the_copper(tmp_path: Path) -> None:
    """A line drawn on the copper layer keeps the pour away as a track does."""
    board = board_with()
    drawing(board, pcbnew.F_Cu, 2.2)
    assert explained(board, tmp_path) == [(3, ("a text or drawing on the copper",))]


def test_what_keeps_no_pour_away_is_not_named() -> None:
    """All round the pad: a track, a drawing and an area on the other side, and an area that forbids only tracks."""
    board = board_with()
    track(board, 2.2, -4, 2.2, 4)
    next(iter(board.GetTracks())).SetLayer(pcbnew.B_Cu)
    drawing(board, pcbnew.B_Cu, 2.2)
    rule_area(board, pcbnew.B_Cu, (-4, -4, 4, 4), pours=True)
    rule_area(board, pcbnew.F_Cu, (-4, -4, 4, 4), pours=False)
    filled_on_the_left(board)
    (few,) = few_spokes(board, "GND", book(), 0.7)
    assert few.why == (ENDS, ENDS, NOT_DRAWN, ENDS)


def test_where_the_pour_itself_ends(tmp_path: Path) -> None:
    """Nothing stands there, but the zone as drawn reaches no further."""
    board = board_with()
    zone = next(iter(board.Zones()))
    ring = pcbnew.SHAPE_POLY_SET()
    ring.NewOutline()
    for x, y in ((-5, -5), (1.7, -5), (1.7, 5), (-5, 5)):
        ring.Append(V(x, y))
    zone.Outline().RemoveAllContours()
    zone.Outline().BooleanAdd(ring)
    assert explained(board, tmp_path) == [(3, (ENDS,))]


def test_the_next_pad_of_the_same_net(tmp_path: Path) -> None:
    """Two pads of the pour's net askew: a spoke of the first ends in the gap of the second's relief."""
    board = board_with()
    other = next(iter(board.GetFootprints())).Duplicate(False).Cast()
    other.SetReference("C2")
    other.Move(V(3.4, 1.3))
    board.Add(other)
    assert "pad C2.1 of the same net" in explained(board, tmp_path)[0][1]


def test_what_the_rules_ask_decides_which_is_nearest() -> None:
    """Of two tracks the one with the larger distance to keep is the cause, though the other lies nearer."""
    board = board_with()
    track(board, 2.9, -4, 2.9, 4)
    far = pcbnew.NETINFO_ITEM(board, "LIVE")
    board.Add(far)
    line = pcbnew.PCB_TRACK(board)
    line.SetStart(V(4.0, -4))
    line.SetEnd(V(4.0, 4))
    line.SetWidth(pcbnew.FromMM(0.3))
    line.SetNet(far)
    board.Add(line)
    filled_on_the_left(board)   # as a pour drawn for the rule leaves it
    rule = """(version 1) (rule "live" (condition "A.NetName == 'LIVE'") (constraint clearance (min 3mm)))"""
    assert few_spokes(board, "GND", book(rule), 0.9)[0].why[0] == "a track of LIVE"   # both are in reach
    assert few_spokes(board, "GND", book(), 0.9)[0].why[0] == "a track of SIG"


def test_copper_without_a_spoke(tmp_path: Path) -> None:
    """A pad set to have no connection gets none, though the pour is all round it."""
    board = board_with()
    for pad in board.GetPads():
        pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_NONE)
    assert explained(board, tmp_path) == [(0, (NOT_DRAWN,) * 4)]


def test_as_text_and_data(tmp_path: Path) -> None:
    """Equal causes are counted in the text; the report has one for each spoke."""
    board = board_with()
    track(board, 2.2, -4, 2.2, 4)
    track(board, -2.2, -4, -2.2, 4)
    pcb = tmp_path / "text.kicad_pcb"
    pcbnew.SaveBoard(str(pcb), board)
    gap_check.fill(pcb, joints=True)
    (few,) = few_spokes(load_board(pcb), "GND", book(), 0.7)
    assert str(few) == "C1.1 top: 2 of 4; a track of SIG (2 times)"
    assert few.data() == {"pad": "C1.1", "side": "top", "x_mm": 0.0, "y_mm": 0.0, "spokes": 2,
                          "why": ["a track of SIG", "a track of SIG"]}
