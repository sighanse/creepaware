"""Tests for gap_check.py on small boards with known gaps (the board tests need pcbnew)."""
from __future__ import annotations

import dataclasses
import itertools
import math
import random
import types
from pathlib import Path
from typing import Any

import pytest

from creepaware._internal import areas, drawings, surface
from creepaware._internal import board_copper as bc
from creepaware._internal import gap_check as gc
from creepaware._internal import kicad_rules as kr
from creepaware._internal.errors import BoardError
from creepaware._internal.kicad import board as kb
from creepaware._internal.kicad.convert import taken

RULES = """(version 1)
(rule "mains to the rest" (condition "A.NetClass == 'Mains' && B.NetClass != 'Mains'")
  (constraint clearance (min 5mm)) (constraint creepage (min 6.4mm)))
(rule "rail to the rest" (condition "A.NetClass == 'Rail' && B.NetClass == 'Default'")
  (constraint creepage (min 4mm)))
(rule "C1 own pads" (condition "A.memberOfFootprint('C1') && B.memberOfFootprint('C1')")
  (constraint creepage (min 2mm)))"""


def book_of(text: str = RULES) -> kr.RuleBook:
    """Return rules with a Mains net LINE, a Rail net HOT and the custom rules of text."""
    warnings: list[str] = []
    classes = {name: kr.NetClass(name) for name in ("Default", "Mains", "Rail")}
    book = kr.RuleBook(classes, [("LINE", "Mains"), ("HOT", "Rail")], rules=kr.parse_rules(text, warnings))
    assert warnings == []
    return book


@pytest.mark.parametrize(("a", "b", "need"), [("LINE", "GND", 6.4), ("LINE", "HOT", 6.4), ("HOT", "GND", 4.0),
                                              ("VCC", "GND", 0.0)])
def test_needed_is_the_creepage_of_the_rules(a: str, b: str, need: float) -> None:
    """Creepage only, whichever net is named first; clearances are left to KiCad."""
    assert gc.needed(book_of(), a, b) == gc.needed(book_of(), b, a) == need
    assert gc.pairs(book_of(), [a, b]) == ([(*sorted((a, b)), need)] if need else [])


def test_a_rule_for_one_kind_of_copper_counts() -> None:
    """A rule on zones only still sets what the two nets need: the check doesn't tell kinds apart."""
    rules = """(rule z (condition "A.Type == 'Zone' && A.NetClass == 'Rail'") (constraint creepage (min 3mm)))"""
    assert gc.needed(book_of(rules), "GND", "HOT") == 3.0


def test_look_alike_nets_are_still_two_nets() -> None:
    """Two mains nets the rules can't tell apart are not one net: a rule on A.NetName != B.NetName applies."""
    rules = """(rule m (condition "A.NetClass == 'Mains' && B.NetClass == 'Mains' && A.NetName != B.NetName")
      (constraint creepage (min 3mm)))"""
    book = book_of(rules)
    book.patterns.append(("LIVE", "Mains"))
    assert book.alias("LINE") == book.alias("LIVE")
    assert gc.needed(book, "LINE", "LIVE") == 3.0
    assert gc.pairs(book, ["GND", "LINE", "LIVE", "VCC"]) == [("LINE", "LIVE", 3.0)]


def test_copper_without_a_net_does_not_answer_for_two_nets() -> None:
    """Two holes without a net come first in the list; what no rule asks of them must not be taken for A and B."""
    book = book_of('(rule "far" (condition "A.NetName != B.NetName") (constraint creepage (min 5mm)))')
    holes = f"{bc.NO_NET} at 1, 1)", f"{bc.NO_NET} at 2, 2)"
    assert ("A", "B", 5.0) in gc.pairs(book, [*holes, "A", "B"])


def test_copper_without_a_net_has_the_empty_name_in_a_rule() -> None:
    """A rule that leaves out copper without a net does so, whatever name the report gives that copper."""
    rule = '(rule m (condition "A.hasNetclass(\'Mains\'){}") (constraint creepage (min 5mm)))'
    loose = f"{bc.NO_NET} at 1.0, 2.0)"
    assert gc.needed(book_of(rule.format("")), "LINE", loose) == 5.0
    assert gc.needed(book_of(rule.format(" && B.NetName != ''")), "LINE", loose) == 0.0
    assert gc.pairs(book_of(rule.format(" && B.NetName != ''")), ["LINE", loose]) == []


def test_own_pads_need_a_rule_of_their_own() -> None:
    """Both sides the same single part, and no wider rule after it (KiCad: the last one wins)."""
    assert book_of().own_pad_creepage() == {"C1": 2.0}
    own = ("(rule o (condition \"A.memberOfFootprint('{}') && B.memberOfFootprint('{}')\")"
           " (constraint creepage (min 2mm)))")
    later = '(rule w (condition "A.NetClass == \'Rail\'") (constraint creepage (min 4mm)))'
    assert book_of(own.format("C1", "C2")).own_pad_creepage() == {}
    assert book_of(own.format("C*", "C*")).own_pad_creepage() == {}
    assert book_of(own.format("C1", "C1") + later).own_pad_creepage() == {}
    assert book_of(later + own.format("C1", "C1")).own_pad_creepage() == {"C1": 2.0}


OX, OY = 30.0, 20.0   # mm, where the board lies on the sheet


def board_with(*tracks: tuple[str, str, float, float]) -> Any:
    """Return a 100 x 100 mm board with a vertical 1 mm track (net, side, x, y middle; 10 mm long) each, and a zone."""
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM
    board = pcbnew.BOARD()
    edge = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
    edge.SetStart(pcbnew.VECTOR2I(mm(OX), mm(OY)))
    edge.SetEnd(pcbnew.VECTOR2I(mm(OX + 100), mm(OY + 100)))
    edge.SetLayer(pcbnew.Edge_Cuts)
    board.Add(edge)
    for net, side, x, y in tracks:
        if board.FindNet(net) is None:
            board.Add(pcbnew.NETINFO_ITEM(board, net))
        track = pcbnew.PCB_TRACK(board)
        track.SetStart(pcbnew.VECTOR2I(mm(OX + x), mm(OY + y - 5)))
        track.SetEnd(pcbnew.VECTOR2I(mm(OX + x), mm(OY + y + 5)))
        track.SetWidth(mm(1))
        track.SetLayer(pcbnew.F_Cu if side == "F" else pcbnew.B_Cu)
        track.SetNet(board.FindNet(net))
        board.Add(track)
    return board


def creepages(board: Any, book: kr.RuleBook, zones: Any = None, degree: int = surface.DEGREE) -> list[gc.Gap]:
    """Return what check() reports of the way along the surface (clearance: test_air_gaps.py)."""
    return [g for g in gc.check(board, book, zones, degree) if g.kind == gc.CREEPAGE]


def measured(board: Any) -> list[tuple[str, Any]]:
    """Return (layer, gap) of what check() reports."""
    return [(g.layer, g.gap) for g in creepages(board, book_of())]


def found(monkeypatch: pytest.MonkeyPatch, board: Any) -> list[tuple[str, Any]]:
    """Return (layer, gap) of what check() reports; an unfilled board passes for this test."""
    pcbnew = pytest.importorskip("pcbnew")
    zone = pcbnew.ZONE(board)   # filled copper far from everything: the check refuses a board without any
    zone.SetLayer(pcbnew.F_Cu)
    far = pcbnew.SHAPE_POLY_SET()
    far.NewOutline()
    for x, y in ((80, 80), (81, 80), (81, 81)):
        far.Append(pcbnew.FromMM(OX + x), pcbnew.FromMM(OY + y))
    monkeypatch.setattr(type(zone), "HasFilledPolysForLayer", lambda _self, _layer: True)
    monkeypatch.setattr(type(zone), "GetFilledPolysList", lambda _self, _layer: far)
    board.Add(zone)
    return measured(board)


def test_gap_on_one_layer_is_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mains and GND tracks 6 mm apart are reported at 6.0 mm; at 6.5 mm they pass."""
    near = found(monkeypatch, board_with(("LINE", "F", 40, 50), ("GND", "F", 47, 50)))
    assert near == [("top", pytest.approx(6.0, abs=0.05))]
    assert found(monkeypatch, board_with(("LINE", "F", 40, 50), ("GND", "F", 47.5, 50))) == []


def test_opposite_layers_count_only_round_the_edge(monkeypatch: pytest.MonkeyPatch) -> None:
    """Over each other in the middle is fine; 1 mm from the edge on both sides the way is 1 + 1.6 + 1 mm."""
    assert found(monkeypatch, board_with(("HOT", "F", 50, 50), ("GND", "B", 50, 50))) == []
    edge = found(monkeypatch, board_with(("HOT", "F", 1.5, 50), ("GND", "B", 1.5, 50)))
    assert edge == [("round the edge", pytest.approx(3.6, abs=0.05))]
    right = found(monkeypatch, board_with(("HOT", "B", 98.5, 50), ("GND", "F", 98.5, 50)))
    assert right == [("round the edge", pytest.approx(3.6, abs=0.05))]


def test_a_small_shortfall_is_not_lost_in_the_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    """0.015 mm short of the 6.4 mm from mains to the rest is reported, the exact distance is not."""
    assert found(monkeypatch, board_with(("LINE", "F", 40, 50), ("GND", "F", 47.385, 50)))
    assert found(monkeypatch, board_with(("LINE", "F", 40, 50), ("GND", "F", 47.4, 50))) == []


def test_rules_that_fit_no_net_are_no_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another board's rule file, or a mains net renamed: nothing was measured, so nothing passed."""
    with pytest.raises(BoardError, match="nothing was measured"):
        found(monkeypatch, board_with(("VCC", "F", 40, 50), ("GND", "F", 42, 50)))


def add_part(board: Any, ref: str, *pads: tuple[str, float, float]) -> None:
    """Put a part with round 2 mm pads (net, x, y) on the top side of board."""
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM
    part = pcbnew.FOOTPRINT(board)
    part.SetReference(ref)
    for net, x, y in pads:
        pad = pcbnew.PAD(part)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pcbnew.PAD.SMDMask())
        pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
        pad.SetSize(pcbnew.VECTOR2I(mm(2), mm(2)))
        pad.SetPosition(pcbnew.VECTOR2I(mm(OX + x), mm(OY + y)))
        if net:
            pad.SetNet(board.FindNet(net))
        part.Add(pad)
    board.Add(part)


def test_only_the_named_part_may_be_closer(monkeypatch: pytest.MonkeyPatch) -> None:
    """2.5 mm between C1's own pads is accepted by its rule, the same gap at C2 is not, nor 1.5 mm at C1."""
    pcbnew = pytest.importorskip("pcbnew")

    def parts_at(ref: str, pitch: float) -> list[str]:
        board = board_with(("HOT", "F", 10, 50), ("GND", "F", 90, 50))
        add_part(board, ref, ("HOT", 40, 50), ("GND", 40 + pitch, 50))
        monkeypatch.setattr(kb.Zone, "filled", lambda _zone, _layer: True)
        zone = pcbnew.ZONE(board)
        zone.SetLayer(pcbnew.F_Cu)
        zone.SetNet(board.FindNet("GND"))
        board.Add(zone)
        return [g.part for g in creepages(board, book_of())]
    assert parts_at("C1", 4.5) == ["C1"]
    assert parts_at("C2", 4.5) == [""]
    assert parts_at("C1", 3.5) == [""]


def test_other_copper_beside_a_named_part_is_not_its_pads() -> None:
    """The gap between two other parts' pads on C1's nets, or to a track that joins C1, is not accepted for C1."""
    board = board_with(("HOT", "F", 10, 50), ("GND", "F", 90, 50))
    add_part(board, "C1", ("HOT", 40, 50), ("GND", 44.5, 50))
    assert [g.part for g in creepages(board, book_of())] == ["C1"]
    add_part(board, "J1", ("HOT", 40, 58))
    add_part(board, "J2", ("GND", 44.5, 58))
    assert sorted(g.part for g in creepages(board, book_of())) == ["", "C1"]
    board = board_with(("HOT", "F", 40, 54), ("GND", "F", 90, 50))   # a track over the pad, 3 mm from the other pad
    add_part(board, "C1", ("HOT", 40, 50), ("GND", 44.5, 50))
    gaps = {g.part: g.gap for g in creepages(board, book_of())}
    assert set(gaps) == {"", "C1"}
    assert gaps["C1"] == pytest.approx(2.5, abs=0.03)
    assert gaps["C1"] < gaps[""] < 4


def test_a_rule_about_holes_counts_for_every_pad() -> None:
    """The check doesn't know whose hole is how large: such a rule is never passed over."""
    for condition in ("A.Hole_Size_X > 2mm", "A.Type == 'Pad' && !A.isPlated()"):
        book = book_of(f'(version 1)\n(rule r (condition "{condition}") (constraint creepage (min 8mm)))')
        assert gc.pairs(book, ["LINE", "GND"]) == [("GND", "LINE", 8.0)]


def test_zones_of_a_part_and_dimensions_are_copper() -> None:
    """A part's own zone is not board.Zones()'s, and KiCad gives no outline for a dimension: neither is lost."""
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM
    board = board_with(("HOT", "F", 40, 50), ("GND", "F", 90, 50))
    line = pcbnew.PCB_DIM_ALIGNED(board)
    line.SetLayer(pcbnew.F_Cu)
    line.SetStart(pcbnew.VECTOR2I(mm(OX + 42), mm(OY + 40)))
    line.SetEnd(pcbnew.VECTOR2I(mm(OX + 60), mm(OY + 40)))
    line.SetHeight(mm(3))
    board.Add(line)
    assert any(net.startswith(bc.NO_NET) for net in bc.copper_of(board))
    part = pcbnew.FOOTPRINT(board)
    zone = pcbnew.ZONE(part)
    zone.SetLayer(pcbnew.F_Cu)
    zone.SetZoneName("inside")
    part.Add(zone)
    board.Add(part)
    assert [z.name for z, _layer in bc.zones_of(board)] == ["inside"]
    part.SetReference("U7")
    with pytest.raises(BoardError, match=r"not filled: inside \(of U7\)"):
        bc.copper_of(board)
    assert "inside (of U7)" in gc.notes(book_of(), board, [])[0]   # route goes on without it, but says so


def refused(board: Any, rules: str = RULES) -> str:
    """Return what check() says when it gives up on board."""
    with pytest.raises(BoardError) as stop:
        creepages(board, book_of(rules))
    return str(stop.value)


def test_a_rule_for_one_part_is_not_passed_over() -> None:
    """A rule asking more round one part than its nets do can't be measured by net: the check says so."""
    board = board_with(("HOT", "F", 40, 50), ("GND", "F", 60, 50))
    add_part(board, "H1", ("HOT", 40, 50), ("GND", 60, 50))
    rule = "(rule r (condition \"A.memberOfFootprint('H1')\") (constraint creepage (min {}mm)))"
    assert "H1, GND / HOT: 5 mm" in refused(board, RULES + rule.format(5))
    assert gc.beyond_nets(book_of(RULES + rule.format(0.5)), board) == []


def test_drawings_on_copper_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """A line without a net 1 mm from mains is found; the same line on the silkscreen isn't copper."""
    pcbnew = pytest.importorskip("pcbnew")
    for layer, gaps in ((pcbnew.F_Cu, [("top", pytest.approx(1.0, abs=0.05))]), (pcbnew.F_SilkS, [])):
        board = board_with(("LINE", "F", 40, 50), ("GND", "F", 70, 50))
        line = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_SEGMENT)
        line.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(OX + 42), pcbnew.FromMM(OY + 45)))
        line.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(OX + 42), pcbnew.FromMM(OY + 55)))
        line.SetWidth(pcbnew.FromMM(1))
        line.SetLayer(layer)
        board.Add(line)
        assert found(monkeypatch, board) == gaps


def cut(board: Any, *points: tuple[float, float]) -> None:
    """Draw a closed line of straight pieces on the board's outline layer: a slot or a cut-out."""
    pcbnew = pytest.importorskip("pcbnew")
    for a, b in zip(points, points[1:] + points[:1], strict=True):
        piece = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_SEGMENT)
        piece.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(OX + a[0]), pcbnew.FromMM(OY + a[1])))
        piece.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(OX + b[0]), pcbnew.FromMM(OY + b[1])))
        piece.SetLayer(pcbnew.Edge_Cuts)
        board.Add(piece)


def slot(board: Any, width: float, end: float) -> None:
    """Cut an upright slot at x = 43.5 between tracks at 40 and 47, reaching end mm beyond theirs at both ends."""
    x0, x1, y0, y1 = 43.5 - width / 2, 43.5 + width / 2, 45 - end, 55 + end
    cut(board, (x0, y0), (x1, y0), (x1, y1), (x0, y1))


def test_a_slot_makes_the_way_longer(monkeypatch: pytest.MonkeyPatch) -> None:
    """6.0 mm straight is too close to mains; round a slot it is measured to the slot's corners and along its end."""
    def with_slot(width: float, end: float) -> list[tuple[str, Any]]:
        board = board_with(("LINE", "F", 40, 50), ("GND", "F", 47, 50))
        slot(board, width, end)
        return found(monkeypatch, board)
    assert with_slot(2, 3) == []
    round_it = 2 * (math.hypot(2.5, 1.0) - 0.5) + 2   # track ends are round, 0.5 mm; the slot 1 mm beyond them
    (layer, gap), other = with_slot(2, 1)   # round either end
    assert other == (layer, pytest.approx(gap, abs=0.01))
    assert layer == "top"
    assert round_it - 0.07 < gap <= round_it   # a sharp corner counts as round, like a cutter leaves it
    assert with_slot(1.0, 3) == []   # drawn at just the least width that counts, as most slots are
    assert with_slot(0.9, 3) == [("top", pytest.approx(6.0, abs=0.02))]   # too narrow: dirt bridges it


def test_a_slot_counts_by_the_pollution_degree() -> None:
    """A 1.2 mm slot makes the way long enough indoors; at degree 3 dirt bridges it, and 6.0 mm is too close."""
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 47, 50))
    slot(board, 1.2, 3)
    assert creepages(board, book_of()) == []
    [gap] = creepages(board, book_of(), degree=3)
    assert gap.gap == pytest.approx(6.0, abs=0.02)
    assert gap.rule
    assert "degree 3: a slot counts from 1.5 mm" in gc.method_of(board, 3).text()


def test_a_slot_is_a_way_to_the_other_side(monkeypatch: pytest.MonkeyPatch) -> None:
    """Straight through a slot 1 mm from both tracks: 1 + 1.6 + 1 mm, however narrow it is; a plain board has none."""
    tracks = ("HOT", "F", 41.5, 50), ("GND", "B", 41.5, 50)
    assert found(monkeypatch, board_with(*tracks)) == []
    for width in (0.5, 1.0):
        board = board_with(*tracks)
        cut(board, (43, 40), (43 + width, 40), (43 + width, 60), (43, 60))
        assert found(monkeypatch, board) == [("round the edge", pytest.approx(3.6, abs=0.02))]


def test_the_way_through_a_wall_may_slant(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tracks shifted along the edge, 2 mm between their ends: unrolled, the way over the edge is one straight line."""
    near = found(monkeypatch, board_with(("LINE", "F", 1.5, 40), ("GND", "B", 1.5, 53)))
    assert near == [("round the edge", pytest.approx(math.hypot(1.5 + 1.6 + 1.5, 3.0) - 1.0, abs=0.02))]


def test_an_unplated_hole_is_a_way_to_the_other_side(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 3 mm hole 1 mm from both tracks: the hole itself has no net, so only the two tracks are too close."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("HOT", "F", 40, 50), ("GND", "B", 40, 50))
    part = pcbnew.FOOTPRINT(board)
    hole = pcbnew.PAD(part)
    hole.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
    hole.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(3), pcbnew.FromMM(3)))
    hole.SetDrillSize(hole.GetSize())
    hole.SetLayerSet(pcbnew.PAD.UnplatedHoleMask())
    hole.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(OX + 43), pcbnew.FromMM(OY + 50)))
    part.Add(hole)
    board.Add(part)
    assert ("round the edge", pytest.approx(3.6, abs=0.02)) in found(monkeypatch, board)


def round_board(*centres: float) -> Any:
    """Return a board file with a 40 mm round board at each x."""
    pcbnew = pytest.importorskip("pcbnew")
    board = pcbnew.BOARD()
    for x in centres:
        circle = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_CIRCLE)
        circle.SetCenter(pcbnew.VECTOR2I(pcbnew.FromMM(x), 0))
        circle.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(x + 20), 0))
        circle.SetLayer(pcbnew.Edge_Cuts)
        board.Add(circle)
    return board


def test_any_shape_of_board_but_one_board() -> None:
    """A round board has an area; two boards in one file, or none, are refused."""
    pcbnew = pytest.importorskip("pcbnew")
    assert bc.outline(round_board(0)).size == pytest.approx(math.pi * pcbnew.FromMM(20) ** 2, rel=1e-3)
    for board, says in ((round_board(0, 50), "2 separate boards"), (round_board(), "not closed")):
        with pytest.raises(BoardError, match=says):
            bc.outline(board)


def test_rules_are_needed(tmp_path: Path) -> None:
    """No project file, or no creepage rule in it: no pass, whatever the board looks like."""
    pcb = tmp_path / "b.kicad_pcb"
    with pytest.raises(BoardError, match="no project file"):
        gc.rules_of(pcb)
    pcb.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
    with pytest.raises(BoardError, match=r"no creepage rule in b\.kicad_dru"):
        gc.rules_of(pcb)


def test_a_board_with_an_unfilled_zone_is_refused() -> None:
    """An unfilled board is no pass; one without any zone has nothing to fill and is measured."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 47, 50))
    assert measured(board) == [("top", pytest.approx(6.0, abs=0.05))]
    zone = pcbnew.ZONE(board)
    zone.SetLayer(pcbnew.F_Cu)
    zone.SetZoneName("pour")
    board.Add(zone)
    assert "zones not filled: pour" in refused(board)


@pytest.mark.parametrize("ring", ["GND", "VCC"])   # before and after LINE: the check takes a pair in that order
@pytest.mark.parametrize("x", [6, 50])
def test_copper_all_round_a_net_is_measured_to_its_inner_edge(x: float, ring: str) -> None:
    """A closed ring 3 mm from a mains track: 3 mm, also beside the board's edge, where the way is searched."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", x, 50), (ring, "F", x - 4, 50))
    corners = [(x - 4, 41), (x + 4, 41), (x + 4, 59), (x - 4, 59)]
    for a, b in zip(corners, corners[1:] + corners[:1], strict=True):
        side = pcbnew.PCB_TRACK(board)
        side.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(OX + a[0]), pcbnew.FromMM(OY + a[1])))
        side.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(OX + b[0]), pcbnew.FromMM(OY + b[1])))
        side.SetWidth(pcbnew.FromMM(1))
        side.SetLayer(pcbnew.F_Cu)
        side.SetNet(board.FindNet(ring))
        board.Add(side)
    assert measured(board) == [("top", pytest.approx(3.0, abs=0.03))] * 4, "each side of the ring is a place"


def test_shortcuts_find_the_same_pieces_as_growing_the_whole_net() -> None:
    """Growing the simpler net first, and only the copper near a piece, changes no piece and no distance."""
    pytest.importorskip("pcbnew")
    rng = random.Random(3)  # noqa: S311 (test data, not a secret)
    mm = 1_000_000

    def copper(boxes: int) -> areas.Area:
        """Return some boxes of 0.2 to 6 mm on a board of 60 mm."""
        out = []
        for _ in range(boxes):
            x, y = rng.randrange(60 * mm), rng.randrange(60 * mm)
            out.append(areas.rectangle(x, y, x + rng.randrange(mm // 5, 6 * mm), y + rng.randrange(mm // 5, 6 * mm)))
        return areas.side_by_side(out).merged()

    def outlines(pieces: list[areas.Area]) -> list[list[list[tuple[float, float]]]]:
        """Return the edges of every piece, wherever its outline starts and whichever way it goes."""
        return sorted(sorted(sorted(((x1, y1), (x2, y2))) for x1, y1, x2, y2 in surface.edges(p)) for p in pieces)
    nets = {f"n{i}": {0: copper(boxes)} for i, boxes in enumerate((40, 1, 3, 1, 12, 2))}
    close, met, none = bc.close_pieces(nets), 0, 0
    for a, b in itertools.permutations(nets, 2):
        for need in (0.7, 3.0):
            one, two = nets[a][0], nets[b][0]
            want = bc.meet(one, two, need).pieces()
            got = close(a, b, 0, need)
            assert outlines(got) == outlines(want)
            met, none = met + bool(got), none + (not got)
            for piece in got:
                low, _at = bc.distance(one, piece, need)
                assert not bc.meet(one, piece, low - 0.001) or low == 0
                assert bc.meet(one, piece, low + bc.SLACK + 0.001)
    assert met > 10   # both answers were tried
    assert none > 3


@pytest.mark.parametrize("round_", [False, True])
def test_a_pour_is_not_grown_whole_for_a_small_net(monkeypatch: pytest.MonkeyPatch, round_: bool) -> None:
    """Only its part near the other net, in either order, and the place and distance are those of the whole pour."""
    pcbnew = pytest.importorskip("pcbnew")
    mm, sizes, grown = 1_000_000, [], bc.grown

    def spot(x: int, y: int) -> areas.Area:
        """Return a piece of copper 2 mm wide."""
        if not round_:
            return areas.rectangle(x - mm, y - mm, x + mm, y + mm)
        out = pcbnew.SHAPE_POLY_SET()
        pcbnew.PCB_VIA(pcbnew.BOARD()).TransformShapeToPolygon(out, pcbnew.F_Cu, 0, bc.ARC, pcbnew.ERROR_OUTSIDE)
        out.Inflate(mm - out.BBox().GetWidth() // 2, pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, bc.ARC)
        out.Move(pcbnew.VECTOR2I(x, y))
        return taken(out)

    def noted(shape: areas.Area, grow: float) -> areas.Area:
        sizes.append(shape.corners)
        return grown(shape, grow)

    pour = areas.side_by_side(spot(5 * mm * (k % 20), 5 * mm * (k // 20)) for k in range(400))
    small = spot(47_500_000, 47_500_000)   # in the middle of four of them
    monkeypatch.setattr(bc, "grown", noted)
    close = bc.close_pieces({"pour": {0: pour}, "small": {0: small}})
    assert not close("pour", "small", 0, 0.45)
    assert not close("small", "pour", 0, 0.45)
    assert len(close("small", "pour", 0, 3.0)) == 4
    near = areas.side_by_side(close("pour", "small", 0, 3.0))
    assert max(sizes) < pour.corners / 20
    whole = bc.meet(pour, small, 3.0)   # grows it all
    assert near.less(whole).size + whole.less(near).size < 1e-4 * whole.size


# ------------------------------------------------- added after faults planted in gap_check.py went unnoticed


def test_the_place_is_in_page_coordinates() -> None:
    """A gap is reported where the second net comes near, as KiCad shows it, and one over the edge at the edge."""
    [gap] = creepages(board_with(("LINE", "B", 40, 30), ("GND", "B", 47, 30)), book_of())
    assert (gap.net, gap.other, gap.layer, gap.need) == ("GND", "LINE", "bottom", 6.4)
    assert gap.x == pytest.approx(OX + 40, abs=0.6)
    assert gap.y == pytest.approx(OY + 30, abs=0.1)
    [gap] = creepages(board_with(("HOT", "F", 1.5, 70), ("GND", "B", 1.5, 70)), book_of())
    assert gap.x == pytest.approx(OX, abs=0.01)
    assert OY + 65 <= gap.y <= OY + 75


def test_the_farthest_rule_sets_how_far_from_the_edge_copper_counts() -> None:
    """3 mm from the edge on one side, 1 mm on the other: 5.6 mm is too little for mains, whatever the rail asks."""
    board = board_with(("LINE", "F", 3.5, 50), ("GND", "B", 1.5, 50), ("HOT", "F", 60, 50))
    assert measured(board) == [("round the edge", pytest.approx(5.6, abs=0.03))]


def test_the_least_distance_counts_itself() -> None:
    """A rule that asks exactly TINY is measured; less can't be told from nothing."""
    rule = "(rule r (condition \"A.NetClass == 'Mains'\") (constraint creepage (min {}mm)))"
    for mm, asked in ((gc.TINY, True), (gc.TINY / 2, False)):
        book = book_of(rule.format(mm))
        assert gc.asks(book) is asked
        assert bool(gc.pairs(book, ["GND", "LINE"])) is asked


def test_the_rule_named_is_one_that_fits_and_asks_as_much() -> None:
    """Not a rule for other nets that asks the same, nor one for these nets that asks less."""
    other = ("(rule other (condition \"A.NetClass == 'Rail' && B.NetClass == 'Rail'\")"
             " (constraint creepage (min 6.4mm)))")
    less = "(rule less (condition \"A.NetClass == 'Mains'\") (constraint creepage (min 3mm)))"
    assert gc.rule_behind(book_of(other + less + RULES), "GND", "LINE", 6.4) == "mains to the rest"
    assert gc.rule_behind(book_of(other + less), "GND", "LINE", 6.4) == ""


def test_two_measurements_of_one_place() -> None:
    """Two gaps are the same one when nets, side, distance and place agree."""
    one = gc.Gap("A", "B", "top", 6.4, 5.0, 10.0, 20.0)
    assert gc.same_place(one, one)
    assert gc.same_place(one, dataclasses.replace(one, gap=5.0 + bc.SLACK, x=10.0 + gc.SAME / 2))
    for change in ({"net": "C"}, {"layer": "bottom"}, {"gap": 5.0 + 3 * bc.SLACK}, {"x": 10.0 + 2 * gc.SAME},
                   {"y": 20.0 - 2 * gc.SAME}):
        assert not gc.same_place(one, dataclasses.replace(one, **change))


def test_places_the_parts_alone_cause_are_told_apart(tmp_path: Path) -> None:
    """Pads 3 mm apart are too close whatever is routed; a track beside a pad is not the part's fault."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("HOT", "F", 10, 50), ("GND", "F", 90, 50), ("GND", "F", 24, 80))
    add_part(board, "R1", ("HOT", 40, 40), ("GND", 45, 40))
    add_part(board, "R2", ("HOT", 20, 80))
    pcb, book = tmp_path / "b.kicad_pcb", book_of()
    pcbnew.SaveBoard(str(pcb), board)
    told = gc.tell_apart(gc.check(board, book), pcb, book)
    assert {(g.x < OX + 30, g.without_tracks) for g in told if g.kind == gc.CREEPAGE} == {(True, False), (False, True)}
    assert {g.without_tracks for g in told} == {True, False}
    assert [", also without tracks" in gc.line(g) for g in told] == [g.without_tracks for g in told]
    assert gc.data(told[0])["without_tracks"] is told[0].without_tracks


def test_a_board_whose_parts_need_no_distance(tmp_path: Path) -> None:
    """Only tracks carry the nets that do: without them nothing is left to measure, and nothing is claimed."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 45, 50))
    pcb, book = tmp_path / "b.kicad_pcb", book_of()
    pcbnew.SaveBoard(str(pcb), board)
    told = gc.tell_apart(gc.check(board, book), pcb, book)
    assert told
    assert {g.without_tracks for g in told} == {None}
    assert "without_tracks" not in gc.data(told[0])


def test_each_part_uses_its_own_rule_only() -> None:
    """Two parts with rules of their own: each may be as close as its rule says, but not one part to the other."""
    own = "".join(f"(rule {r} (condition \"A.memberOfFootprint('{r}') && B.memberOfFootprint('{r}')\")"
                  f" (constraint creepage (min {mm}mm)))" for r, mm in (("C1", 2), ("C2", 3)))
    rules = RULES.replace("C1", "C9") + own

    def parts(*, apart: float, pitch: float = 4.0) -> list[str]:
        board = board_with(("HOT", "F", 10, 50), ("GND", "F", 90, 50))
        add_part(board, "C1", ("HOT", 40, 40), ("GND", 40 + pitch, 40))
        add_part(board, "C2", ("HOT", 40, 40 + apart), ("GND", 45, 40 + apart))
        return sorted(g.part for g in creepages(board, book_of(rules)))
    assert parts(apart=20) == ["C1", "C2"]   # 2 and 3 mm, exactly what the rules allow
    assert parts(apart=20, pitch=3.95) == ["", "C2"]
    assert "" in parts(apart=3)   # C1's rail pad 3 mm from C2's ground pad


def test_what_a_rule_asks_beyond_the_nets() -> None:
    """Between two parts it names, whichever way round; nothing within a net, or between a part's own pads."""
    board = board_with(("HOT", "F", 10, 50), ("GND", "F", 90, 50))
    add_part(board, "H1", ("HOT", 40, 50), ("GND", 60, 50))
    add_part(board, "H2", ("GND", 80, 50))
    both = ("(rule b (condition \"A.memberOfFootprint('H1') && B.memberOfFootprint('{}')\")"
            " (constraint creepage (min 5mm)))")
    assert gc.beyond_nets(book_of(RULES + both.format("H2")), board) == ["H2, GND / HOT: 5 mm", "H1, HOT / GND: 5 mm"]
    assert gc.beyond_nets(book_of(RULES + both.format("H3")), board) == []
    assert gc.beyond_nets(book_of(RULES + both.format("H1")), board) == []
    library = "(rule b (condition \"A.memberOfFootprint('Lib:*')\") (constraint creepage (min 5mm)))"
    assert "H2, GND / HOT: 5 mm" in gc.beyond_nets(book_of(RULES + library), board)


def test_copper_without_a_net_is_told_awayby_its_place() -> None:
    """Each pad without a net is one of its own; a zone without one goes by its name, and an unfilled one is named."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", 40, 50))
    add_part(board, "X1", ("", 10, 20), ("", 30, 20))
    assert set(bc.copper_of(board)) == {"LINE", f"{bc.NO_NET} at 40.0, 40.0)", f"{bc.NO_NET} at 60.0, 40.0)"}
    zone = pcbnew.ZONE(board)
    zone.SetLayer(pcbnew.F_Cu)
    zone.SetNet(board.FindNet("LINE"))
    board.Add(zone)
    with pytest.raises(BoardError, match="zones not filled: LINE"):
        bc.copper_of(board)
    assert "LINE" in bc.copper_of(board, [])   # the caller says which zones count: none


@pytest.mark.parametrize(("has", "pieces", "full"), [(True, 1, True), (True, 0, False), (False, 1, False)])
def test_an_emptied_zone_is_not_filled(has: bool, pieces: int, full: bool) -> None:
    """KiCad says a zone has fills after they were taken out: only copper counts."""
    fill = types.SimpleNamespace(OutlineCount=lambda: pieces)
    zone = types.SimpleNamespace(HasFilledPolysForLayer=lambda _layer: has, GetFilledPolysList=lambda _layer: fill)
    assert kb.Zone(zone).filled(0) is full


def test_exactly_enough_beside_a_slot_passes() -> None:
    """Where the way is searched instead of grown, exactly the distance asked is enough, and 0.05 mm less is not."""
    for x, gaps in ((47.4, []), (47.35, [("top", pytest.approx(6.35, abs=0.02))])):
        board = board_with(("LINE", "F", 40, 50), ("GND", "F", x, 50))
        cut(board, (43, 58), (45, 58), (45, 62), (43, 62))   # beside the straight way, not in it
        assert measured(board) == gaps


def test_a_named_part_is_compared_with_every_net_and_kind_of_copper() -> None:
    """A rule for one part is not missed when only parts no rule names have the other net, or it is on zones only."""
    board = board_with(("GND", "F", 40, 50), ("VCC", "F", 60, 50))
    add_part(board, "H1", ("GND", 10, 20))
    add_part(board, "R9", ("VCC", 50, 20))
    rule = "(rule b (condition \"A.memberOfFootprint('H1'){}\") (constraint creepage (min 5mm)))"
    assert gc.beyond_nets(book_of(rule.format("")), board) == ["H1, GND / no net: 5 mm", "H1, GND / VCC: 5 mm"]
    assert "H1, GND / VCC: 5 mm" in gc.beyond_nets(book_of(rule.format(" && B.Type == 'Zone'")), board)


def test_a_parts_own_stricter_rule_is_measured() -> None:
    """An optocoupler's own rule asks more than its nets' rule, or its nets have none: its pads must keep it."""
    own = """(rule opto (condition "A.memberOfFootprint('U1') && B.memberOfFootprint('U1')")
      (constraint creepage (min 9mm)))"""
    for nets, rules in ((("LINE", "GND"), RULES + own), (("VCC", "GND"), own)):
        for away, short in ((10.5, True), (11.1, False)):   # pads of 2 mm
            board = board_with(*((net, "F", 20 + 30 * k, 80) for k, net in enumerate(nets)))
            add_part(board, "U1", (nets[0], 40, 40), (nets[1], 40 + away, 40))
            pads = [g for g in creepages(board, book_of(rules), []) if g.rule == "own pads of U1"]
            assert [(g.need, g.part) for g in pads] == ([(9.0, "")] if short else [])
            assert all(8.47 < g.gap <= 8.501 for g in pads)


OWN = """(rule own (condition "A.memberOfFootprint('U1') && B.memberOfFootprint('U1')")
  (constraint creepage (min {}mm)))"""


def test_a_pad_without_a_net_keeps_its_parts_own_distance() -> None:
    """The open pin of an optocoupler is metal as well; between two open pins KiCad asks nothing."""
    board = board_with(("LINE", "F", 20, 80), ("GND", "F", 60, 80))
    add_part(board, "U1", ("LINE", 40, 40), ("", 48.5, 40), ("", 48.5, 43))
    gaps = creepages(board, book_of(RULES + OWN.format(9)), [])
    assert {(g.net.partition(" at")[0], g.other, g.rule) for g in gaps} == {("(no net", "LINE", "own pads of U1")}
    assert min(g.gap for g in gaps) == pytest.approx(6.5, abs=0.03)


def test_a_hole_without_copper_is_no_pad() -> None:
    """KiCad keeps the hole for a part's peg as a pad: a part's own rule asks nothing of it."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", 20, 80), ("GND", "F", 60, 80))
    add_part(board, "U1", ("LINE", 40, 40), ("", 45, 40))
    [peg] = [p for p in board.GetPads() if not p.GetNetname()]
    peg.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
    peg.SetDrillSize(peg.GetSize())
    assert gc.stricter(book_of(OWN.format(9)), board, {"U1": 9.0}) == []
    peg.SetDrillSize(pcbnew.VECTOR2I(1000, 1000))   # now with copper round it
    assert len(gc.stricter(book_of(OWN.format(9)), board, {"U1": 9.0})) == 1


@pytest.mark.parametrize("last", [0, 1])
def test_two_parts_of_one_name_both_keep_its_rule(last: int) -> None:
    """A slip that KiCad allows: neither part may hide the other, whichever comes last in the file."""
    board = board_with(("LINE", "F", 20, 80), ("GND", "F", 60, 80), ("VCC", "F", 80, 80))
    parts = [(("LINE", 40, 40), ("GND", 45, 40)), (("VCC", 70, 20), ("VCC", 80, 20))]
    for pads in (parts[last], parts[1 - last]):
        add_part(board, "U1", *pads)
    gaps = [g for g in creepages(board, book_of(OWN.format(9)), []) if {g.net, g.other} == {"LINE", "GND"}]
    assert [(g.need, g.rule) for g in gaps] == [(9.0, "own pads of U1")]


def test_what_a_part_draws_keeps_the_check_from_judging_its_own_rule() -> None:
    """Copper drawn inside a part is none of its pads: a stricter rule for it is refused, not passed over."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", 20, 80), ("GND", "F", 60, 80))
    add_part(board, "U1", ("LINE", 40, 40), ("GND", 60, 40))
    assert creepages(board, book_of(OWN.format(9)), []) == []
    part = board.FindFootprintByReference("U1")
    drawn = pcbnew.PCB_SHAPE(part, pcbnew.SHAPE_T_SEGMENT)
    drawn.SetStart(pcbnew.VECTOR2I_MM(OX + 45, OY + 39))
    drawn.SetEnd(pcbnew.VECTOR2I_MM(OX + 45, OY + 41))
    drawn.SetLayer(pcbnew.F_Cu)
    part.Add(drawn)
    with pytest.raises(BoardError, match="requires more of a part than of its nets"):
        creepages(board, book_of(OWN.format(9)), [])


def test_a_part_with_three_nets_may_use_its_own_rule() -> None:
    """A transistor's pads as close as its own rule says are accepted; a hair closer they are not."""
    for pitch, part in ((4.5, "C1"), (3.9, "")):   # pads of 2 mm; the rule asks 2 mm
        board = board_with(("HOT", "F", 10, 80), ("GND", "F", 90, 80), ("VCC", "F", 50, 80))
        add_part(board, "C1", ("HOT", 40, 50), ("GND", 40 + pitch, 50), ("VCC", 40, 60))
        assert [(g.net, g.other, g.part) for g in creepages(board, book_of())] == [("GND", "HOT", part)]


def test_the_place_is_where_the_two_are_nearest() -> None:
    """Not the middle of all copper that is too close: here a spur at one end of a long track."""
    pcbnew = pytest.importorskip("pcbnew")

    def board_of(*cuts: tuple[float, float, float, float]) -> Any:
        board = board_with()
        for net, x1, y1, x2, y2 in (("LINE", 10.0, 30.0, 90.0, 30.0), ("GND", 10.0, 36.5, 90.0, 36.5),
                                    ("GND", 85.0, 36.5, 85.0, 34.0)):
            if board.FindNet(net) is None:
                board.Add(pcbnew.NETINFO_ITEM(board, net))
            track = pcbnew.PCB_TRACK(board)
            track.SetStart(pcbnew.VECTOR2I_MM(OX + x1, OY + y1))
            track.SetEnd(pcbnew.VECTOR2I_MM(OX + x2, OY + y2))
            track.SetWidth(pcbnew.FromMM(1))
            track.SetNet(board.FindNet(net))
            board.Add(track)
        for x1, y1, x2, y2 in cuts:
            cut(board, (x1, y1), (x2, y1), (x2, y2), (x1, y2))
        return board
    [gap] = creepages(board_of(), book_of())
    assert (gap.x, gap.y) == pytest.approx((OX + 85, OY + 30.5), abs=0.2)   # on the edge of LINE
    [gap] = creepages(board_of((20, 32, 22, 34)), book_of())   # beside a cut-out the way is searched, not grown
    assert (gap.x, gap.y) == pytest.approx((OX + 85, OY + 30.5), abs=0.2)   # on the edge of LINE
    assert gap.gap == pytest.approx(3, abs=0.03)


def test_the_wall_of_a_plated_hole_is_copper() -> None:
    """A pad beside its hole, or smaller than it: the wall of the hole comes closer than the pad, on both sides."""
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM
    board = board_with(("LINE", "F", 40, 50), ("LINE", "B", 40, 50), ("GND", "F", 90, 50))
    add_part(board, "H1", ("GND", 47.5, 50))
    pad = board.FindFootprintByReference("H1").Pads()[0]
    pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    pad.SetLayerSet(pcbnew.PAD.PTHMask())
    pad.SetDrillSize(pcbnew.VECTOR2I(mm(4), mm(4)))
    pad.SetOffset(pcbnew.VECTOR2I(mm(6), 0))
    gaps = creepages(board, book_of(), [])
    assert [g.layer for g in gaps] == ["top", "bottom"]
    assert all(4.95 < g.gap <= 5.001 for g in gaps)


def test_what_a_part_draws_on_copper_is_of_that_part() -> None:
    """A rule on the part T1 asks more of its drawn copper and its zones too: not measured, so no pass."""
    pcbnew = pytest.importorskip("pcbnew")
    rules = RULES + """(rule t (condition "A.memberOfFootprint('T1')") (constraint creepage (min 9mm)))"""
    for zone in (False, True):
        board = board_with(("LINE", "F", 40, 50), ("GND", "F", 60, 50))
        add_part(board, "T1")
        part = board.FindFootprintByReference("T1")
        item = pcbnew.ZONE(part) if zone else pcbnew.PCB_SHAPE(part, pcbnew.SHAPE_T_SEGMENT)
        if not zone:
            item.SetWidth(pcbnew.FromMM(1))
            item.SetStart(pcbnew.VECTOR2I_MM(OX + 50, OY + 45))
            item.SetEnd(pcbnew.VECTOR2I_MM(OX + 50, OY + 55))
        item.SetLayer(pcbnew.F_Cu)
        part.Add(item)
        assert any(line.startswith("T1, ") for line in gc.beyond_nets(book_of(rules), board))
        assert gc.idle_rules(book_of(rules), board) == ["rail to the rest", "C1 own pads"]


def test_a_part_without_a_reference_is_still_a_part() -> None:
    """KiCad finds it with a wildcard or by its library name; copper of no part at all is never found."""
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 90, 50))
    add_part(board, "", ("GND", 60, 50))
    for name in ("*", "Lib:Part"):
        rule = f"""(rule t (condition "A.memberOfFootprint('{name}')") (constraint creepage (min 9mm)))"""
        assert gc.beyond_nets(book_of(RULES + rule), board) == ["(no reference), GND / no net: 9 mm",
                                                                "(no reference), GND / LINE: 9 mm"]


def test_a_text_longer_than_its_box_counts() -> None:
    """KiCad prints the letters past the box."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", 40, 50))
    box = pcbnew.PCB_TEXTBOX(board)
    box.SetStart(pcbnew.VECTOR2I_MM(OX + 60, OY + 48))
    box.SetEnd(pcbnew.VECTOR2I_MM(OX + 62, OY + 52))
    box.SetLayer(pcbnew.F_Cu)
    box.SetText("HHHHHHHHHHHH")
    board.Add(box)
    (_net, _side, shape, part), = drawings.on_copper(board)
    assert part == ""
    assert shape.box[2] - shape.box[0] > 4_000_000


def test_a_rule_that_fits_nothing_is_named() -> None:
    """A slip in a class name drops a distance without a word otherwise; C1 is no part of the board either."""
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 50, 50))
    slip = RULES.replace("'Mains' && B", "'Manis' && B")
    assert gc.idle_rules(book_of(), board) == ["rail to the rest", "C1 own pads"]
    assert gc.idle_rules(book_of(slip), board) == ["mains to the rest", "rail to the rest", "C1 own pads"]
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 50, 50), ("HOT", "F", 60, 50))
    add_part(board, "C1", ("LINE", 60, 70), ("HOT", 70, 70))
    assert gc.idle_rules(book_of(), board) == []


def test_a_rule_between_look_alike_nets_is_no_idle_rule() -> None:
    """Two nets no rule can tell apart are both tried; with one of them the rule has nothing to fit."""
    book = book_of("""(rule m (condition "A.NetClass == 'Mains' && B.NetClass == 'Mains' && A.NetName != B.NetName")
      (constraint creepage (min 3mm)))""")
    book.patterns.append(("LIVE", "Mains"))
    assert book.alias("LINE") == book.alias("LIVE")
    assert gc.idle_rules(book, board_with(("LINE", "F", 40, 50), ("LIVE", "F", 50, 50))) == []
    assert gc.idle_rules(book, board_with(("LINE", "F", 40, 50), ("GND", "F", 50, 50))) == ["m"]


def test_a_fill_that_failed_stops(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Zones KiCad could not fill are never taken for filled: the message says why."""
    monkeypatch.setattr("creepaware._internal.kicad_cli._run",
                        lambda *_a: types.SimpleNamespace(returncode=3, stderr="no board"))
    with pytest.raises(BoardError, match=r"could not fill .*no board"):
        gc.fill(tmp_path / "b.kicad_pcb")


def test_copper_past_the_edge_is_measured_from_the_edge() -> None:
    """What is milled away is no copper: two pads half off the board are as close as what is left of them."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", 60, 60), ("GND", "F", 90, 60))
    add_part(board, "U1", ("LINE", -0.5, 40), ("GND", -0.5, 45))
    for pad in board.FindFootprintByReference("U1").Pads():   # diamonds: their nearest corners lie off the board
        pad.SetShape(pcbnew.PAD_SHAPE_RECT)
        pad.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(2), pcbnew.FromMM(2)))
        pad.SetOrientationDegrees(45)
    gaps = creepages(board, book_of(), [])
    half = 2 ** 0.5 - 0.5   # mm, of what is left along the edge
    assert [round(g.gap, 1) for g in gaps] == [round(5 - 2 * half, 1)]


def test_a_plated_edge_is_refused() -> None:
    """Its copper is in no drawing, so no answer would be right."""
    book = book_of()
    book.edge_plating = True
    with pytest.raises(BoardError, match="edge is plated"):
        creepages(board_with(("LINE", "F", 20, 50), ("GND", "F", 60, 50)), book, [])


def test_what_the_check_leaves_out_is_told() -> None:
    """A part's rule under LEAST, one that fits nothing, and a countersunk hole."""
    pcbnew = pytest.importorskip("pcbnew")
    board = board_with(("LINE", "F", 20, 50), ("GND", "F", 60, 50))
    add_part(board, "H1", ("", 80, 80))
    pad = board.FindFootprintByReference("H1").Pads()[0]
    pad.SetAttribute(pcbnew.PAD_ATTRIB_NPTH)
    pad.SetDrillSize(pcbnew.VECTOR2I(pcbnew.FromMM(3), pcbnew.FromMM(3)))
    assert gc.notes(book_of(), board, []) == []
    pad.SetFrontPostMachiningMode(pcbnew.PAD_DRILL_POST_MACHINING_MODE_COUNTERSINK)
    pad.SetFrontPostMachiningSize(pcbnew.FromMM(6))
    small = book_of(RULES + "(rule fine (condition \"A.memberOfFootprint('H1')\") (constraint creepage (min 0.5mm)))")
    told = gc.notes(small, board, ["lost"])
    words = "'lost'", "H1, no net / GND: 0.5 mm", "of H1 "
    assert [word in text for word, text in zip(words, told, strict=True)] == [True] * 3


def test_a_place_may_be_told_twice_once_for_each_way() -> None:
    """3 mm apart: too little along the surface and through the air, each with what it needs and by which rule."""
    gaps = gc.check(board_with(("LINE", "F", 40, 50), ("GND", "F", 44, 50)), book_of(), [])
    assert [(g.kind, g.need, g.rule) for g in gaps] == [(gc.CREEPAGE, 6.4, "mains to the rest"),
                                                        (gc.CLEARANCE, 5.0, "mains to the rest")]
    assert "mm of 5 through the air at" in gc.line(gaps[1])
    assert "mm of 6.4 along the surface at" in gc.line(gaps[0])
    assert [gc.data(g)["kind"] for g in gaps] == ["creepage", "clearance"]
    assert not gc.same_place(*gaps)


def test_a_place_found_from_both_sides_of_the_board_is_told_once() -> None:
    """Copper on both sides at an edge: from the top of one net to the bottom of the other, and the other way."""
    tracks = [(net, side, x, 6) for net, x in (("LINE", 40), ("GND", 44)) for side in "FB"]
    gaps = creepages(board_with(*tracks), book_of(), [])
    assert len({gc.line(g) for g in gaps}) == len(gaps)
    assert [g.layer for g in gaps].count("round the edge") == 1


def test_a_clearance_rule_that_fits_nothing_is_named_too() -> None:
    """A slip in its net's or part's name drops a distance as silently as in a creepage rule."""
    text = """(rule slip (condition "A.NetName == 'LINNE'") (constraint clearance (min 5mm)))
      (rule part (condition "A.memberOfFootprint('U7')") (constraint clearance (min 5mm)))
      (rule fine (condition "A.memberOfFootprint('U1')") (constraint clearance (min 5mm)))
      (rule small (condition "A.NetName == 'LINNE'") (constraint clearance (min 0.3mm)))"""
    board = board_with(("LINE", "F", 40, 50), ("GND", "F", 60, 50))
    add_part(board, "U1", ("LINE", 20, 20), ("GND", 30, 20))
    assert gc.idle_rules(book_of(text), board) == ["slip", "part"]
