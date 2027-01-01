"""Tests for kicad_rules.py (pure: made-up project and rule files)."""

import json
import re
import time
from pathlib import Path

import pytest

from creepaware._internal import kicad_rules as kr
from creepaware._internal import plain_rules, rule_probe
from creepaware._internal.errors import BoardError

DRU = """(version 1)
# a comment line
(rule "fab track width"
  (layer outer)
  (condition "A.Type == 'Track'")
  (constraint track_width (min 0.18mm)))
(rule "rails"
  (condition "(A.NetClass == 'Rail' && B.NetClass != 'Mains') || (B.NetClass == 'Rail' && A.NetClass != 'Mains')")
  (constraint clearance (min 2.0mm))
  (constraint creepage (min 4.0mm)))
(rule "bond washer"
  (condition "(A.memberOfFootprint('H3') || B.memberOfFootprint('H3')) && A.Net != B.Net")
  (constraint clearance (min 3.3mm)))
(rule "via"
  (condition "A.Type == 'Via'")
  (constraint hole_size (min 0.3mm))
  (constraint via_diameter (min 0.66mm))
  (constraint annular_width (min 0.18mm)))
(rule "rail width" (condition "A.NetClass == 'Rail'") (constraint track_width (min 5mm)))
(rule "unknown property" (condition "A.Fancy == 'x'") (constraint clearance (min 0.7mm)))
"""

PRO = {"net_settings": {
    "classes": [{"name": "Default", "clearance": 0.25, "track_width": 0.3, "via_diameter": 0.8, "via_drill": 0.4},
                {"name": "Rail", "clearance": 2.0, "track_width": 5.0, "via_diameter": 1.6, "via_drill": 0.8}],
    "netclass_patterns": [{"netclass": "Rail", "pattern": "*+MID"}],
    "netclass_assignments": {"SPECIAL": "Rail"}}}


@pytest.fixture
def book(tmp_path: Path) -> kr.RuleBook:
    """Return a RuleBook read from the made-up files."""
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps(PRO), encoding="utf-8")
    (tmp_path / "b.kicad_dru").write_text(DRU, encoding="utf-8")
    (tmp_path / "b.kicad_pcb").write_text("(setup (copper_edge_clearance 0.6) (min_hole_clearance 0.3))",
                                          encoding="utf-8")
    return kr.load(pro, board=tmp_path / "b.kicad_pcb")


def test_classes_patterns_and_assignments(book: kr.RuleBook) -> None:
    """Explicit assignments win, patterns match hierarchical names, the rest is Default."""
    assert book.net_class("SPECIAL") == "Rail"
    assert book.net_class("/sheet/+MID") == "Rail"
    assert book.net_class("TBUS") == "Default"


def test_spacing_takes_the_largest_of_classes_rules_and_creepage(book: kr.RuleBook) -> None:
    """A rail pad needs its 4 mm creepage; two Default nets their class gap and the unknown-property rule."""
    track = kr.Item("TBUS")
    assert book.spacing(track, kr.Item("+MID", "Pad")) == 4.0
    assert book.spacing(track, kr.Item("DC_SENSE", "Pad")) == 0.7   # the unknown rule counts: it can only add
    assert book.spacing(track, kr.Item("TBUS", "Pad")) == 0.0   # same net
    assert book.spacing(track, kr.Item("GND", "Pad", ref="H3")) == 3.3


def test_clearance_is_spacing_without_creepage(book: kr.RuleBook) -> None:
    """Through the air a rail pad needs its class gap, not the 4 mm along the surface; other pairs need the same."""
    track = kr.Item("TBUS")
    assert book.clearance(track, kr.Item("+MID", "Pad")) == 2.0
    assert book.clearance(track, kr.Item("DC_SENSE", "Pad")) == 0.7
    assert book.clearance(track, kr.Item("TBUS", "Pad")) == 0.0   # same net


def test_widths_vias_and_board_constraints(book: kr.RuleBook) -> None:
    """Widths and vias take class values raised to rule minimums; board setup raises edge and hole gaps."""
    assert book.width("TBUS") == 0.3
    assert book.width("+MID") == 5.0
    assert book.via("TBUS") == (0.8, 0.4)
    assert book.edge_gap(kr.Item("TBUS")) == 0.6
    assert book.hole_clearance == 0.3


def test_single_item_rules_are_not_matched_by_an_unknown_second_item(book: kr.RuleBook) -> None:
    """A rule about A alone is not matched just because B is missing (B unknown must not make A unknown)."""
    names = [r.name for r in book.matching(kr.Item("TBUS", "Track"), None, "F.Cu")]
    assert "fab track width" in names
    assert "via" not in names
    assert "rail width" not in names


@pytest.mark.parametrize(("text", "a", "b", "want"), [
    ("A.Net != B.Net", kr.Item("X"), kr.Item("Y"), True),
    ("!A.isPlated()", kr.Item("X", "Pad", plated=False), None, True),
    ("A.Pad_Type == 'NPTH, mechanical'", kr.Item("", "Pad", pad_type="NPTH, mechanical"), None, True),
    ("A.Hole_Size_X != A.Hole_Size_Y", kr.Item("X", "Pad", hole=(0.5, 1.0)), None, True),
    ("A.Hole_Size_X > 2mm", kr.Item("X", "Pad", hole=None), None, None),
    ("!A.isPlated()", kr.Item("X", "Pad", plated=None), None, None),
    ("A.hasNetclass('Rail')", kr.Item("+MID"), None, True),
    ("A.hasNetclass('Mains')", kr.Item("+MID"), None, False),
    ("A.hasExactNetclass('Rail,Default')", kr.Item("+MID"), None, True),
    ("A.hasExactNetclass('Rail')", kr.Item("+MID"), None, False),
    ("A.hasExactNetclass('Default,Rail')", kr.Item("+MID"), None, None),
    ("A.hasExactNetclass('Mains')", kr.Item("+MID"), None, False),
    ("A.Unknown == 'z' && A.NetName == 'X'", kr.Item("X"), None, None),
    ("A.Unknown == 'z' || A.NetName == 'X'", kr.Item("X"), None, True),
    ("A.Unknown == 'z' && A.NetName == 'Q'", kr.Item("X"), None, False),
    ("!(A.Unknown == 'z')", kr.Item("X"), None, None),
    ("A.NetClass == 'Default' && B.NetClass != 'Rail'", kr.Item("+MID"), kr.Item("Y"), True),
    ("A.NetName == 'X' || B.NetName == 'X'", kr.Item("Y"), None, None),
    # what KiCad 10's DRC does (compared 2026-12-26)
    ("A.NetName == 'live'", kr.Item("LIVE"), None, True),
    ("A.NetName == 'li*'", kr.Item("LIVE"), None, True),
    ("'live' == A.NetName", kr.Item("LIVE"), None, True),
    ("'li*' == A.NetName", kr.Item("LIVE"), None, False),
    ("A.NetName == B.NetName", kr.Item("LIVE"), kr.Item("live"), False),
    ("A.netname == 'LIVE'", kr.Item("LIVE"), None, True),
    ("A.Net == 'LIVE'", kr.Item("LIVE"), None, None),
    ("A.Net != 'LIVE'", kr.Item("LIVE"), None, None),
    ("A.Net == B.Net", kr.Item("LIVE"), kr.Item("live"), False),
    ("A.NetClass == 'rail'", kr.Item("+MID"), None, True),
    ("'Rail' == A.NetClass", kr.Item("+MID"), None, False),   # a list on the right: only the whole of it
    ("'Rail' != A.NetClass", kr.Item("+MID"), None, True),
    ("'rail,default' == A.NetClass", kr.Item("+MID"), None, True),
    ("'default' == A.NetClass", kr.Item("X"), None, True),
    ("A.NetClass == 'R*t'", kr.Item("+MID"), None, True),
    ("A.Hole_Size_X == 0mm", kr.Item("X", "Via"), None, False),   # no such property: neither == nor !=, 0 for the rest
    ("A.Hole_Size_X != 0.5mm", kr.Item("X", "Via"), None, False),
    ("A.Hole_Size_X < 5mm", kr.Item("X", "Track"), None, True),
    ("A.Pad_Type != 'SMD'", kr.Item("X", "Track"), None, False),
    ("!(A.Pad_Type == 'SMD')", kr.Item("X", "Track"), None, True),
    ("A.Hole_Size_X == 0mm", kr.Item("X", "Pad", pad_type="SMD"), None, True),
    ("A.NetClass == 'rail,default'", kr.Item("+MID"), None, True),
    ("A.NetClass != 'Default,Rail'", kr.Item("+MID"), None, None),
    ("A.NetClass == B.NetClass", kr.Item("+MID"), kr.Item("X"), False),
    ("A.NetClass == B.NetClass", kr.Item("+MID"), kr.Item("SPECIAL"), True),
    ("A.hasNetclass('Ra*')", kr.Item("+MID"), None, True),
    ("A.hasNetclass('rail')", kr.Item("+MID"), None, False),
    ("A.NetClass != B.NetClass", kr.Item("X"), kr.Item("", "Graphic"), None),   # drawn without a net: a shape or a text
    ("A.NetClass == 'Default'", kr.Item("", "Graphic"), None, None),
    ("A.NetClass == 'Rail'", kr.Item("", "Graphic"), None, False),
    ("A.NetClass == 'Default'", kr.Item("X", "Graphic"), None, True),
    ("!A.hasNetclass('Default')", kr.Item("", "Graphic"), None, None),
    ("C.Net == 'x'", kr.Item("X"), kr.Item("Y"), None),   # KiCad knows no such item
    ("A. == 'x'", kr.Item("X"), kr.Item("Y"), None),
    ("A.hasNetclass('Rail')", kr.Item("", "Graphic"), None, False),
    ("!A.hasExactNetclass('Default')", kr.Item("", "Graphic"), None, None),
    ("!(A.NetName != B.NetName)", kr.Item("X"), kr.Item("", "Graphic"), None),
    ("!(A.Net != B.Net)", kr.Item("X"), kr.Item("", "Graphic"), None),
    ("A.NetName == B.NetName", kr.Item("X"), kr.Item("", "Graphic"), False),
    ("A.NetClass != 'Rail'", kr.Item("", "Graphic"), None, None),
    ("A.Type == 'Text'", kr.Item("", "Graphic"), None, None),
    ("A.Type == 'Text'", kr.Item("X", "Graphic"), None, False),
    ("A.Type == 'Track'", kr.Item("", "Graphic"), None, False),
    ("A.memberOfFootprint('U*')", kr.Item("X", "Pad", "U1"), None, True),
    ("A.memberOfFootprint('u1')", kr.Item("X", "Pad", "U1"), None, False),
    ("A.memberOfFootprint('Lib:Part')", kr.Item("X", "Pad", "U1"), None, None),
    ("A.isPlated()", kr.Item("X", "Track"), None, False),
    ("!A.Type == 'Via'", kr.Item("X", "Track"), None, None),   # (!A.Type) == 'Via'
    ("!!A.isPlated()", kr.Item("X", "Via"), None, True),
    ("1 || A.Type == 'Via'", kr.Item("X", "Track"), None, None),
    ("A.isPlated()", kr.Item("X", "Pad", pad_type="SMD"), None, False),
])
def test_three_valued_conditions(book: kr.RuleBook, text: str, a: kr.Item, b: kr.Item | None,
                                 want: bool | None) -> None:
    """Conditions evaluate with unknowns: False wins an and, True wins an or, otherwise unknown."""
    assert kr.compile_condition(kr.parse_condition(text))(a, b, book) is want


@pytest.mark.parametrize(("text", "want", "mixed"), [
    ("T || T && F", False, True), ("F && T || T", False, True), ("T && F || T", True, True),
    ("T || F && F || F", False, True), ("F || T || T && F", False, True), ("(T && F) || T", True, False),
    ("T && (F || T)", True, False), ("(T || F && T) || F", True, True), ("!(F && T || T)", True, True),
    ("T || (F && F)", True, False), ("(T || F) && (F || T)", True, False),
])
def test_or_ranks_above_and(book: kr.RuleBook, text: str, want: bool, mixed: bool) -> None:
    """KiCad reads || before && (its DRC, 2026-12-26), and a rule that mixes them bare gets a warning."""
    text = text.replace("T", "A.isTrue").replace("F", "A.Type == 'Via'").replace("A.isTrue", "A.Type == 'Track'")
    assert kr.compile_condition(kr.parse_condition(text))(kr.Item("X"), None, book) is want
    warnings: list[str] = []
    kr.parse_rules(f'(rule a (condition "{text}") (constraint clearance (min 1mm)))', warnings)
    assert [w[:9] for w in warnings] == ["rule 'a':"] * mixed


@pytest.mark.parametrize("text", ["__import__('os').system('x')", "A.Net == 'x'; B", "A.Net ==", "(A.Net",
                                  "(" * 3000 + "A.Net == 'x'" + ")" * 3000, "A.Net == 'x' || " * 400 + "1",
                                  "(" * 1900 + "1" + ")" * 1900])
def test_hostile_or_broken_conditions_are_rejected(text: str) -> None:
    """Anything outside the rule grammar raises ValueError; nothing is ever executed."""
    with pytest.raises(ValueError, match=r"."):
        kr.parse_condition(text)


def test_sexp_parser_and_units() -> None:
    """Quoted strings keep spaces and escaped quotes; lengths convert from mm, mil and in."""
    forms = kr.parse_sexp('(rule "a \\"b\\" c" (x 1))')
    assert forms == [["rule", 'a "b" c', ["x", "1"]]]
    assert kr._mm("10mil") == pytest.approx(0.254)
    assert kr._mm("0.5") == 0.5
    with pytest.raises(ValueError, match="unbalanced"):
        kr.parse_sexp("(a (b)")


def test_every_net_is_also_in_the_default_class(book: kr.RuleBook) -> None:
    """KiCad 10 puts every net in Default as well: a rule for Default nets also covers a Rail net."""
    rule = kr.parse_rules("""(rule "aux" (condition "A.NetName == 'X' && B.NetClass == 'Default'")
        (constraint clearance (min 0.7mm)))""")
    both = kr.RuleBook(book.classes, book.patterns, book.assignments, rules=rule)
    assert both.net_classes("+MID")[-1] == "Default"
    assert both.spacing(kr.Item("X"), kr.Item("+MID", kind="Pad")) >= 0.7
    cond = kr.parse_condition("A.NetClass != 'Default'")
    assert kr.compile_condition(cond)(kr.Item("+MID"), None, both) is False


def test_board_rules_width_override_never_undercuts_a_rule_minimum(book: kr.RuleBook) -> None:
    """A width override (route_signals --planes) replaces the class width, never a rule's track_width minimum.

    TBUS (Default, 0.3 mm) goes to 1 mm and its keep-out grows by the half-width; +MID stays at 5 mm (rule
    "rail width").
    """
    from creepaware._internal.board_model import Obstacle
    from creepaware._internal.geometry import Circle
    from creepaware._internal.router_rules import BoardRules

    pad = Obstacle("X", frozenset({0}), Circle(0, 0, 1), "pad")
    plain, thin = BoardRules(book), BoardRules(book, {"TBUS": 1.0, "+MID": 0.5})
    assert (plain.width("TBUS"), thin.width("TBUS")) == (0.3, 1.0)
    assert thin.width("+MID") == 5.0
    assert thin.width("SPECIAL") == plain.width("SPECIAL")
    assert thin.inflate("TBUS", pad, "track") == pytest.approx(plain.inflate("TBUS", pad, "track") + 0.35)
    assert thin.inflate("TBUS", pad, "via") == plain.inflate("TBUS", pad, "via")


@pytest.mark.parametrize(("text", "hole", "want"), [
    ("A.Hole_Size_X > 0.5mm", 0.8, True),
    ("A.Hole_Size_X > 0.5mm", 0.3, False),
    ("A.Hole_Size_X <= 20mil", 0.508, True),
    ("A.Hole_Size_X >= 'x'", 0.8, None),            # ordered against a string: unknown
    ("existsOnLayer('F.Cu')", 0.8, None),            # bare function: unknown, not an error
    ("existsOnLayer('F.Cu') && A.Hole_Size_X < 1", 0.8, None),
    ("!existsOnLayer('F.Cu') || A.Hole_Size_X < 1", 0.8, True),
])
def test_ordered_comparisons_and_bare_functions(book: kr.RuleBook, text: str, hole: float,
                                                  want: object) -> None:
    """<, <=, >, >= compare numbers (units in mm); bare functions read as unknown."""
    a = kr.Item("TBUS", "Pad", hole=(hole, hole))
    assert kr.compile_condition(kr.parse_condition(text))(a, None, book) == want


@pytest.mark.parametrize(("op", "wants"), [("<", (True, False, False)), ("<=", (True, True, False)),
                                           (">", (False, False, True)), (">=", (False, True, True)),
                                           ("==", (False, True, False)), ("!=", (True, False, True))])
def test_a_limit_counts_as_kicad_counts_it(book: kr.RuleBook, op: str, wants: tuple[bool, ...]) -> None:
    """Below, at and above a limit; the width and the height of a hole are told apart."""
    for size, want in zip((0.5, 1.0, 1.5), wants, strict=True):
        for name, hole in (("X", (size, 9.0)), ("Y", (9.0, size))):
            test = kr.compile_condition(kr.parse_condition(f"A.Hole_Size_{name} {op} 1mm"))
            assert test(kr.Item("X", "Pad", hole=hole), None, book) is want


@pytest.mark.parametrize("text", ["A.Net == 'x')", "(A.Net == 'x'", "A.isPlated('x'",
                                  "A.hasNetclass('x' 'y')", "A.Net == 'x' 'y'", "'x' A.Net"])
def test_a_condition_with_a_slip_is_not_half_read(text: str) -> None:
    """What comes after a slip is never dropped: the rule then counts everywhere, with a warning."""
    with pytest.raises(ValueError, match=r"."):
        kr.parse_condition(text)


def test_a_loose_track_is_in_no_part(book: kr.RuleBook) -> None:
    """Even a pattern that fits every part fits no track: it belongs to none."""
    test = kr.compile_condition(kr.parse_condition("A.memberOfFootprint('*')"))
    assert [test(kr.Item("X", "Pad", ref), None, book) for ref in ("R1", "")] == [True, False]


def test_unreadable_rules_warn_and_stay_conservative() -> None:
    """A condition the parser can't read applies everywhere; with a warning; a non-length constraint is skipped."""
    text = """(version 1)
    (rule "odd" (condition "A.Net == 'X' %% junk") (constraint clearance (min 1.5mm)))
    (rule "skew" (condition "A.NetClass == 'Rail'") (constraint skew (min 5ps)) (constraint clearance (min 0.9mm)))"""
    warnings: list[str] = []
    rules = {r.name: r for r in kr.parse_rules(text, warnings)}
    assert rules["odd"].condition == ("lit", None)
    assert rules["odd"].mins == {"clearance": 1.5}
    assert rules["skew"].mins == {"clearance": 0.9}
    assert len(warnings) == 1
    assert "'odd'" in warnings[0]
    book = kr.RuleBook({"Default": kr.NetClass("Default")}, rules=list(rules.values()))
    assert book.spacing(kr.Item("Y"), kr.Item("Z")) == 1.5   # the unreadable rule applies (conservative)


def test_wildcards_are_kicads_not_fnmatch() -> None:
    """* and ? are wildcards, everything else literal: a net named D[0] matches itself, not D0."""
    assert kr.wildcard_match("D[0]", "D[0]")
    assert not kr.wildcard_match("D0", "D[0]")
    assert kr.wildcard_match("/sheet/+MID", "*+MID")
    assert kr.wildcard_match("R12", "R?2")
    assert not kr.wildcard_match("R102", "R?2")


@pytest.mark.parametrize("length", ["1001mm", "1e9", "99999999999999mm", "1e999", "-2000mm"])
def test_a_length_no_board_can_hold_is_refused(length: str) -> None:
    """KiCad's whole numbers of nm end at 2147 mm; a larger one crashed the check, or would come round as negative."""
    with pytest.raises(ValueError, match=r"rule 'r': creepage length .* is over 1000 mm"):
        kr.parse_rules(f"(rule r (constraint creepage (min {length})))")


def test_a_constraint_without_a_size_is_named() -> None:
    """KiCad takes it and asks nothing. A track with only a largest width is no slip."""
    warnings: list[str] = []
    rules = kr.parse_rules("(rule r (constraint creepage))(rule w (constraint track_width (max 2mm)))", warnings)
    assert warnings == ["rule 'r': creepage is given no distance or size, so it requires nothing"]
    assert [r.mins for r in rules] == [{}, {}]


def test_a_class_the_project_does_not_define_is_named(tmp_path: Path) -> None:
    """KiCad takes the class as it is and says nothing, so a slip in its name goes unseen."""
    pro = tmp_path / "b.kicad_pro"
    settings = {"classes": [{"name": "Default", "clearance": 0.2}, {"name": "Mains", "clearance": 3.0}],
                "netclass_patterns": [{"netclass": "Mains", "pattern": "L*"}, {"netclass": "Manis", "pattern": "N*"}],
                "netclass_assignments": {"PE": ["Mains", "Erth"]}}
    pro.write_text(json.dumps({"net_settings": settings}), encoding="utf-8")
    book = kr.load(pro)
    assert len(book.warnings) == 1
    assert "Erth, Manis." in book.warnings[0]
    assert book.net_classes("N1") == ("Manis", "Default")


def test_class_fields_left_out_inherit_from_default(tmp_path: Path) -> None:
    """A class without a clearance (or with null) takes Default's, not a fixed 0.2; bad JSON names the file."""
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps({"net_settings": {"classes": [
        {"name": "Rail", "track_width": 5.0, "clearance": None},
        {"name": "Default", "clearance": 0.3, "track_width": 0.3, "via_diameter": 0.8, "via_drill": 0.4}]}}),
        encoding="utf-8")
    book = kr.load(pro)
    assert book.classes["Rail"].clearance == 0.3
    assert book.classes["Rail"].via_drill == 0.4
    assert book.classes["Rail"].track_width == 5.0
    pro.write_text(json.dumps({"net_settings": {"classes": [{"clearance": 1}]}}), encoding="utf-8")
    with pytest.raises(ValueError, match=r"b\.kicad_pro"):
        kr.load(pro)
    pro.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match=r"b\.kicad_pro"):
        kr.load(pro)


def test_the_boards_minimums_are_a_floor(tmp_path: Path) -> None:
    """A class below the board's own minimums is raised to them, one above stays; a bad figure stops."""
    pro = tmp_path / "b.kicad_pro"
    rules: dict[str, object] = {"min_clearance": 0.3, "min_track_width": 0.3, "min_via_diameter": 0.9,
                                "min_through_hole_diameter": 0.4, "min_via_annular_width": 0.3}
    classes = [{"name": "Default", "clearance": 0.2, "track_width": 0.2, "via_diameter": 0.6, "via_drill": 0.3},
               {"name": "Wide", "clearance": 0.5, "track_width": 1.0, "via_diameter": 2.0, "via_drill": 1.0}]
    data = {"board": {"design_settings": {"rules": rules}},
            "net_settings": {"classes": classes, "netclass_patterns": [{"netclass": "Wide", "pattern": "W"}]}}
    pro.write_text(json.dumps(data), encoding="utf-8")
    book = kr.load(pro)
    assert book.width("A") == book.min_width("A") == 0.3
    assert book.via("A") == pytest.approx((1.0, 0.4))   # the ring asks more than the diameter
    assert book.spacing(kr.Item("A"), kr.Item("B")) == 0.3
    assert (book.width("W"), book.via("W"), book.spacing(kr.Item("W"), kr.Item("B"))) == (1.0, (2.0, 1.0), 0.5)
    rules["min_track_width"] = "thin"
    pro.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="thin"):
        kr.load(pro)


def test_string_equality_uses_kicads_wildcards() -> None:
    """A.NetName == 'Q*B' matches like KiCad (its manual: A.Reference == 'U*'); a class list matches too."""
    rules = kr.parse_rules('(version 1)(rule q (condition "A.NetName == \'Q*B\'") (constraint clearance (min 1mm)))'
                           '(rule c (condition "A.NetClass == \'H?\'") (constraint clearance (min 2mm)))'
                           '(rule l (condition "A.NetClass == \'HV,Default\'") (constraint clearance (min 3mm)))')
    book = kr.RuleBook({"Default": kr.NetClass("Default", 0.2), "HV": kr.NetClass("HV", 0.2)},
                       [("HV*", "HV")], rules=rules)
    other = kr.Item("Z")
    assert book.spacing(kr.Item("Q1B"), other) == 1.0
    assert book.spacing(kr.Item("Q1C"), other) == 0.2
    assert book.spacing(kr.Item("HV1"), other) == 3.0   # in HV (H?) and in exactly HV,Default


@pytest.mark.parametrize(("text", "mm"), [(".5mm", 0.5), ("5.mm", 5.0), ("1e-1mm", 0.1), ("20mil", 0.508),
                                         ("6.4 mm", 6.4), ('"6.4 mm"', 6.4), ("+2mm", 2.0)])
def test_lengths_written_any_way_kicad_takes(text: str, mm: float) -> None:
    """Lengths without a leading digit or with an exponent are read, not dropped."""
    rules = kr.parse_rules(f"(version 1)(rule a (constraint clearance (min {text})))")
    assert rules[0].mins["clearance"] == pytest.approx(mm)


def test_a_repeated_constraint_keeps_the_larger_minimum() -> None:
    """Two clearances in one rule: the larger holds (KiCad applies both), not the last written."""
    rules = kr.parse_rules("(version 1)(rule a (constraint clearance (min 0.5mm)) (constraint clearance (min 0.3mm)))")
    assert rules[0].mins["clearance"] == 0.5


def test_a_net_keeps_every_class_it_is_given(tmp_path: Path) -> None:
    """Several assigned classes and every matching pattern count for conditions; the clearance is their largest."""
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps({"net_settings": {
        "classes": [{"name": "Default", "clearance": 0.2}, {"name": "A", "clearance": 0.3},
                    {"name": "B", "clearance": 0.9}, {"name": "P", "clearance": 0.5}],
        "netclass_patterns": [{"netclass": "P", "pattern": "S*"}],
        "netclass_assignments": {"S1": ["A", "B"]}}}), encoding="utf-8")
    (tmp_path / "b.kicad_dru").write_text('(version 1)(rule b (condition "A.NetClass == \'B\'") '
                                          '(constraint clearance (min 1.5mm)))', encoding="utf-8")
    book = kr.load(pro)
    assert book.net_class("S1") == "A"   # sizes from the first
    assert book.net_classes("S1") == ("A", "B", "P", "Default")
    assert book.spacing(kr.Item("S1"), kr.Item("Z")) == 1.5
    assert book.spacing(kr.Item("S2"), kr.Item("Z")) == 0.5   # pattern only


@pytest.mark.parametrize("pro", [{"board": None},
                                 {"board": {"design_settings": {"rules": {"min_hole_clearance": None}}}}])
def test_null_project_sections_are_skipped(tmp_path: Path, pro: dict[str, object]) -> None:
    """A null section or field keeps the default (it used to raise AttributeError or TypeError)."""
    path = tmp_path / "b.kicad_pro"
    path.write_text(json.dumps(pro), encoding="utf-8")
    assert kr.load(path).hole_clearance == 0.25


@pytest.mark.parametrize(("pro", "word"), [
    ({"net_settings": {"classes": [{"name": "Default", "clearance": float("nan")}]}}, "nan"),
    ({"net_settings": {"classes": [{"name": "Default", "clearance": -1}]}}, "-1"),
    ({"board": {"design_settings": {"rules": {"min_copper_edge_clearance": "x"}}}}, "'x'")])
def test_bad_project_lengths_stop_with_the_files_name(tmp_path: Path, pro: dict[str, object], word: str) -> None:
    """A non-finite, negative or non-number length stops the load with the file's name and the value."""
    path = tmp_path / "b.kicad_pro"
    path.write_text(json.dumps(pro), encoding="utf-8")
    with pytest.raises(ValueError, match=r"b\.kicad_pro") as e:
        kr.load(path)
    assert word in str(e.value)


def test_physical_hole_gap_applies_within_one_net() -> None:
    """A via-in-SMD-pad rule gives its gap for the pad's own net too; other pads and boards without it give 0."""
    text = """(version 1)
(rule "No via in SMD pad"
  (condition "A.Type == 'Via' && B.Type == 'Pad' && B.Pad_Type == 'SMD'")
  (constraint physical_hole_clearance (min 0.2mm)))
"""
    warnings: list[str] = []
    book = kr.RuleBook({"Default": kr.NetClass("Default")}, rules=kr.parse_rules(text, warnings))
    assert warnings == []
    via = kr.Item("GND", "Via")
    assert book.physical_hole_gap(via, kr.Item("GND", "Pad", "C4", True, "SMD")) == pytest.approx(0.2)
    assert book.physical_hole_gap(via, kr.Item("GND", "Pad", "J1", True, "Through-hole")) == 0.0
    plain = kr.RuleBook({"Default": kr.NetClass("Default")})
    assert plain.physical_hole_gap(via, kr.Item("GND", "Pad", "C4", True, "SMD")) == 0.0


def test_a_pattern_of_many_stars_does_not_hang() -> None:
    """Thirty stars against a long name that almost matches: plain backtracking would take longer than the universe."""
    assert not kr.wildcard_match("a" * 60 + "b", "*a" * 30 + "*c")
    assert kr.wildcard_match("a" * 60 + "c", "*a" * 30 + "*c")
    assert kr.wildcard_match("xabab", "*ab")   # the last part must still find the end, not the first place


@pytest.mark.parametrize("name", ["", "a", "ab", "aab", "abcab", "b[a"])
@pytest.mark.parametrize("pattern", ["", "*", "**", "a*", "*b", "a?*b", "*a*b*", "?", "b[*"])
def test_wildcards_agree_with_plain_backtracking(name: str, pattern: str) -> None:
    """The atomic groups change the speed, not the answer."""
    plain = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    assert kr.wildcard_match(name, pattern) == (re.fullmatch(plain, name) is not None)


@pytest.mark.parametrize("bad", ["1e999", "6 4 mm", "1 2mm", "6,4mm", "", "-", "(6.4mm)", "3furlong"])
def test_a_distance_that_cannot_be_read_stops(bad: str, tmp_path: Path) -> None:
    """Left out, a creepage rule would ask nothing, and every check against it would pass."""
    text = f'(version 1)\n(rule "far" (constraint creepage (min {bad})))'
    with pytest.raises(ValueError, match="rule 'far': creepage"):
        kr.parse_rules(text)
    pro = tmp_path / "a.kicad_pro"
    pro.write_text('{"net_settings": {"classes": [{"name": "Default"}]}}', encoding="utf-8")
    pro.with_suffix(".kicad_dru").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=r"a\.kicad_dru: rule 'far'"):
        kr.load(pro)



def test_unreadable_files_name_themselves(tmp_path: Path) -> None:
    """A missing, absurdly nested or non-UTF-8 file gives a ValueError with its name, not a traceback."""
    pro = tmp_path / "x.kicad_pro"
    with pytest.raises(ValueError, match=r"x\.kicad_pro"):
        kr.load(pro)
    pro.write_text("[" * 100_000, encoding="utf-8")
    with pytest.raises(ValueError, match=r"x\.kicad_pro"):
        kr.load(pro)
    pro.write_text("{}", encoding="utf-8")
    pro.with_suffix(".kicad_dru").write_bytes(b"(version 1) \xff")
    with pytest.raises(ValueError, match=r"x\.kicad_dru is not UTF-8"):
        kr.load(pro)


def test_alias_joins_only_nets_no_rule_can_tell_apart() -> None:
    """Nets of one class share an alias unless a condition names one of them, by name or by wildcard."""
    book = kr.RuleBook({"Default": kr.NetClass("Default"), "HV": kr.NetClass("HV")}, [("+H*", "HV")])
    book.rules = kr.parse_rules("""(version 1)
        (rule "named" (condition "A.NetName == 'VNEG' && B.NetName == 'S?'") (constraint clearance (min 1mm)))""")
    assert book.alias("X1") == book.alias("X2") == "X1"
    assert book.alias("+HI") == "+HI"
    assert book.alias("+HV") == "+HI"
    assert len({book.alias(n) for n in ("X1", "VNEG", "S1", "+HI")}) == 4
    assert book.alias("S2") == "S1"
    assert book.alias("X*") == "X*"   # its own name is a pattern in a comparison


def test_kept_matches_are_what_the_rules_say(book: kr.RuleBook) -> None:
    """Asked twice, in any order and per layer, the kept answer is what judging every rule afresh gives."""
    items = [kr.Item(net, kind) for net in ("GND", "/HV", "/SIG", "") for kind in ("Track", "Via", "Pad")]
    pairs = [(a, b, layer) for a in items for b in [*items, None] for layer in (None, "outer", "F.Cu")]
    for a, b, layer in pairs * 2:
        fresh = [r for r in book.rules if kr._layer_applies(r.layer, layer)
                 and (r.test is None or r.test(a, b, book) is not False)]
        assert list(book.matching(a, b, layer)) == fresh


@pytest.mark.parametrize(("pattern", "net", "fits"), [
    ("LIV.", "LIVE", True), ("LIV", "LIVE", False), ("LIV.", "live", False), ("^LIVE$", "LIVE", True),
    ("(LIVE|X)", "X", True), ("L[I]VE", "LIVE", True), ("LI*", "LIVE", True), ("L.*E", "LIVE", True),
    ("*+MID", "/pwr/+MID", True), ("*+MID", "/pwr/MID", False), ("Net-(U1-Pad3)", "Net-(U1-Pad3)", True),
    ("D[0]", "D[0]", True), ("~{RESET}", "~{RESET}", True), ("[", "[", True), ("[", "X", False),
    ("*a*b*c*d*e*", "xaxbxcxdxe", True), ("*.*.*.*.*", "a.b.c.d.e", True),   # wildcards, however many
    ("a*a*a*a*", "aaaa", True), ("a{2}", "aa", True),
])
def test_a_class_pattern_is_a_wildcard_or_a_regular_expression(pattern: str, net: str, fits: bool) -> None:
    """KiCad 10 tries both, for the whole name and in the case written."""
    assert kr.net_pattern_match(net, pattern) is fits
    kr.net_pattern_match("a" * 200, pattern)   # and none takes long


@pytest.mark.parametrize("pattern", ["(a+)+b", "(a|a)*b", "((a*))*b", "(a{1,9}){9}b", "a+a+a+a+a+b", "(x*)+"])
def test_a_class_pattern_that_could_take_minutes_stops(pattern: str, tmp_path: Path) -> None:
    """A hostile project file can't hang the reader, and a pattern left out would lose its class's distance."""
    pro = tmp_path / "x.kicad_pro"
    pro.write_text(json.dumps({"net_settings": {"netclass_patterns": [{"netclass": "A", "pattern": pattern}]}}),
                   encoding="utf-8")
    with pytest.raises(ValueError, match=r"x\.kicad_pro.*too complex"):
        kr.load(pro)


def test_a_long_name_and_a_class_pattern_that_could_take_minutes_stop() -> None:
    """The time grows with the name's length too; a plain wildcard takes names of any length."""
    with pytest.raises(BoardError, match="too complex for a net name of 3001 letters"):
        kr.net_pattern_match("a" * 3000 + "b", "a+a+a+a+c")
    assert kr.net_pattern_match("a" * 3000 + "b", "a*b")
    assert kr.net_pattern_match("/Sheet/" * 20 + "HV1", ".*HV[0-9]+")


def test_a_text_without_its_end_takes_no_time() -> None:
    """Each quote in it could start another search to the file's end: hours for a hostile file of 1 MB."""
    text = '(rule "' + '\\"' * 50_000 + "\\\n"
    began = time.perf_counter()
    assert kr._QUOTED.sub("", text) == "(rule "
    assert list(rule_probe._ends(text)) == []
    assert plain_rules.plain_rules(text, lambda _kind, _name: "hidden") == ['(rule "hidden"']
    assert time.perf_counter() - began < 5   # it took minutes


def test_classes_go_by_priority_and_a_size_comes_from_the_first_that_sets_it(tmp_path: Path) -> None:
    """KiCad merges a net's classes: the lowest priority number first, and what it leaves out from the next."""
    pro = tmp_path / "x.kicad_pro"
    pro.write_text(json.dumps({"net_settings": {
        "classes": [{"name": "Default", "track_width": 0.2, "via_diameter": 0.6, "via_drill": 0.3, "clearance": 0.2,
                     "priority": 2147483647},
                    {"name": "Late", "track_width": 3.0, "via_diameter": 2.0, "clearance": 0.4, "priority": 5},
                    {"name": "First", "track_width": 1.0, "priority": 1}],
        "netclass_patterns": [{"netclass": "Late", "pattern": "X"}, {"netclass": "First", "pattern": "X"}]}}),
        encoding="utf-8")
    book = kr.load(pro)
    assert book.net_classes("X") == ("First", "Late", "Default")
    assert book.net_class("X") == "First"
    assert book.width("X") == 1.0
    assert book.via("X") == (2.0, 0.3)
    assert book.spacing(kr.Item("X"), kr.Item("Y")) == 0.4


def test_copper_without_a_net_is_in_the_default_class_only() -> None:
    """A pattern that matches the empty name (*, N*) doesn't give it a class: so in KiCad."""
    book = kr.RuleBook({"Default": kr.NetClass("Default"), "HV": kr.NetClass("HV")}, [("*", "HV"), ("N*", "HV")])
    assert book.net_classes("") == ("Default",)
    assert book.net_classes("N1") == ("HV", "Default")


@pytest.mark.parametrize(("clause", "front", "back"), [
    (None, True, True), ("outer", True, True), ("inner", False, False), ("F.Cu", True, False), ("*.Cu", True, True),
    ("In1.Cu", False, False), ("In*", False, False), ("Top", True, True), ("To*", True, True), ("f.cu", False, False)])
def test_layer_clauses(clause: str | None, front: bool, back: bool) -> None:
    """A clause that names no layer of KiCad's may be a name the board gives one: such a rule counts everywhere."""
    assert (kr._layer_applies(clause, "F.Cu"), kr._layer_applies(clause, "B.Cu")) == (front, back)
    assert kr._layer_applies(clause, None)


def test_physical_rules_count_between_nets() -> None:
    """physical_clearance asks like clearance, and physical_hole_clearance like hole_clearance, of any copper."""
    book = kr.RuleBook({"Default": kr.NetClass("Default")}, rules=kr.parse_rules(
        "(rule a (constraint physical_clearance (min 2mm)) (constraint physical_hole_clearance (min 3mm)))"))
    via = kr.Item("A", "Via")
    assert book.clearance(via, kr.Item("B", "Track")) == 2.0
    assert book.hole_gap(via, kr.Item("B", "Track")) == book.physical_hole_gap(via, kr.Item("A", "Pad")) == 3.0


def test_no_net_is_nobodys_alias() -> None:
    """Copper drawn without a net is read in its own way, so it never shares an answer with a plain net."""
    book = kr.RuleBook({"Default": kr.NetClass("Default")})
    assert book.alias("A") == book.alias("B") == "A"
    assert book.alias("") == ""


def rules(text: str, **settings: object) -> kr.RuleBook:
    """Return a book of the rules in text and two classes, Default (0.2 mm) and Wide (0.9 mm, net W)."""
    classes = {"Default": kr.NetClass("Default", 0.2), "Wide": kr.NetClass("Wide", 0.9)}
    book = kr.RuleBook(classes, assignments={"W": ("Wide",)}, rules=kr.parse_rules(text))
    for name, value in settings.items():
        setattr(book, name, value)
    return book


def test_the_larger_class_counts_whichever_item_has_it() -> None:
    """Between a net of a wide class and one of a narrow class the wide one's clearance holds, both ways round."""
    book = rules("")
    assert [book.spacing(kr.Item(a), kr.Item(b)) for a, b in (("W", "x"), ("x", "W"), ("x", "y"))] == [0.9, 0.9, 0.2]
    assert [book.clearance(kr.Item(a), kr.Item(b)) for a, b in (("W", "x"), ("x", "W"), ("x", "y"))] == [0.9, 0.9, 0.2]


def test_the_last_rule_that_fits_decides_the_clearance() -> None:
    """As in KiCad a later rule may ask less than an earlier one and the class; the largest creepage still counts."""
    first = "(rule first (constraint clearance (min 3mm)) (constraint creepage (min 2mm)))"
    last = ("(rule last (condition \"A.NetName == 'W'\") (constraint clearance (min 0.4mm)) "
            "(constraint creepage (min 1mm)))")
    book, (w, x, y) = rules(first + last), (kr.Item(n) for n in "Wxy")
    assert [(book.clearance(a, b), book.spacing(a, b)) for a, b in ((w, x), (x, w), (x, y))] == [
        (0.4, 2.0), (0.4, 2.0), (3.0, 3.0)]
    assert rules(last + first).clearance(w, x) == 3.0


def test_a_rule_for_one_layer_counts_there_only() -> None:
    """Without a layer the stricter of the two sides holds: a via or a plated pad stands on both."""
    book = rules("(rule back (layer B.Cu) (constraint clearance (min 0.1mm)))")
    a, b = kr.Item("x"), kr.Item("y")
    assert [book.clearance(a, b, on) for on in ("F.Cu", "B.Cu", None)] == [0.2, 0.1, 0.2]


def test_copper_without_a_net_is_not_one_net() -> None:
    """Two items without a net keep their distance: they are not joined by both having none."""
    book = rules("")
    assert book.spacing(kr.Item(""), kr.Item("")) == book.clearance(kr.Item(""), kr.Item("")) == 0.2


def test_hole_to_hole_takes_the_larger_of_board_and_rule() -> None:
    """A rule raises the board's least distance between holes and never lowers it."""
    text = "(rule h (condition \"A.NetClass == 'Wide'\") (constraint hole_to_hole (min 0.8mm)))"
    a, b = kr.Item("W", "Via"), kr.Item("x", "Via")
    assert rules(text, hole_to_hole=0.5).hole_hole(a, b) == rules(text, hole_to_hole=0.5).hole_hole(b, a) == 0.8
    assert rules(text, hole_to_hole=1.5).hole_hole(a, b) == 1.5
    assert rules(text, hole_to_hole=0.5).hole_hole(b, b) == 0.5


def test_what_sets_a_distance_is_named() -> None:
    """A distance is put down to the rule, class or board minimum it comes from, not to another that matches."""
    low = "(rule low (condition \"A.NetClass == 'Wide'\") (constraint clearance (min 0.5mm)))"
    high = "(rule high (condition \"A.NetClass == 'Wide'\") (constraint creepage (min 3mm)))"
    w, x = kr.Item("W"), kr.Item("x")
    assert rules(low + high).spacing_source(w, x) == rules(low + high).spacing_source(x, w) == "creepage rule 'high'"
    assert rules(low).spacing_source(x, w) == rules(low).clearance_source(w, x) == "clearance rule 'low'"
    assert rules(low).spacing_source(x, kr.Item("y")) == "net class 'Default'"
    assert rules("").spacing_source(x, w) == "net class 'Wide'"
    assert rules("", least=kr.NetClass("board", 1.1)).spacing_source(x, w) == "the board's minimum clearance"


OWN = "A.memberOfFootprint('U1') && B.memberOfFootprint('U1')"


@pytest.mark.parametrize(("condition", "more", "want"), [
    (OWN, "", {"U1": 1.5}),
    ("B.memberOfFootprint('U1') && A.memberOfFootprint('U1')", "", {"U1": 1.5}),
    ("A.memberOfFootprint('U1') && A.memberOfFootprint('U1')", "", {}),       # says nothing of the other item
    ("A.memberOfFootprint('U1') && B.memberOfFootprint('U2')", "", {}),       # between two parts
    ("A.memberOfFootprint('U*') && B.memberOfFootprint('U*')", "", {}),       # any two of many parts
    ("A.memberOfFootprint('U?') && B.memberOfFootprint('U?')", "", {}),
    ("A.memberOfFootprint('U1') || B.memberOfFootprint('U1')", "", {}),       # to everything beside the part
    (OWN, "(layer outer)", {}),                                                # not on every layer
])
def test_a_parts_own_creepage_needs_both_items_in_that_one_part(condition: str, more: str,
                                                                want: dict[str, float]) -> None:
    """Only a rule about two items of one part on all layers may let that part's pads be closer together."""
    book = rules(f'(rule own {more} (condition "{condition}") (constraint creepage (min 1.5mm)))')
    assert book.own_pad_creepage() == want


def test_a_later_creepage_rule_ends_a_parts_own() -> None:
    """The last rule wins in KiCad: a creepage rule after a part's own ends it, one before it or of another kind not."""
    own = f'(rule own (condition "{OWN}") (constraint creepage (min 1.5mm)))'
    wide = "(rule wide (constraint creepage (min 6mm)))"
    assert rules(own + wide).own_pad_creepage() == {}
    assert rules(wide + own).own_pad_creepage() == {"U1": 1.5}
    assert rules(own + wide.replace("creepage", "clearance")).own_pad_creepage() == {"U1": 1.5}


def test_parts_a_rule_names() -> None:
    """A part counts as named by its reference, a pattern, or any library name; creepage: by creepage rules only."""
    text = "(rule r (condition \"A.memberOfFootprint('{}')\") (constraint {} (min 1mm)))"
    named = {ref: rules(text.format(ref, "clearance")) for ref in ("U1", "U*", "Lib:Part")}
    assert [named["U1"].names_part(p) for p in ("U1", "U2")] == [True, False]
    assert [named["U*"].names_part(p) for p in ("U1", "R2")] == [True, False]
    assert named["Lib:Part"].names_part("R2")
    assert not named["U1"].names_part("U1", creepage=True)
    assert rules(text.format("U1", "creepage")).names_part("U1", creepage=True)
    assert not rules("(rule r (condition \"A.hasNetclass('U1')\") (constraint creepage (min 1mm)))").names_part("U1")


def test_odd_forms_in_a_rule_file_do_not_hide_the_next_rule() -> None:
    """Words, empty lists and other clauses between and inside rules are passed over; the distances stay."""
    text = ("word () (rule) (note x) "
            "(rule a () word (severity error) (constraint clearance word () (max 9mm) (min 2mm)))")
    (rule,) = kr.parse_rules(text)
    assert (rule.name, rule.mins) == ("a", {"clearance": 2.0})


def test_both_kinds_of_quotes() -> None:
    """A text may stand in single or double quotes, and an empty one is a text too."""
    for quoted in ("'W'", '"W"'):
        test = kr.Rule("r", None, kr.parse_condition(f"A.NetName == {quoted}"), {}).test
        assert test is not None
        assert [test(kr.Item(net), None, rules("")) for net in ("W", "x")] == [True, False]
    empty = kr.Rule("r", None, kr.parse_condition("A.NetName == ''"), {}).test
    assert empty is not None
    assert empty(kr.Item("x"), None, rules("")) is False


def test_a_rule_file_can_be_given(tmp_path: Path) -> None:
    """load() reads the rule file it is given instead of the one beside the project."""
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps(PRO), encoding="utf-8")
    for name, gap in (("b", 1), ("other", 2)):
        text = f"(rule {name} (constraint clearance (min {gap}mm)))"
        (tmp_path / f"{name}.kicad_dru").write_text(text, encoding="utf-8")
    assert [r.name for r in kr.load(pro).rules] == ["b"]
    assert [r.name for r in kr.load(pro, tmp_path / "other.kicad_dru").rules] == ["other"]


@pytest.mark.parametrize(("version", "listed"), [(None, True), (0, True), (2, True), (3, False), (5, False)])
def test_an_older_project_lists_the_nets_in_the_class(version: int | None, listed: bool, tmp_path: Path) -> None:
    """KiCad 10 takes the list from a project before KiCad 7, and only from such a one."""
    settings: dict[str, object] = {"classes": [{"name": "Default"}, {"name": "Mains", "nets": ["LINE", "D[0]"]}]}
    if version is not None:
        settings["meta"] = {"version": version}
    pro = tmp_path / "a.kicad_pro"
    pro.write_text(json.dumps({"net_settings": settings}), encoding="utf-8")
    assert ("Mains" in kr.load(pro).net_classes("LINE")) is listed
    assert "Mains" not in kr.load(pro).net_classes("GND")


def test_what_the_board_file_says_of_classes_and_plating(tmp_path: Path) -> None:
    """Classes in the board (KiCad 5) stop the run, a text that only mentions them doesn't; a plated edge is noted."""
    pro, pcb = tmp_path / "a.kicad_pro", tmp_path / "a.kicad_pcb"
    pro.write_text("{}", encoding="utf-8")
    pcb.write_text('(kicad_pcb (gr_text "a \\" (net_class Mains (edge_plating no)"))', encoding="utf-8")
    assert not kr.load(pro, board=pcb).edge_plating
    pcb.write_text("(kicad_pcb (setup (stackup (edge_plating yes))))", encoding="utf-8")
    assert kr.load(pro, board=pcb).edge_plating
    pcb.write_text('(kicad_pcb\n  (net_class Default "" (clearance 0.2)))', encoding="utf-8")
    with pytest.raises(ValueError, match=r"a\.kicad_pcb: an old board"):
        kr.load(pro, board=pcb)
