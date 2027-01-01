"""Tests for show_rules.py: what a board's rules ask between two nets, and where that comes from."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from creepaware._internal import kicad_rules as kr
from creepaware._internal import show_rules
from creepaware._internal.errors import BoardError
from creepaware._internal.net_choice import find

RULES = """(version 1)
(rule "mains" (condition "A.NetClass == 'Mains' && B.NetClass != 'Mains'")
  (constraint clearance (min 5mm)) (constraint creepage (min 6.4mm)))
(rule "pours" (condition "A.NetClass == 'Mains' && B.Type == 'Zone'") (constraint creepage (min 8mm)))
(rule "C1 pads" (condition "A.memberOfFootprint('C1') && B.memberOfFootprint('C1')") (constraint creepage (min 2mm)))
"""


def book() -> kr.RuleBook:
    """Return rules with a mains class, a rule for pours only and one for the pads of a part."""
    classes = {"Default": kr.NetClass("Default"), "Mains": kr.NetClass("Mains", 1.0, 2.0),
               "Wide": kr.NetClass("Wide", 0.5)}
    return kr.RuleBook(classes, [("L*", "Mains"), ("W*", "Wide")], rules=kr.parse_rules(RULES))


def test_the_most_any_copper_needs_and_the_rule_behind_it() -> None:
    """The distance is the largest of all kinds of copper; each rule that fits is listed with what it is for."""
    got = show_rules.ask(book(), "GND", "LINE", {"C1": {"GND", "LINE"}, "C2": {"GND", "LINE"}})
    assert (got.clearance, got.clearance_from) == (5.0, "rule 'mains'")
    assert (got.creepage, got.creepage_from) == (8.0, "rule 'pours'")
    assert [(f.rule, f.kind, f.mm) for f in got.fits] == [
        ("mains", "clearance", 5.0), ("mains", "creepage", 6.4), ("pours", "creepage", 8.0),
        ("C1 pads", "creepage", 2.0)]
    assert "Zone" in got.fits[2].where
    assert got.fits[3].where == "pads of C1"
    assert "several require a creepage" in "\n".join(show_rules.pair_lines(book(), "GND", "LINE", got))


def test_a_part_on_other_nets_is_no_concern() -> None:
    """A rule for a part's own pads is left out for nets the part isn't on."""
    got = show_rules.ask(book(), "GND", "LINE", {"C1": {"GND", "OTHER"}})
    assert [f.rule for f in got.fits] == ["mains", "mains", "pours"]


def test_without_a_custom_rule_the_net_class_is_named() -> None:
    """Two nets no custom rule fits keep the larger clearance of their classes."""
    got = show_rules.ask(book(), "A", "WIRE")
    assert (got.clearance, got.clearance_from, got.creepage, got.fits) == (0.5, "net class 'Wide'", 0.0, ())


def test_pairs_are_grouped_by_what_is_asked() -> None:
    """Pairs with the same answer make one group, and pairs only the classes concern are left out."""
    first, second = show_rules.groups(book(), ["GND", "LINE", "LOAD", "SDA"])
    assert (first[0].clearance, first[1]) == (5.0, [("GND", "LINE"), ("GND", "LOAD"), ("LINE", "SDA"), ("LOAD", "SDA")])
    assert (second[0].clearance, second[1]) == (1.0, [("LINE", "LOAD")])


def test_a_net_is_found_without_its_sheet() -> None:
    """The last part of a net's name is enough when only one has it; a typo gets suggestions."""
    nets = ["/a/SDA", "/b/SCL", "/c/SCL", "GND"]
    assert find("SDA", nets) == "/a/SDA"
    for name, near in (("SCL", "/b/SCL, /c/SCL"), ("GDN", "GND")):
        with pytest.raises(BoardError, match=re.escape(f"did you mean {near}?")):
            find(name, nets)


def test_the_command_on_the_demo_board(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """From a board file: the pair as text and JSON, the overview, and a stop on one net only."""
    pytest.importorskip("pcbnew")
    from creepaware._internal import demo_board
    pcb, out = tmp_path / "demo.kicad_pcb", tmp_path / "rules.json"
    demo_board.main(["--out", str(pcb)])
    assert show_rules.main([str(pcb), "LINE", "GND", "--json", str(out)]) == 0
    assert "creepage 6.4 mm, along the surface: rule 'Mains to low voltage'" in capsys.readouterr().out
    (pair,) = json.loads(out.read_text(encoding="utf-8"))["pairs"]
    assert (pair["nets"], pair["creepage_mm"]) == (["LINE", "GND"], 6.4)
    assert show_rules.main([str(pcb)]) == 0
    assert "creepage 3 mm (rule 'Mains to mains')" in capsys.readouterr().out
    for wrong in (["LINE"], ["LINE", "LINE"]):
        with pytest.raises(SystemExit):
            show_rules.main([str(pcb), *wrong])
    with pytest.raises(SystemExit):
        show_rules.main([str(pcb), "GND", "-HV"])
    assert "put --: rules BOARD -- -HV GND" in capsys.readouterr().err
    with pytest.raises(SystemExit):   # taken for a name now
        show_rules.main([str(pcb), "--", "-HV", "GND"])
    assert "no net '-HV' on the board" in capsys.readouterr().err


def test_the_overview_tells_which_nets_each_class_has(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A mains net that was forgotten stands with the Default nets, and a class without a net shows as well."""
    pytest.importorskip("pcbnew")
    from creepaware._internal import demo_board
    pcb, out = tmp_path / "demo.kicad_pcb", tmp_path / "rules.json"
    demo_board.make(pcb)
    project = json.loads(pcb.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
    project["net_settings"]["classes"].append({**project["net_settings"]["classes"][0], "name": "Spare"})
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(project), encoding="utf-8")
    assert show_rules.main([str(pcb), "--json", str(out)]) == 0
    classes = json.loads(out.read_text(encoding="utf-8"))["net_classes"]
    assert "LINE" in classes["Mains"]
    assert "GND" in classes["Default"]
    assert classes["Spare"] == []
    nets = [n for group in classes.values() for n in group]
    assert sorted(nets) == sorted({net for part in demo_board.PARTS for net, _x, _y in part.pads})
    assert "Mains" in capsys.readouterr().out
