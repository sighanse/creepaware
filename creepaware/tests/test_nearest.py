"""Tests for nearest.py: the nearest places are the real ones, also where they are far enough (needs pcbnew).

For more random boards, against the second calculations: python creepaware/tests/test_nearest.py 300 400
"""
from __future__ import annotations

import itertools
import math
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path[0] = str(Path(__file__).resolve().parents[2])

import pytest

from creepaware._internal import board_copper as bc
from creepaware._internal import gap_check as gc
from creepaware._internal import kicad_rules as kr
from creepaware._internal import nearest
from creepaware.tests import test_air_gaps as air
from creepaware.tests import test_random_gaps as rg
from creepaware.tests.test_gap_check import OWN, RULES, add_part, board_with, book_of

pytest.importorskip("pcbnew")
FAR = 12.0      # mm, as far as the second calculations look
NO_RULES = kr.RuleBook({"Default": kr.NetClass("Default", 0.0)}, [], rules=[])


def ruler(board: object, rules: str = RULES) -> gc.Ruler:
    """Return the measuring of a board without pours, by the given rules."""
    return gc.Ruler(board, book_of(rules), [])


def compare(seed: int) -> list[str]:
    """Return where nearest.pair() and the second calculations differ on a seed's board."""
    made = rg.plan(seed)
    if not all(made.nets):   # a crowded board had room for one net only
        return []
    (a_top, a_low), (b_top, b_low) = ([[t for t in net if t.side == s] for s in (0, 1)] for net in made.nets)
    ref = rg.Reference(made, FAR + 0.5)
    along = min(ref.one_side(a_top, b_top), ref.one_side(a_low, b_low), ref.through(a_top, b_low),
                ref.through(a_low, b_top))
    flat = min((air.straight(one, two) for one, two in
                (*itertools.product(a_top, b_top), *itertools.product(a_low, b_low))), default=math.inf)
    straight = min(flat, air.across(made, a_top, b_low, FAR), air.across(made, b_top, a_low, FAR))
    out = []
    found = nearest.pair(gc.Ruler(rg.board_of(made), NO_RULES, []), "LINE", "GND")
    for way, real, longer, shorter in zip(found, (along, straight), (rg.LONGER, air.LONGER),
                                          (rg.SHORTER, air.SHORTER), strict=True):
        mine = way.place.gap if way.place else math.inf
        if min(mine, FAR) > real + longer or mine < min(real, FAR) - shorter:
            out.append(f"{way.kind}: found {mine:.3f}, reference {real:.3f}")
    return out


@pytest.mark.parametrize("seed", range(50000, 50010))
def test_random_boards(seed: int) -> None:
    """The nearest place is never told farther than the second calculation has it, and hardly nearer."""
    assert compare(seed) == []


def test_a_pair_too_close() -> None:
    """Every place too close is there, and the verdict's figures are the check's."""
    board = board_with(("LINE", "F", 20, 20), ("GND", "F", 25, 20), ("GND", "F", 14, 60), ("LINE", "F", 20, 60))
    along, through = nearest.pair(ruler(board), "GND", "LINE")
    assert (along.need, along.rule) == (6.4, "mains to the rest")
    assert sorted(round(g.gap, 1) for g in along.close) == [4.0, 5.0]
    assert along.place
    assert along.place.gap == pytest.approx(4.0, abs=0.03)
    assert [round(g.gap, 1) for g in through.close] == [4.0]
    assert (through.need, along.accepted) == (5.0, ())


def test_a_pair_far_enough_and_one_far_away() -> None:
    """A distance just kept reads as kept; beyond the search there is no place, and that is said."""
    board = board_with(("LINE", "F", 10, 20), ("GND", "F", 17.4, 20), ("HOT", "F", 90, 80))
    along, through = nearest.pair(ruler(board), "LINE", "GND")
    assert (along.close, through.close) == ((), ())
    assert along.place
    assert through.place
    assert along.place.gap == 6.4   # measured up to SLACK short, and passed: no reader should see 6.39 of 6.4
    assert through.place.gap == pytest.approx(6.4, abs=0.03)
    along, through = nearest.pair(ruler(board), "LINE", "HOT")
    assert along.place is through.place is None
    assert "more than 30 mm; 6.4 mm required (mains to the rest)" in along.lines()[0]


def test_a_pair_no_rule_asks_anything_of() -> None:
    """It is measured all the same, and never fails."""
    along, _ = nearest.pair(ruler(board_with(("VCC", "F", 10, 20), ("GND", "F", 13, 20))), "VCC", "GND")
    assert (along.need, along.close) == (0.0, ())
    assert along.place
    assert along.place.gap == pytest.approx(2.0, abs=0.03)
    assert "no rule requires any" in along.lines()[0]


def test_a_pair_on_two_sides_goes_round_the_edge() -> None:
    """The way over the board's edge counts for a pair as well."""
    along, _ = nearest.pair(ruler(board_with(("LINE", "F", 3, 50), ("GND", "B", 5, 50))), "LINE", "GND")
    assert along.place
    assert along.place.layer == "round the edge"
    assert along.place.gap == pytest.approx(2.5 + 1.6 + 4.5, abs=0.05)


def test_a_parts_own_rules_count_for_a_pair() -> None:
    """Pads a rule accepts are listed apart; where the part asks more, being closer is a fault."""
    board = board_with(("LINE", "F", 20, 80), ("GND", "F", 60, 80))
    add_part(board, "C1", ("LINE", 40, 40), ("GND", 45, 40))
    along, _ = nearest.pair(ruler(board), "LINE", "GND")
    assert [g.part for g in along.accepted] == ["C1"]
    assert along.close == ()
    assert "apart from the own pads below" in along.lines()[0]
    add_part(board, "U1", ("LINE", 40, 20), ("GND", 50, 20))
    along, _ = nearest.pair(ruler(board, RULES + OWN.format(9)), "LINE", "GND")
    assert [(g.rule, round(g.gap)) for g in along.close] == [("own pads of U1", 8)]


def test_only_the_measuring_is_made_up_for() -> None:
    """A gap well under what is asked belongs to copper the rules ask less of: it must be shown as it is."""
    def gap(mm: float) -> gc.Gap:
        return gc.Gap("A", "B", "top", 5.0, mm, 0.0, 0.0)
    assert nearest._far_enough(gap(5.0 - bc.SLACK)).gap == 5.0
    assert nearest._far_enough(gap(4.9)).gap == 4.9
    assert nearest._far_enough(gap(5.3)).gap == 5.3


def test_the_table_tells_the_nearest_place_of_every_two_classes() -> None:
    """Too close, far enough and too far to look: a row each, with the counts of the check."""
    board = board_with(("LINE", "F", 20, 20), ("GND", "F", 25, 20), ("HOT", "F", 30.5, 20), ("VCC", "F", 80, 80))
    it = ruler(board)
    rows = nearest.table(it, gc.gaps_of(it))
    got = {(r.kind, r.between): (r.need, r.pairs, r.close, r.place and round(r.place.gap, 1)) for r in rows}
    assert got == {
        (gc.CREEPAGE, ("Default", "Mains")): (6.4, 2, 1, 4.0),
        (gc.CREEPAGE, ("Mains", "Rail")): (6.4, 1, 0, 9.5),
        (gc.CREEPAGE, ("Default", "Rail")): (4.0, 2, 0, 4.5),
        (gc.CLEARANCE, ("Default", "Mains")): (5.0, 2, 1, 4.0),
        (gc.CLEARANCE, ("Mains", "Rail")): (5.0, 1, 0, 9.5)}
    far = ruler(board_with(("LINE", "F", 20, 20), ("GND", "F", 60, 20)))
    assert all(r.place is None and r.data()["more_than_mm"] == 2 * r.need for r in nearest.table(far, []))


def test_the_table_lists_a_part_that_asks_more_of_itself() -> None:
    """A row of its own, whether the part keeps its distance or not."""
    for away, close in ((10.0, 1), (12.0, 0)):
        board = board_with(("LINE", "F", 20, 80), ("GND", "F", 60, 80))
        add_part(board, "U1", ("LINE", 40, 40), ("GND", 40 + away, 40))
        it = ruler(board, RULES + OWN.format(9))
        [row] = [r for r in nearest.table(it, gc.gaps_of(it)) if r.rule == "own pads of U1"]
        assert (row.need, row.close) == (9.0, close)
        assert row.place
        assert row.place.gap == pytest.approx(away - 2, abs=0.03)


LAYERED = """(version 1)
(rule all (condition "A.NetClass == 'Mains' && B.NetClass != 'Mains'") (constraint clearance (min 5mm)))
(rule tracks (condition "A.NetClass == 'Mains' && B.NetClass != 'Mains' && B.Type == 'Track'")
  (constraint clearance (min {}mm)))"""


@pytest.mark.parametrize(("track", "rows"), [
    (9.5, {5.0: (6.0, 0), 9.5: (9.0, 1)}), (3, {5.0: (6.0, 0), 3.0: (None, 0)})])
def test_copper_asked_different_clearances(track: float, rows: dict[float, tuple[float | None, int]]) -> None:
    """Each distance asked has a row, measured to the copper it is asked of: a pad 6 mm away and a track 9 mm away."""
    board = board_with(("LINE", "F", 20, 40), ("GND", "F", 30, 40))
    add_part(board, "R1", ("GND", 12.5, 40))
    it = gc.Ruler(board, book_of(LAYERED.format(track)), [])
    got = {r.need: (r.place and round(r.place.gap, 1), r.close) for r in nearest.table(it, gc.gaps_of(it))}
    assert got == rows


if __name__ == "__main__":
    bad = {seed: wrong for seed in range(int(sys.argv[1]), int(sys.argv[2])) if (wrong := compare(seed))}
    print(*bad.items(), f"{len(bad)} boards bad", sep="\n")
    sys.exit(bool(bad))
