"""Tests for route_signals.py's pure parts: option checks, net selection, safe output paths, DRC and hole rules."""
from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

import pytest

from creepaware._internal import board_files, board_settings, explain, route_options, route_signals, sigroute, tries
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_files import OUT_DIR, check_out, fresh, need_file
from creepaware._internal.board_model import LAYERS, Board, Obstacle, Pad, Route
from creepaware._internal.board_reader import pad_shape, read_board
from creepaware._internal.exact_check import check, track_break
from creepaware._internal.final_checks import drc, ignored, unconnected, uncounted, violations
from creepaware._internal.geometry import Capsule, Circle, Polygon, bbox, distance
from creepaware._internal.kicad import board as kb
from creepaware._internal.net_choice import (
    PLANE_NETS,
    WIDE,
    Wanted,
    carries_current,
    default_nets,
    find_planes,
    hint_ground,
    left_to_pour,
    neck_widths,
    select_nets,
    tell_no_connects,
    tell_unknown,
    tell_unpoured,
)
from creepaware._internal.one_run import Attempt, Routed, cost, open_pads, unfinished
from creepaware._internal.route_report import drawn_before
from creepaware._internal.route_runs import Way, other_orders, reorder
from creepaware._internal.route_signals import main
from creepaware._internal.router_rules import BoardRules
from creepaware._internal.router_settings import Settings


@pytest.mark.parametrize("bad", ["0", "-0.2", "nan", "inf"])
def test_sizes_must_be_positive(bad: str) -> None:
    """--cell and --planes refuse zero, negative, NaN and infinite sizes (a zero cell divided by zero before)."""
    with pytest.raises(argparse.ArgumentTypeError, match="positive"):
        route_options.positive(bad)
    assert route_options.positive("0.15") == 0.15


@pytest.mark.parametrize("bad", ["-1", "100000000"])
def test_rounds_must_be_in_range(bad: str) -> None:
    """--negotiate takes 0 to MAX_ROUNDS rounds: -1 used to mean none, a huge count loops for days."""
    assert route_options._rounds("0") == 0
    with pytest.raises(argparse.ArgumentTypeError, match="rounds must be 0 to"):
        route_options._rounds(bad)


@pytest.mark.parametrize("bad", ["1e-6", "5"])
def test_grid_step_must_be_in_range(bad: str) -> None:
    """--cell refuses a step that would need a huge grid or miss every gap."""
    assert route_options.cell_size("0.2") == 0.2
    with pytest.raises(argparse.ArgumentTypeError, match="grid step"):
        route_options.cell_size(bad)


def test_out_may_not_overwrite_the_reserve_board() -> None:
    """--out naming the --reserve board (the planned pours) is refused before anything is read."""
    out = str(OUT_DIR / "plan.kicad_pcb")
    with pytest.raises(SystemExit, match=r"plan\.kicad_pcb of an input board"):
        main(["--pcb", "x.kicad_pcb", "--out", out, "--reserve", out])


def test_out_may_lie_anywhere_but_replaces_nothing_unasked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new name beside the board is fine; one whose files are there needs --overwrite, inside out/ it doesn't."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path / "out")
    pcb, out = tmp_path / "in.kicad_pcb", tmp_path / "routed.kicad_pcb"
    check_out(out, [pcb], overwrite=False)
    out.with_suffix(".kicad_pro").touch()   # somebody's project settings
    with pytest.raises(SystemExit, match=r"replace routed.kicad_pro.*--overwrite"):
        check_out(out, [pcb], overwrite=False)
    check_out(out, [pcb], overwrite=True)
    (tmp_path / "out").mkdir()
    (tmp_path / "out/routed.kicad_pcb").touch()
    check_out(tmp_path / "out/routed.kicad_pcb", [pcb], overwrite=False)


@pytest.mark.parametrize(("pcb", "out"), [("a.kicad_pcb", "a.kicad_pcb"), ("a-filled.kicad_pcb", "a.kicad_pcb"),
                                          ("a.kicad_pcb", "x/../a.kicad_pcb")])
def test_no_file_of_a_run_replaces_its_input(pcb: str, out: str, tmp_path: Path) -> None:
    """The input board is safe from the routed board and from its filled copy, --overwrite or not."""
    with pytest.raises(SystemExit, match="never overwritten"):
        check_out(tmp_path / out, [tmp_path / pcb], overwrite=True)


def test_drawn_nets_are_told(capsys: pytest.CaptureFixture[str]) -> None:
    """Nets the board's own tracks complete are told apart from those with only some."""
    pads = [Pad(net, frozenset({0}), Circle(x, y, 0.5), x, y)
            for net, y in (("A", 1.0), ("B", 5.0), ("C", 9.0)) for x in (1.0, 9.0)]
    laid = [Obstacle(net, frozenset({0}), Capsule(1.0, y, x, y, 0.1), "track")
            for net, y, x in (("A", 1.0, 9.0), ("B", 5.0, 4.0))]
    laid.append(Obstacle("C", frozenset({0}), Capsule(4.0, 9.0, 6.0, 9.0, 0.1), "track"))
    model = Board((0.0, 0.0, 10.0, 10.0), laid, pads)
    assert drawn_before(model, ["A", "B", "C"]) == {"complete": ["A"], "partly": ["B"], "loose": {"C": 1}}
    assert "1 of the nets are complete with them, 1 have some" in capsys.readouterr().out


def test_a_board_must_be_named_when_the_project_gives_none(monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    """Without creepaware.toml the command asks for a board, and writes beside no input board."""
    monkeypatch.setattr(board_settings, "load", lambda _table: board_settings.Defaults())
    with pytest.raises(SystemExit):
        main([])
    assert "name the board to route" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["x.kicad_pcb", "--pcb", "y.kicad_pcb"])
    assert "name the board once" in capsys.readouterr().err
    with pytest.raises(SystemExit, match=r"board .*x.kicad_pcb missing"):   # past the --out checks
        main(["--pcb", "x.kicad_pcb"])
    for option in ("--poured", "--nets", "--exclude", "--full-width", "--plane-nets"):
        with pytest.raises(SystemExit):
            main([option, "x.kicad_pcb"])
        assert "x.kicad_pcb was read as a net" in capsys.readouterr().err
    for argv in (["x.kicad_pcb", "--cell", "0.1"], ["--cell", "0.1", "x.kicad_pcb"]):
        with pytest.raises(SystemExit, match=r"board .*x.kicad_pcb missing"):
            main(argv)


def test_default_nets_leave_out_pours_planes_and_single_pads() -> None:
    """The nets a pour or plane carries, one-pad nets and KiCad's unconnected-... nets are not routed."""
    pads = [Pad(net, frozenset({0}), Circle(i, 0, 0.5), i, 0.0) for i, net in enumerate(
        ["A", "A", "HOT", "HOT", "GND", "GND", "LONE", "unconnected-(U1-Pad3)", "unconnected-(U1-Pad3)", "", ""])]
    model = Board((0.0, 0.0, 10.0, 1.0), [], pads)
    assert default_nets(model, {"HOT"}, ["GND"]) == ["A"]
    assert default_nets(model, set(), ["GND"]) == ["A", "HOT"]
    assert default_nets(model, set(), ()) == ["A", "GND", "HOT"]


def test_only_kicads_own_names_are_open_pins(capsys: pytest.CaptureFixture[str]) -> None:
    """A net of the user's called unconnected_alarm is routed; pads of an open pin are left out, and that is told."""
    pads = [Pad(net, frozenset({0}), Circle(i, 0, 0.5), i, 0.0) for i, net in enumerate(
        ["unconnected_alarm", "unconnected_alarm", "unconnected-(U1-NC-Pad3)", "unconnected-(U1-NC-Pad3)"])]
    model = Board((0.0, 0.0, 10.0, 1.0), [], pads)
    assert default_nets(model, set(), ()) == ["unconnected_alarm"]
    tell_no_connects(model, ["unconnected_alarm"])
    assert "not routed, pins the schematic leaves open: unconnected-(U1-NC-Pad3) (" in capsys.readouterr().out
    tell_no_connects(model, ["unconnected-(U1-NC-Pad3)"])
    assert capsys.readouterr().out == ""


def test_new_drc_violations_are_told_by_place_not_only_by_count() -> None:
    """A violation of a known type at a new place is new; one that moved away doesn't hide it."""
    def report(*places: tuple[float, float]) -> dict[str, object]:
        return {"violations": [{"type": "clearance", "items": [{"pos": {"x": x, "y": y}}]} for x, y in places]}
    before, after = violations(report((1, 1), (2, 2))), violations(report((1, 1), (5, 5)))
    assert sum((after - before).values()) == 1
    assert [k for k, _ in after - before] == ["clearance"]


def test_hole_rules_see_the_drill_size(tmp_path: Path) -> None:
    """A rule on A.Hole_Size_X keeps its larger gap from big drills only (drills used to have no size)."""
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps({"net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]}}),
                   encoding="utf-8")
    (tmp_path / "b.kicad_dru").write_text('(version 1)(rule big (condition "A.Hole_Size_X > 1mm") '
                                          '(constraint hole_clearance (min 2mm)))', encoding="utf-8")
    rules = BoardRules(kr.load(pro))
    width = rules.width("S")
    big = Obstacle("", frozenset({0, 1}), Circle(0, 0, 1.0), "npth", "H1")
    small = Obstacle("", frozenset({0, 1}), Circle(0, 0, 0.3), "npth", "H2")
    assert rules.inflate("S", big, "track") == pytest.approx(width / 2 + 2.0)
    assert rules.inflate("S", small, "track") == pytest.approx(width / 2 + 0.25)


def test_a_vias_own_hole_keeps_the_hole_clearance() -> None:
    """A via with a narrow ring keeps further off than ring and gap ask: KiCad measures from its hole too."""
    rules = BoardRules(kr.RuleBook({"Default": kr.NetClass("Default", 0.127, 0.127, 0.5, 0.3)}))   # hole gap 0.25
    for kind in ("track", "pad", "via", "zone"):
        ob = Obstacle("B", frozenset({0}), Capsule(0, 0, 5, 0, 0.0635), kind)
        assert rules.inflate("A", ob, "via") == rules.air("A", ob, "via") == pytest.approx(0.15 + 0.25)
        assert rules.inflate("A", ob, "track") == pytest.approx(0.0635 + 0.127)
        assert rules.reason("A", ob, "via") == "hole clearance"
        assert rules.inflate("B", ob, "via") == 0
    wide = BoardRules(kr.RuleBook({"Default": kr.NetClass("Default", 0.25, 0.127, 0.8, 0.4)}))
    ob = Obstacle("B", frozenset({0}), Capsule(0, 0, 5, 0, 0.0635), "track")
    assert wide.inflate("A", ob, "via") == pytest.approx(0.4 + 0.25)
    assert wide.reason("A", ob, "via") != "hole clearance"


def test_select_nets(capsys: pytest.CaptureFixture[str]) -> None:
    """Patterns are KiCad wildcards; --planes adds the plane nets; excludes win; a pattern matching nothing warns."""
    names = ["+5V", "D[0]", "GND", "TBUS", "XCAP_MID"]
    every = ["+5V", "D[0]", "TBUS", "XCAP_MID"]
    assert select_nets(names, every, None, [], ()) == every
    assert select_nets(names, every, None, ["X*"], ["GND"]) == ["+5V", "D[0]", "TBUS", "GND"]
    assert select_nets(names, every, ["D[0]", "T?US"], [], ()) == ["D[0]", "TBUS"]
    assert capsys.readouterr().err == ""
    assert select_nets(names, every, ["NOPE*"], [], ()) == []
    assert "'NOPE*' matches no net" in capsys.readouterr().err


def test_fresh_removes_a_planted_symlink(tmp_path: Path) -> None:
    """An output path that is a symlink is unlinked first, so the write can't go through it to another file."""
    target = tmp_path / "project.kicad_pro"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "out.kicad_pro"
    link.symlink_to(target)
    assert fresh(link) == link
    assert not link.exists()
    assert target.read_text(encoding="utf-8") == "keep"
    plain = tmp_path / "plain.kicad_pro"
    plain.write_text("x", encoding="utf-8")
    assert fresh(plain).read_text(encoding="utf-8") == "x"   # a real file is left for the write to replace


def test_need_names_what_is_missing(tmp_path: Path) -> None:
    """A missing input exits with a message naming it, not a pcbnew or FileNotFoundError trace."""
    with pytest.raises(SystemExit, match="project file"):
        need_file(tmp_path / "x.kicad_pro", "project file")


def _rules(text: str) -> BoardRules:
    """Return board rules with a 0.8 / 0.4 mm via and the custom rules of text."""
    warnings: list[str] = []
    book = kr.RuleBook({"Default": kr.NetClass("Default", 0.2, 0.25, 0.8, 0.4)}, rules=kr.parse_rules(text, warnings))
    assert warnings == []
    return BoardRules(book)


def test_a_via_counts_at_its_larger_side() -> None:
    """KiCad's via may be wider on one side: read at the size on top, the other side would come too close."""
    pcbnew = pytest.importorskip("pcbnew")
    board = pcbnew.BOARD()
    via = pcbnew.PCB_VIA(board)
    via.Padstack().SetMode(pcbnew.PADSTACK.MODE_FRONT_INNER_BACK)
    via.SetWidth(pcbnew.F_Cu, pcbnew.FromMM(0.8))
    via.SetWidth(pcbnew.B_Cu, pcbnew.FromMM(1.6))
    board.Add(via)
    assert [o.shape for o in read_board(board).obstacles if o.kind == "via"] == [Circle(0.0, 0.0, 0.8)]


def test_the_wall_of_a_plated_hole_beside_its_pad_is_copper() -> None:
    """Its creepage counts from there; a hole within its pad adds nothing."""
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM
    for offset, count in ((0, 1), (6, 3)):   # one outline for both sides; the pad and the wall on each side
        board = pcbnew.BOARD()
        part = pcbnew.FOOTPRINT(board)
        part.SetReference("H1")
        pad = pcbnew.PAD(part)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
        pad.SetLayerSet(pcbnew.PAD.PTHMask())
        pad.SetSize(pcbnew.F_Cu, pcbnew.VECTOR2I(mm(5), mm(5)))
        pad.SetDrillSize(pcbnew.VECTOR2I(mm(4), mm(4)))
        pad.SetOffset(pcbnew.F_Cu, pcbnew.VECTOR2I(mm(offset), 0))
        part.Add(pad)
        board.Add(part)
        copper = [o for o in read_board(board).obstacles if o.kind == "pad_tht"]
        assert len(copper) == count
        assert min(bbox(o.shape)[0] for o in copper) == pytest.approx(-2.5 if not offset else -2.0, abs=0.03)
        assert {o.ref for o in copper} == {"H1"}


def test_via_keep_from_pads_and_drills() -> None:
    """SMD pads: the physical hole clearance; drills: hole to hole, by a via's or a pad's rule; else nothing."""
    rules = _rules("""(version 1)
(rule "no via in pad" (condition "A.Type == 'Via' && B.Pad_Type == 'SMD'")
  (constraint physical_hole_clearance (min 0.2mm)))
(rule "via to via" (condition "A.Type == 'Via' && B.Type == 'Via'") (constraint hole_to_hole (min 1mm)))""")
    both, dot = frozenset({0, 1}), Circle(0, 0, 0.2)
    assert rules.via_keep("A", Obstacle("A", both, dot, "pad", "R1")) == pytest.approx(0.2 + 0.2)
    assert rules.via_keep("A", Obstacle("A", both, dot, "hole", "J1")) == pytest.approx(0.2 + 0.25)
    assert rules.via_keep("A", Obstacle("A", both, dot, "hole")) == pytest.approx(0.2 + 1.0)   # no ref: a via's
    assert rules.via_keep("A", Obstacle("A", both, dot, "pad_tht", "J1")) == 0.0


def test_via_keep_counts_a_physical_hole_clearance_both_ways() -> None:
    """Within one net: the via's hole (0.4 mm) to other copper, and a drill to the via's ring (0.8 mm)."""
    rules = _rules("""(version 1)
(rule "off own legs" (condition "A.Type == 'Via' && B.Pad_Type == 'Through-hole' && A.Net == B.Net")
  (constraint physical_hole_clearance (min 0.9mm)))
(rule "via to via" (condition "A.Type == 'Via' && B.Type == 'Via'")
  (constraint physical_hole_clearance (min 0.5mm)))""")
    both, dot = frozenset({0, 1}), Circle(0, 0, 0.2)
    for kind, ref, want in (("pad_tht", "J1", 0.2 + 0.9), ("hole", "J1", 0.4 + 0.9), ("via", "", 0.2 + 0.5),
                            ("hole", "", 0.4 + 0.5), ("npth", "H1", 0.2 + 0.25), ("track", "", 0.0)):
        assert rules.via_keep("A", Obstacle("A", both, dot, kind, ref)) == pytest.approx(want), (kind, ref)


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs KiCad's DRC")
def test_the_exact_check_finds_the_vias_kicad_finds_too_close_to_holes_of_their_net(tmp_path: Path) -> None:
    """A via beside a pad's hole and two vias side by side, each a little too close and just far enough."""
    pcbnew = pytest.importorskip("pcbnew")
    text = """(version 1)
(rule "via and holes" (condition "A.Type == 'Via' && A.Net == B.Net && B.Type != 'Track'")
  (constraint physical_hole_clearance (min 0.9mm)))"""
    board = pcbnew.BOARD()
    board.Add(pcbnew.NETINFO_ITEM(board, "A"))
    net, mm = board.FindNet("A"), pcbnew.FromMM
    # pad hole 0.55 + ring 0.4 + 0.9 = 1.85 mm (the via's hole asks for 1.75); hole 0.2 + ring 0.4 + 0.9 = 1.5 mm
    legs, vias = [(20, 1.80), (30, 1.90)], [(40, 1.45), (50, 1.55)]
    for x, _apart in legs:
        part = pcbnew.FOOTPRINT(board)
        part.SetReference(f"J{x}")
        pad = pcbnew.PAD(part)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
        pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
        pad.SetSize(pcbnew.VECTOR2I(mm(1.3), mm(1.3)))
        pad.SetDrillSize(pcbnew.VECTOR2I(mm(1.1), mm(1.1)))
        pad.SetLayerSet(pad.PTHMask())
        pad.SetNumber("1")
        part.Add(pad)
        board.Add(part)
        part.SetPosition(pcbnew.VECTOR2I(mm(x), mm(20)))
        pad.SetNet(net)
    spots = [x + apart for x, apart in legs + vias] + [x for x, _apart in vias]
    route = Route("A", vias=[Circle(x, 20, 0.4) for x in spots])
    found = check(read_board(board), [route], _rules(text))
    for v in route.vias:
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(mm(v.x), mm(v.y)))
        via.SetWidth(mm(0.8))
        via.SetDrill(mm(0.4))
        via.SetNet(net)
        board.Add(via)
    pcb = tmp_path / "holes.kicad_pcb"
    board.Save(str(pcb))
    pcb.with_suffix(".kicad_dru").write_text(text + "\n", encoding="utf-8")
    kicad = {x for kind, at in violations(drc(pcb, tmp_path / "drc.json", creepage=False))
             if kind == "hole_clearance" for x, _y in at}
    assert {int(x // 10) for x in kicad} == {2, 4}
    assert {int(float(p.split("via (")[1].split(",")[0]) // 10) for p in found} == {2, 4}


def test_via_size_is_worked_out_once_per_net(monkeypatch: pytest.MonkeyPatch) -> None:
    """The router asks for it at each look at a route's copper: the rules are gone through the first time only."""
    book = kr.RuleBook({"Default": kr.NetClass("Default"), "Big": kr.NetClass("Big", 0.2, 0.25, 1.2, 0.6)},
                       [("B*", "Big")])
    want = {net: book.via(net) for net in ("A", "B1")}
    asked: list[str] = []

    def ask(_book: kr.RuleBook, net: str) -> tuple[float, float]:
        asked.append(net)
        return want[net]

    monkeypatch.setattr(kr.RuleBook, "via", ask)
    rules = BoardRules(book)
    assert [rules.via(net) for net in ("A", "B1", "A", "B1")] == [want["A"], want["B1"]] * 2
    assert want["A"] != want["B1"]
    assert asked == ["A", "B1"]


def test_answers_are_shared_between_parts_no_rule_names() -> None:
    """A thousand parts cost one cache entry, not a thousand."""
    rules = _rules("(version 1)")
    for k in range(1000):
        rules.via_keep("A", Obstacle("B", frozenset({0}), Circle(0, 0, 0.2), "pad", f"R{k}"))
    assert len(rules._cache) == 1


def test_a_part_a_rule_names_has_answers_of_its_own() -> None:
    """Whichever part is asked about first, the named one keeps its larger distance and the others don't get it."""
    named, other = (Obstacle("B", frozenset({0}), Circle(0, 0, 0.2), "pad", ref) for ref in ("U1", "R1"))
    text = "(rule far (condition \"B.memberOfFootprint('U1')\") (constraint clearance (min 3mm)))"
    for order in ((named, other), (other, named)):
        rules = _rules(text)
        gaps = {ob.ref: rules.inflate("A", ob, "track") - 0.125 for ob in order}
        assert gaps == {"U1": pytest.approx(3.0), "R1": pytest.approx(0.2)}
        assert rules.same_kind(named) != rules.same_kind(other)


@pytest.mark.parametrize(("kind", "fits", "fails"), [
    ("pad", "B.Pad_Type == 'SMD' && B.Hole_Size_X == 0", "B.isPlated()"),
    ("pad_edge", "B.Pad_Type == 'Edge connector' && B.Hole_Size_Y == 0", "B.isPlated()"),
    ("pad_tht", "B.Pad_Type == 'Through-hole' && B.isPlated() && B.Hole_Size_X > 9mm", "B.Type == 'Via'"),
    ("pad_npth", "B.Pad_Type == 'NPTH, mechanical' && B.Hole_Size_Y > 9mm", "B.isPlated()"),
    ("via", "B.Type == 'Via' && B.isPlated()", "B.Type == 'Pad'"),
    ("track", "B.Type == 'Track'", "B.Type == 'Via'"),
    ("zone", "B.Type == 'Zone'", "B.Type == 'Track'"),
    ("drawing", "B.Type == 'Graphic'", "B.Type == 'Track'"),
])
@pytest.mark.parametrize("mover", ["track", "via"])
def test_what_a_rule_sees_of_the_router_and_an_obstacle(kind: str, fits: str, fails: str, mover: str) -> None:
    """A condition true of the two items counts, one true of another kind doesn't; a hole of unknown size may fit."""
    ob = Obstacle("B", frozenset({0}), Circle(0, 0, 0.2), kind, "" if kind in {"via", "track"} else "U1")
    kinds = {"track": "Track", "via": "Via"}
    other = kinds["via" if mover == "track" else "track"]
    for condition, gap in ((f"A.Type == '{kinds[mover]}' && {fits}", 3.0), (f"A.Type == '{other}' && {fits}", 0.0),
                           (f"A.Type == '{kinds[mover]}' && {fails}", 0.0)):
        rules = _rules(f'(rule r (condition "{condition}") (constraint clearance (min 3mm)))')
        half = 0.125 if mover == "track" else 0.4
        assert (rules.inflate("A", ob, mover) - half >= 3.0) == (gap > 0), condition


@pytest.mark.parametrize(("other", "kind", "ref", "track", "via"), [
    ("", "edge", "", 0.7, 0.7),            # past half the copper
    ("", "keepout", "", 0.0, 0.0),
    ("", "no_tracks", "", 0.0, None),
    ("", "no_vias", "", None, 0.0),
    ("", "no_pour", "", None, None),       # for what is poured only
    ("B", "track", "", 0.2, 0.2),
    ("A", "track", "", None, None),        # its own net: no distance at all
    ("", "track", "", 0.2, 0.2),
    ("B", "hole", "J1", 0.3, 0.6),         # a via's own hole, 0.2 mm inside its copper, keeps 0.8 mm from it
    ("A", "hole", "J1", None, 0.6),
    ("", "npth", "H1", 0.3, 0.6),
    ("", "mask", "U1", 0.05, 0.05),
])
def test_how_far_each_kind_of_thing_is_kept_from(other: str, kind: str, ref: str, track: float | None,
                                                 via: float | None) -> None:
    """The distance past the edge of a 0.25 mm track and a 0.8 mm via (0.4 mm hole), for each kind of obstacle."""
    rules = _rules("")
    book = rules.book
    book.edge_clearance, book.hole_clearance, book.hole_to_hole, book.mask_gap = 0.7, 0.3, 0.8, 0.05
    ob = Obstacle(other, frozenset({0}), Circle(0, 0, 0.2), kind, ref)
    for mover, half, want in (("track", 0.125, track), ("via", 0.4, via)):
        assert rules.inflate("A", ob, mover) == pytest.approx(0.0 if want is None else half + want)
    assert rules.via_keep("A", ob) == pytest.approx(1.0 if kind in {"hole", "npth"} else 0.0)   # 0.2 + 0.8


def test_a_rule_tells_holes_and_edges_apart_by_what_passes() -> None:
    """Rules for one kind of hole, or for tracks or vias only, count for just those."""
    dot = Circle(0, 0, 0.2)
    pad, bare, via = (Obstacle("B", frozenset({0}), dot, kind, ref)
                      for kind, ref in (("hole", "J1"), ("npth", "H1"), ("hole", "")))
    edge = Obstacle("", frozenset({0}), dot, "edge")
    for condition, counts in (("A.Type == 'Track' && B.Pad_Type == 'NPTH, mechanical'", [("track", bare)]),
                              ("A.Type == 'Track' && B.Pad_Type == 'Through-hole' && B.isPlated()", [("track", pad)]),
                              ("A.Type == 'Track' && B.Type == 'Via'", [("track", via)]),
                              ("A.Type == 'Via' && B.Type == 'Pad'", [("via", pad), ("via", bare)])):
        rules = _rules(f'(rule r (condition "{condition}") (constraint hole_clearance (min 3mm)))')
        far = [(mover, ob) for mover in ("track", "via") for ob in (pad, bare, via)
               if rules.inflate("A", ob, mover) >= 3]
        assert far == counts, condition
    for kind, mover in (("Track", "track"), ("Via", "via")):
        rules = _rules(f"(rule r (condition \"A.Type == '{kind}'\") (constraint edge_clearance (min 3mm)))")
        assert [m for m in ("track", "via") if rules.inflate("A", edge, m) >= 3] == [mover]


def test_creepage_is_asked_of_other_nets_copper_only() -> None:
    """Nothing within a net or to what is no copper; copper without a net counts, for a track without one too."""
    rules = _rules("(rule r (constraint creepage (min 3mm)))")
    dot = Circle(0, 0, 0.2)
    for net, other, kind, want in (("A", "B", "track", 3.0), ("A", "A", "track", 0.0), ("A", "", "drawing", 3.0),
                                   ("", "", "drawing", 3.0), ("A", "", "keepout", 0.0), ("A", "", "edge", 0.0)):
        assert rules.creepage(net, Obstacle(other, frozenset({0}), dot, kind)) == want, (net, other, kind)


def test_a_kept_answer_is_the_one_a_fresh_start_gives() -> None:
    """Whatever was asked before, in any order: no question may get the kept answer of another."""
    text = """(rule a (condition "A.Type == 'Via' && B.Type == 'Via'") (constraint hole_to_hole (min 1mm)))
(rule b (condition "A.memberOfFootprint('U1') && B.NetName == 'A'") (constraint clearance (min 2mm)))
(rule c (condition "A.NetName == 'B' && B.Type == 'Zone'") (constraint creepage (min 4mm)))
(rule d (condition "A.Type == 'Via' && B.Pad_Type == 'SMD'") (constraint physical_hole_clearance (min 0.7mm)))
(rule e (condition "A.NetName != B.NetName && B.Type == 'Graphic'") (constraint clearance (min 1.5mm)))"""
    kinds = ("pad", "pad_tht", "pad_npth", "track", "via", "hole", "npth", "zone", "drawing", "edge", "keepout",
             "no_tracks", "no_vias", "no_pour")
    obstacles = [Obstacle(net, frozenset({0}), Circle(0, 0, 0.2), kind, ref)
                 for net in ("", "A", "B", "C") for kind in kinds for ref in ("", "U1", "R1")]

    def answers(rules: BoardRules, net: str, ob: Obstacle) -> tuple[float, ...]:
        return (rules.inflate(net, ob, "track"), rules.inflate(net, ob, "via"), rules.air(net, ob, "track"),
                rules.air(net, ob, "via"), rules.creepage(net, ob), rules.via_keep(net, ob))
    asked = [(net, ob) for net in ("A", "B", "C") for ob in obstacles]
    fresh = [answers(_rules(text), net, ob) for net, ob in asked]
    kept = _rules(text)
    assert [answers(kept, net, ob) for net, ob in asked] == fresh
    kept = _rules(text)
    assert [answers(kept, net, ob) for net, ob in reversed(asked)] == fresh[::-1]


def test_an_open_net_is_unfinished_but_a_plane_its_pour_joins_is_not() -> None:
    """The exit code goes by this list: open pads count, except on a plane net whose pour reaches them all."""
    assert unfinished({}, {}) == []
    assert unfinished({"B": 1, "A": 2}, {}) == ["A", "B"]
    assert unfinished({"GND": 1}, {"GND": [[1, 2, 3]]}) == []
    assert unfinished({"GND": 1}, {"GND": [[1, 2], [3]]}) == ["GND"]


def test_drawings_on_copper_are_obstacles() -> None:
    """A line, a ring and a text on copper keep tracks away; the ring's middle stays free, silkscreen is ignored."""
    pcbnew = pytest.importorskip("pcbnew")
    mm, vec, board = pcbnew.FromMM, pcbnew.VECTOR2I, pcbnew.BOARD()
    for kind, layer, end in ((pcbnew.SHAPE_T_SEGMENT, pcbnew.F_Cu, 10), (pcbnew.SHAPE_T_CIRCLE, pcbnew.B_Cu, 5),
                             (pcbnew.SHAPE_T_SEGMENT, pcbnew.F_SilkS, 10)):
        shape = pcbnew.PCB_SHAPE(board, kind)
        shape.SetStart(vec(0, 0))
        shape.SetEnd(vec(mm(end), 0))
        shape.SetWidth(mm(1))
        shape.SetLayer(layer)
        board.Add(shape)
    text = pcbnew.PCB_TEXT(board)
    text.SetText("REV A")
    text.SetPosition(vec(mm(30), 0))
    text.SetLayer(pcbnew.F_Cu)
    board.Add(text)
    drawn = [o for o in read_board(board).obstacles if o.kind == "drawing"]
    assert len(drawn) == 3
    [ring] = [o for o in drawn if o.layers == {1}]
    line, word = sorted((o for o in drawn if o.layers == {0}), key=lambda o: distance(o.shape, 5, 0))
    assert distance(line.shape, 5, 2) == pytest.approx(1.5, abs=0.01)
    assert distance(ring.shape, 0, 0) == pytest.approx(4.5, abs=0.01)
    assert distance(ring.shape, 0, 5) < 0
    assert distance(word.shape, 30, 0) < 0


def test_what_is_hidden_or_has_a_net_of_its_own() -> None:
    """A hidden text prints nothing; a shape and a mask opening keep the net they are given."""
    pcbnew = pytest.importorskip("pcbnew")
    board = pcbnew.BOARD()
    board.Add(net := pcbnew.NETINFO_ITEM(board, "A"))
    part = pcbnew.FOOTPRINT(board)
    part.SetReference("U1")
    board.Add(part)
    part.Reference().SetLayer(pcbnew.F_Cu)
    part.Reference().SetVisible(False)
    for layer in (pcbnew.F_Cu, pcbnew.F_Mask):
        shape = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_SEGMENT)
        shape.SetEnd(pcbnew.VECTOR2I_MM(5, 0))
        shape.SetWidth(pcbnew.FromMM(1))
        shape.SetLayer(layer)
        shape.SetNet(net)
        board.Add(shape)
    assert [(o.kind, o.net) for o in read_board(board).obstacles if o.kind in {"drawing", "mask"}] == [
        ("drawing", "A"), ("mask", "A")]
    part.Reference().SetVisible(True)
    assert [(o.kind, o.net, o.ref) for o in read_board(board).obstacles if o.ref] == [("drawing", "", "U1")]


@pytest.mark.parametrize("bridges", [False, True])
def test_mask_openings_of_a_part_that_may_bridge_are_left(bridges: bool) -> None:
    """KiCad's own setting of the part, for a net tie or a solder jumper."""
    pcbnew = pytest.importorskip("pcbnew")
    board = pcbnew.BOARD()
    part = pcbnew.FOOTPRINT(board)
    part.SetReference("JP1")
    part.SetAllowSolderMaskBridges(bridges)
    shape = pcbnew.PCB_SHAPE(part, pcbnew.SHAPE_T_SEGMENT)
    shape.SetEnd(pcbnew.VECTOR2I_MM(5, 0))
    shape.SetWidth(pcbnew.FromMM(1))
    shape.SetLayer(pcbnew.F_Mask)
    part.Add(shape)
    board.Add(part)
    assert [o.ref for o in read_board(board).obstacles if o.kind == "mask"] == ([] if bridges else ["JP1"])


def test_mask_openings_belong_to_the_pads_in_them() -> None:
    """A drawn opening keeps every track out; over pads of one net it lets that net in; over two nets it is left."""
    pcbnew = pytest.importorskip("pcbnew")
    mm, vec, board = pcbnew.FromMM, pcbnew.VECTOR2I, pcbnew.BOARD()
    part = pcbnew.FOOTPRINT(board)
    part.SetReference("U1")
    board.Add(part)
    for number, (net, x) in enumerate((("A", 20), ("A", 22), ("A", 40), ("B", 42)), 1):
        info = board.FindNet(net) or pcbnew.NETINFO_ITEM(board, net)
        board.Add(info)
        pad = pcbnew.PAD(part)
        pad.SetNumber(str(number))
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pad.SMDMask())
        pad.SetSize(pcbnew.F_Cu, vec(mm(1), mm(1)))
        pad.SetPosition(vec(mm(x), 0))
        pad.SetNet(info)
        part.Add(pad)
    for x, layer in ((0, pcbnew.F_Mask), (5, pcbnew.B_Mask), (21, pcbnew.F_Mask), (21, pcbnew.B_Mask),
                     (41, pcbnew.F_Mask)):
        shape = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
        shape.SetStart(vec(mm(x - 2), mm(-2)))
        shape.SetEnd(vec(mm(x + 2), mm(2)))
        shape.SetFilled(True)
        shape.SetWidth(0)
        shape.SetLayer(layer)
        board.Add(shape)
    masks = [o for o in read_board(board).obstacles if o.kind == "mask"]
    assert sorted((round(bbox(o.shape)[0]) + 2, o.net, *o.layers) for o in masks) == [
        (0, "", 0), (5, "", 1), (21, "", 1), (21, "A", 0)]
    book = kr.RuleBook({"Default": kr.NetClass("Default", 0.2, 0.25, 0.8, 0.4)}, mask_gap=0.05)
    rules = BoardRules(book)
    own, none = (next(o for o in masks if o.net == net) for net in ("A", ""))
    assert rules.inflate("A", own, "track") == 0
    assert rules.inflate("B", own, "track") == pytest.approx(0.125 + 0.05)
    assert rules.inflate("A", none, "via") == pytest.approx(0.4 + 0.05)


def test_a_pads_own_clearance_and_mask_opening_count() -> None:
    """A fiducial keeps the clearance set on it and its wide mask opening; its footprint's clearance is the fallback."""
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM
    board = pcbnew.BOARD()
    for ref, own, parts, margin in (("F1", 0.5, None, 0.3), ("F2", None, 0.35, None), ("F3", None, None, 0.6),
                                    ("F4", 0.1, 0.9, None)):
        part = pcbnew.FOOTPRINT(board)
        part.SetReference(ref)
        pad = pcbnew.PAD(part)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pad.SMDMask())
        pad.SetSize(pcbnew.F_Cu, pcbnew.VECTOR2I(mm(1), mm(1)))
        part.Add(pad)
        if own is not None:
            pad.SetLocalClearance(mm(own))
        if parts is not None:
            part.SetLocalClearance(mm(parts))
        if margin is not None:
            pad.SetLocalSolderMaskMargin(mm(margin))
        board.Add(part)
    pads = {o.ref: o for o in read_board(board).obstacles}
    assert {r: (o.clearance, o.opening) for r, o in pads.items()} == {
        "F1": (0.5, 0.3), "F2": (0.35, 0.0), "F3": (0.0, 0.6), "F4": (0.1, 0.0)}
    book = kr.RuleBook({"Default": kr.NetClass("Default", 0.2, 0.25, 0.8, 0.4)}, mask_gap=0.05)
    rules = BoardRules(book)
    keep = {r: round(rules.inflate("A", o, "track") - 0.125, 3) for r, o in pads.items()}
    assert keep == {"F1": 0.5, "F2": 0.35, "F3": 0.65, "F4": 0.2}   # one of its own only adds to the class's 0.2
    assert [rules.reason("A", pads[r], "track") for r in ("F1", "F3", "F4")] == [
        "clearance set on the pad itself", "the pad's opening in the solder mask", "net class 'Default'"]


def test_a_net_left_to_its_pour_is_named(capsys: pytest.CaptureFixture[str]) -> None:
    """A plane net that is not routed is said to be so: "every net complete" doesn't cover it."""
    assert left_to_pour(["GND"], ["A"]) == ["GND"]
    assert "not routed, left to its pour: GND" in capsys.readouterr().out
    assert left_to_pour(["GND"], ["A", "GND"]) == left_to_pour([], ["A"]) == []
    assert capsys.readouterr().out == ""


def test_plane_nets_are_found_on_the_board(capsys: pytest.CaptureFixture[str]) -> None:
    """Patterns are KiCad wildcards; a name of the user's that finds nothing is told, the default isn't."""
    names = {"/GND", "0V", "A"}
    assert find_planes(names, ["*GND", "0V", "0?"]) == ("/GND", "0V")
    assert find_planes(names, PLANE_NETS) == find_planes(names, []) == ()
    assert capsys.readouterr().err == ""
    assert find_planes(names, ["0V", "gnd"]) == ("0V",)
    assert "plane net 'gnd' matches no net" in capsys.readouterr().err


@pytest.mark.parametrize(("nets", "planes", "patterns", "told"), [
    (["/pwr/GND", "A"], (), PLANE_NETS, "/pwr/GND"), (["0v"], (), list(PLANE_NETS), "0v"),
    (["A", "GND_SENSE"], (), PLANE_NETS, ""), (["AGND"], ("GND",), PLANE_NETS, ""), (["0V"], (), [], "")])
def test_a_likely_ground_routed_as_a_signal_is_told(nets: list[str], planes: tuple[str, ...], patterns: list[str],
                                                    told: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Only while the names are the default ones and find none: else the user has chosen."""
    hint_ground(nets, planes, patterns)
    out = capsys.readouterr().out
    assert (f"--plane-nets {told}\n" in out) if told else not out


def test_a_name_that_fits_nothing_is_told(capsys: pytest.CaptureFixture[str]) -> None:
    """--poured takes whole net names, --full-width patterns of nets and classes; what is there is passed over."""
    tell_unknown(["+HV", "GND"], ["+HV", "HV"], ["Mains", "+*", "Rial"], ["Mains", "Default"])
    assert capsys.readouterr().err.splitlines() == [
        "warning: --poured names no net on the board: HV", "warning: --full-width matches no net or net class: Rial"]


def test_reason_names_the_rule_behind_a_gap() -> None:
    """The largest gap decides: a creepage rule by name, else the net class, else what the obstacle is."""
    rules = _rules("""(version 1)
(rule "mains to low voltage" (condition "A.NetName == 'L'") (constraint creepage (min 6mm)))""")
    both, dot = frozenset({0, 1}), Circle(0, 0, 0.2)
    assert rules.reason("A", Obstacle("L", both, dot, "pad"), "track") == "creepage rule 'mains to low voltage'"
    assert rules.reason("A", Obstacle("B", both, dot, "pad"), "track") == "net class 'Default'"
    assert rules.reason("A", Obstacle("", both, dot, "edge"), "track") == "board edge clearance"


def test_open_pads_a_pour_joins_need_no_reason() -> None:
    """Of a plane net only pads outside the pour that holds its tracks are looked into."""
    route = Route("GND", joined={0, 1}, open=[2, 3])
    assert open_pads(route, []) == [2, 3]
    assert open_pads(route, [[0, 1, 2], [3]]) == [3]


def test_neck_option(capsys: pytest.CaptureFixture[str]) -> None:
    """NET=MM, wildcards allowed; a width below a minimum stops, a pointless one is reported."""
    assert route_options._neck("A=B=0.4") == ("A=B", 0.4)
    for bad in ("VCC", "=0.4", "VCC=", "VCC=-1"):
        with pytest.raises((argparse.ArgumentTypeError, ValueError)):
            route_options._neck(bad)
    rules = _rules("""(rule r (condition "A.NetName == 'V1'") (constraint track_width (min 0.2mm)))""")
    own = rules.width("V2")
    assert neck_widths([("V*", own / 2), ("V2", own / 4)], ["V2", "GND"], rules) == {"V2": own / 2}
    assert capsys.readouterr().err == ""
    assert neck_widths([("V2", own), ("Q", 0.1)], ["V2"], rules) == {}
    said = capsys.readouterr().err
    assert "no thinner than its own" in said
    assert "'Q' matches no net" in said
    with pytest.raises(SystemExit, match=r"V1=0\.1: the board or a rule requires 0\.2 mm"):
        neck_widths([("V1", 0.1)], ["V1"], rules)


def test_a_plane_net_its_pour_joins_is_not_left() -> None:
    """An open pad of GND counts as left only if a pour can't join it either."""
    class Router:
        routes: ClassVar = {n: Route(n, open=[1]) for n in ("GND", "A")}
        islands: ClassVar[list[list[int]]] = [[0, 1]]

        def plane_islands(self, net: str) -> list[list[int]]:
            assert net == "GND"
            return self.islands
    made = Attempt(Router(), ("GND",))   # type: ignore[arg-type]
    assert made.part == {"GND": 1, "A": 1}
    assert made.left == {"A": 1}
    Router.islands = [[0], [1]]
    assert made.left == {"GND": 1, "A": 1}


def test_unconnected_counts_a_net_with_brackets() -> None:
    """KiCad writes the net in brackets; a bus net has its own."""
    report = {"unconnected_items": [{"items": [{"description": "Pad 1 [D[0]] of R1 on F.Cu"}]}]}
    assert unconnected(report, {"D[0]"}) == {"D[0]": report["unconnected_items"]}


def test_unconnected_is_not_misled_by_a_part_with_brackets() -> None:
    """A part may be named J1[0]; the net is the longest name in brackets, and of two the first."""
    def nets(text: str) -> dict[str, int]:
        found = unconnected({"unconnected_items": [{"items": [{"description": text}]}]}, {"D", "D[0]", "LINE"})
        return {net: len(items) for net, items in found.items()}

    assert nets("Pad 1 [LINE] of J1[0] on F.Cu") == {"LINE": 1}
    assert nets("Pad 1 [D[0]] of J1[D] on F.Cu") == {"D[0]": 1}
    assert nets("Pad 1 [GND] of J1[0] on F.Cu") == {}


def test_a_count_kicad_cut_off_is_no_verdict() -> None:
    """KiCad stops at 199 of a kind; parts and texts may be more than that, no track causes those."""
    def report(kind: str, n: int) -> dict[str, Any]:
        return {"violations": [{"type": kind}] * n}

    assert uncounted(report("clearance", 198)) == []
    assert uncounted(report("clearance", 199)) == ["clearance"]
    assert uncounted(report("silk_overlap", 199)) == []


def test_only_what_the_project_ignores_itself_is_told() -> None:
    """Every new project ignores a few types; one that ignores open nets says something.

    Creepage counts only where KiCad has to judge some of it: else the distance check measures it all.
    """
    keys = ("missing_courtyard", "track_not_centered_on_via", "unconnected_items", "creepage")
    assert ignored({"ignored_checks": [{"key": k} for k in keys]}) == ["creepage", "unconnected_items"]
    assert ignored({"ignored_checks": [{"key": k} for k in keys]}, creepage=False) == ["unconnected_items"]
    assert ignored({}) == []


def test_a_net_left_to_a_pour_nobody_drew_is_told(capsys: pytest.CaptureFixture[str]) -> None:
    """With a zone, or with one pad only, there is nothing to say."""
    pads = [Pad(net, frozenset({0}), Circle(i, 0, 0.5), i, 0.0, f"R{i}") for i, net in enumerate("AABBC")]
    tell_unpoured(Board((0.0, 0.0, 10.0, 1.0), [], pads), ["A", "B", "C", "NONE"], {"B"})
    assert "no zone of A yet" in capsys.readouterr().out


def test_reorder_keeps_the_board_and_points_obstacles_at_their_pads() -> None:
    """Another pad order is the same board: every pad once, its copper still linked to it, a seed repeatable."""
    pads = [Pad(f"N{i}", frozenset({0}), Circle(i, 0, 0.5), i, 0.0, f"R{i}") for i in range(9)]
    copper = [Obstacle(p.net, p.layers, p.shape, "pad", p.ref, i) for i, p in enumerate(pads)]
    edge = Obstacle("", frozenset({0}), Circle(5, 5, 1), "edge")
    model = Board((0.0, 0.0, 10.0, 1.0), [*copper, edge], pads)
    other = reorder(model, 1)
    assert other.pads != pads
    assert sorted(p.ref for p in other.pads) == [p.ref for p in pads]
    assert all(other.pads[o.pad].ref == o.ref for o in other.obstacles[:-1])
    assert other.obstacles[-1].pad == -1
    assert reorder(model, 1) == other


def routed(order: int, still: int, fixed: int = 0) -> Routed:
    """Return a result with still pads open, fixed of them shut in by parts."""
    why = [explain.Reason("A", tuple(f"U1.{k}" for k in range(fixed)), "too_narrow")] if fixed else []
    return Routed(0.2, {}, {"A": still} if still else {}, [], {}, [], [], why, 0, {}, 1, order)


@pytest.mark.parametrize(("mm", "kept"), [({0: 50, 1: 40, 2: 30, 3: 35}, 2), ({0: 30, 1: 30, 2: 40, 3: 31}, 0)])
def test_of_orders_that_leave_as_many_open_the_tidiest_is_kept(mm: dict[int, int], kept: int,
                                                               capsys: pytest.CaptureFixture[str]) -> None:
    """The first run stays when no other is better; else it is said why another one is kept."""
    def made(order: int) -> Routed:
        track = Capsule(0.0, 0.0, float(mm[order]), 0.0, 0.1)
        return replace(routed(order, 5), routes={"B": Route("B", tracks=[(0, track)])})
    job: tries.Job[Way, Any, Routed] = tries.Job(
        lambda way: made(way.order), lambda got: got.left, lambda got: got, lambda _way: 0.0, lambda got: got.cost)
    assert other_orders(made(0), job, 3, 1, 0).order == kept
    assert ("as many pads open, but tidier" in capsys.readouterr().out) == bool(kept)


def test_the_cost_of_routes() -> None:
    """Vias, bends and thin track cost extra, so the plainer of two ways of one length is the cheaper."""
    straight = Route("B", tracks=[(0, Capsule(0.0, 0.0, 10.0, 0.0, 0.1))])
    bent = Route("B", tracks=[(0, Capsule(0.0, 0.0, 5.0, 0.0, 0.1)), (0, Capsule(5.0, 0.0, 5.0, 5.0, 0.1))])
    changed = replace(straight, vias=[Circle(5.0, 0.0, 0.3)])
    plain = cost([straight], {})
    assert plain < cost([bent], {}) < cost([changed], {})
    assert plain < cost([straight], {"B": 3.0})
    assert cost([straight, bent], {}) == pytest.approx(plain + cost([bent], {}))


@pytest.mark.parametrize(("first", "others", "asked", "kept"), [
    (routed(0, 5), {1: 6, 2: 3, 3: 3, 4: 9}, [1, 2, 3, 4], 2),       # the best one, the first of two alike
    (routed(0, 5), {1: 5, 2: 7, 3: 5, 4: 6}, [1, 2, 3, 4], 0),       # none better: the first run stays
    (routed(0, 5), {1: 6, 2: 0, 3: 0, 4: 0}, [1, 2], 2),             # nothing open: no more are tried
    (routed(0, 5, 2), {1: 3, 2: 2, 3: 0, 4: 0}, [1, 2], 2),          # only those left that no order can reach
    (routed(0, 2, 2), {}, [], 0),                                    # none but those from the start
    (routed(0, 0), {}, [], 0),
    (routed(2, 5), {0: 4, 1: 5, 3: 5, 4: 5}, [0, 1, 3, 4], 0)])      # --order 2 isn't tried twice
def test_other_orders_keep_the_best(first: Routed, others: dict[int, int], asked: list[int], kept: int) -> None:
    """Up to four more runs, and only as long as another order can help."""
    seen: list[int] = []

    def run(way: Way) -> tuple[Way, Any]:
        seen.append(way.order)
        return way, None
    job = tries.Job(run, lambda made: others[made[0].order], lambda made: routed(made[0].order,
                       others[made[0].order]), lambda _way: 0.0)
    assert other_orders(first, job, 4, 1, 0).order == kept
    assert seen == asked


def test_only_fixed_things_make_a_pad_hopeless() -> None:
    """The router's own short track out of a pad is no fixed part: another order may move it."""
    def reason(cause: str, *between: str) -> explain.Reason:
        spot = explain.Spot("track", 0, 0, 0, between, 1.0, 1.2, 0.5, (0.3,), ("a",))
        return explain.Reason("A", ("U1.1",), cause, spots=(spot,) if between else ())
    assert reason("too_narrow", "pad X", "pad Y").fixed
    assert reason("crossing").fixed
    assert not reason("too_narrow", "pad X", f"{explain.STUB} U1.2 (net B)").fixed
    assert not any(reason(cause).fixed for cause in ("free_now", "search_limit", "other_tracks"))


def test_air_leaves_out_only_the_creepage(tmp_path: Path) -> None:
    """BoardRules.air() keeps the clearance and the gap to holes, which no slot makes up for."""
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps({"net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]}}),
                   encoding="utf-8")
    (tmp_path / "b.kicad_dru").write_text(
        """(version 1)(rule far (condition "A.NetName == 'HV'") (constraint clearance (min 3mm))
        (constraint creepage (min 5mm)))""", encoding="utf-8")
    rules = BoardRules(kr.load(pro))
    half, pad = rules.width("S") / 2, Obstacle("HV", frozenset({0}), Circle(0, 0, 1.0), "pad", "J1")
    assert rules.inflate("S", pad, "track") == pytest.approx(half + 5)
    assert rules.air("S", pad, "track") == pytest.approx(half + 3)
    assert rules.air("S", pad, "via") == pytest.approx(rules.via("S")[0] / 2 + 3)
    edge = Obstacle("", frozenset({0, 1}), Circle(0, 0, 1.0), "edge")
    assert rules.air("S", edge, "track") == rules.inflate("S", edge, "track")


def test_a_net_that_carries_current_is_known() -> None:
    """By its name or net class, as a net of the power pours, or by the width of its own tracks."""
    book = kr.RuleBook({"Default": kr.NetClass("Default"), "Mains": kr.NetClass("Mains"),
                        "Power": kr.NetClass("Power", track_width=WIDE)},
                       patterns=[("L*", "Mains"), ("+5V", "Power")])
    rules = BoardRules(book, {"+5V": 0.3})   # a skeleton's width says nothing of the current
    assert "'Mains' is named" in carries_current("L_IN", rules, ["Mains"], [])
    assert "'SC*' is named" in carries_current("SCL", rules, ["SC*"], [])
    assert "pours" in carries_current("SCL", rules, [], ["SCL"])
    assert "its own width is 1 mm" in carries_current("+5V", rules, [], [])
    assert carries_current("SCL", rules, ["Mains"], ["GND"]) == ""


def test_a_neck_left_on_a_power_net_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]) -> None:
    """Only where it stayed thin: not where the full width came back, nor on a signal net."""
    pytest.importorskip("pcbnew")
    from creepaware._internal import demo_board
    board, report = tmp_path / "demo.kicad_pcb", tmp_path / "report.json"
    demo_board.make(board)
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)

    def thin(_model: Board, _rules: BoardRules, want: Wanted, args: argparse.Namespace) -> Routed:
        return Routed(args.cell, {}, {}, [], {}, [], [], [], 0, dict(zip(want.necks, (4.0, 0.0, 2.0), strict=True)),
                      1)
    monkeypatch.setattr(route_signals, "route_board", thin)
    main(["--pcb", str(board), "--out", str(tmp_path / "out.kicad_pcb"), "--poured", "--full-width", "--no-drc",
          "--json", str(report), "--neck", "LINE=0.2", "NEUTRAL=0.2", "DRIVE=0.2"])
    warned = [text for text in capsys.readouterr().err.splitlines() if text.startswith("warning:")]
    assert len(warned) == 1
    assert "LINE is thin in places" in warned[0]
    assert "its own width is 2 mm" in warned[0]
    necks = json.loads(report.read_text(encoding="utf-8"))["necks"]
    assert [net for net, neck in necks.items() if neck["warning"]] == ["LINE"]
    assert set(necks) == {"LINE", "NEUTRAL", "DRIVE"}


@pytest.mark.parametrize("grid", [["--cell", "0.1"], ["--auto", "--jobs", "1"]])
def test_a_grid_the_memory_cannot_hold_is_refused(grid: list[str], tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """A stray line far outside a stranger's board must not take the computer down."""
    pytest.importorskip("pcbnew")
    from creepaware._internal import demo_board
    board = tmp_path / "demo.kicad_pcb"
    demo_board.make(board)
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    monkeypatch.setattr("creepaware._internal.tries.free_memory", lambda: 1e6)
    with pytest.raises(SystemExit, match=r"0\.1 mm grid: it would take|no grid step fits"):
        main(["--pcb", str(board), "--out", str(tmp_path / "out.kicad_pcb"), "--poured", "--no-drc", *grid])


def test_what_is_asked_once_holds_for_all(tmp_path: Path) -> None:
    """Obstacles of one same_kind() get the same distances, and the index leaves out none that is too close."""
    pcbnew = pytest.importorskip("pcbnew")
    from creepaware._internal import demo_board
    board = tmp_path / "demo.kicad_pcb"
    demo_board.make(board)
    model = read_board(pcbnew.LoadBoard(str(board)))
    rules = BoardRules(kr.load(board.with_suffix(".kicad_pro"), board=board))
    router = sigroute.Router(model, rules, Settings(cell=0.5))
    kinds: dict[tuple[object, ...], set[tuple[float, ...]]] = {}
    for ob in model.obstacles:
        answers = [rules.via_keep(net, ob) for net in router.pads_of]
        answers += [ask(net, ob, mover) for net in router.pads_of for mover in ("track", "via")
                    for ask in (rules.inflate, rules.air)]
        answers += [rules.creepage(net, ob) for net in router.pads_of]
        kinds.setdefault(rules.same_kind(ob), set()).add(tuple(answers))
    assert len(kinds) < len(model.obstacles)
    assert all(len(answers) == 1 for answers in kinds.values())
    met = 0
    for net in ("LINE", "DRIVE"):
        for x in range(52, 128, 3):
            for y in range(42, 98, 3):
                track = Capsule(x, y, x + 1.5, y + 1.0, rules.width(net) / 2)
                near = {id(ob) for ob in router._near_ends(net, (x + 1.5, y + 1.0, x, y))}
                close = {id(ob) for ob in router.board.obstacles for layer in LAYERS
                         if track_break(rules, net, layer, track, ob, model)}
                assert close <= near
                met += len(close)
    assert met


def test_a_pad_in_several_pieces_is_covered_whole() -> None:
    """No piece of a pad drawn by hand is lost, wherever it lies."""
    pcbnew = pytest.importorskip("pcbnew")
    mm = pcbnew.FromMM
    board = pcbnew.BOARD()   # both names are kept: KiCad's pad needs them alive
    part = pcbnew.FOOTPRINT(board)
    pad = pcbnew.PAD(part)
    pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
    pad.SetLayerSet(pcbnew.PAD.SMDMask())
    pad.SetShape(pcbnew.PADSTACK.ALL_LAYERS, pcbnew.PAD_SHAPE_CUSTOM)
    pad.SetAnchorPadShape(pcbnew.PADSTACK.ALL_LAYERS, pcbnew.PAD_SHAPE_CIRCLE)
    pad.SetSize(pcbnew.VECTOR2I(mm(1), mm(1)))
    pad.AddPrimitivePoly(pcbnew.F_Cu, pcbnew.VECTOR_VECTOR2I(
        [pcbnew.VECTOR2I(mm(x), mm(y)) for x, y in ((4, -1), (6, -1), (6, 1), (4, 1))]), 0, True)
    shape = pad_shape(kb.Pad(pad), pcbnew.F_Cu)
    assert isinstance(shape, Polygon)
    assert max(x for x, _y in shape.pts) == pytest.approx(6, abs=0.02)
    assert min(x for x, _y in shape.pts) == pytest.approx(-0.5, abs=0.02)
