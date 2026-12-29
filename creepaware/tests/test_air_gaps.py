"""Tests for air_gaps.py: clearance on random boards beside a second calculation, and on small boards by hand.

For many more random boards, from the folder that holds creepaware/ (about 1 s each):
  python -m creepaware.tests.test_air_gaps 0 300     # seeds 0 to 299: a line for each bad one, exit 1 if there is any

The second calculation knows the board as boxes, circles and thick lines, not as KiCad's polygons, and tries every pair
of places on a rim. What KiCad's rules ask is compared with its DRC in test_random_rules.py.
"""
from __future__ import annotations

import itertools
import math
import random
import sys
from collections.abc import Iterator

import pytest

pytest.importorskip("pcbnew")
from creepaware._internal import air_gaps, board_copper, surface
from creepaware._internal import gap_check as gc
from creepaware._internal import kicad_rules as kr
from creepaware.tests.test_random_gaps import (
    LOOK,
    THICK,
    Box,
    Line,
    Plan,
    Point,
    between,
    board_of,
    plan,
)

RIM = 0.1        # mm between the places on a rim
LONGER, SHORTER = 0.01, 0.05   # mm, how much more and less the check may say
JUST = 0.03      # mm, asked beyond what is there: the check must still find it


def places(made: Plan, book: kr.RuleBook, least: float = gc.LEAST) -> list[air_gaps.Place]:
    """Return what the clearance check finds on a plan's board between its two nets."""
    board = board_of(made)
    ground = surface.Surface(board_copper.outline(board), THICK, 1.0)
    return [p for p in air_gaps.Air(board, book).find(ground, least) if {p.net, p.other} == {"LINE", "GND"}]


def rule(text: str) -> kr.RuleBook:
    """Return a rule book with these rules and one net class of 0.2 mm."""
    return kr.RuleBook({"Default": kr.NetClass("Default", 0.2)}, [], rules=kr.parse_rules(f"(version 1){text}"))


def least_gaps(made: Plan, need: float) -> tuple[float, float]:
    """Return the shortest ways the check finds: on one side, and to the other (inf: none below need)."""
    far = f'(rule far (condition "A.NetName != B.NetName") (constraint clearance (min {need}mm)))'
    found = places(made, rule(far))
    return (min((p.gap for p in found if p.layer is not None), default=math.inf),
            min((p.gap for p in found if p.layer is None), default=math.inf))


def straight(one: Line, two: Line) -> float:
    """Return the gap between two tracks that don't cross: from an end of one to the other."""
    return min(*(two.off(p) - one.r for p in (one.a, one.b)), *(one.off(p) - two.r for p in (two.a, two.b)))


def rims(made: Plan) -> Iterator[list[Point]]:
    """Yield the corners of the board's edge and of each opening."""
    yield made.edge
    for cut in made.cuts:
        if not cut.open:
            yield cut.corners() if cut.h else [(cut.x + cut.w * math.cos(k * math.pi / 90),
                                                cut.y + cut.w * math.sin(k * math.pi / 90)) for k in range(180)]


def beside(made: Plan, a: Point, b: Point) -> bool:
    """Return True if no part of a straight line lies over the board."""
    return all(any(c.off(p) < 1e-3 for c in made.cuts) or min(p[0], p[1], made.width - p[0], made.height - p[1]) < 1e-3
               for p in between(a, b, LOOK))


def across(made: Plan, tops: list[Line], lows: list[Line], most: float) -> float:
    """Return the shortest way from copper on one side to the other, if below most: one bend beside it or none."""
    best = most
    for rim in rims(made):
        spots = [p for a, b in zip(rim, rim[1:] + rim[:1], strict=True) for p in between(a, b, RIM)]
        near = [(min(t.off(p) for t in tops), min(t.off(p) for t in lows), p) for p in spots] if tops and lows else []
        best = min([best, *(a + b + THICK for a, b, _p in near)])
        ends = sorted((b, p) for _a, b, p in near)
        for a, _b, p in sorted(near):
            for b, q in ends:
                if a + b + THICK >= best - 1e-6:
                    break
                for way in ([p, q], *([p, c, q] for c in (rim if len(rim) < 20 else ()))):
                    flat = sum(math.dist(*leg) for leg in itertools.pairwise(way))
                    whole = a + b + math.hypot(flat, THICK)
                    if whole < best and all(beside(made, *leg) for leg in itertools.pairwise(way)):
                        best = whole
    return best if best < most else math.inf


def compare(seed: int) -> list[str]:
    """Return where the check and the second calculation differ on a seed's board."""
    made = plan(seed)
    if not all(made.nets):   # a crowded board had room for one net only
        return []
    need = round(random.Random(-seed - 1).uniform(2.0, 8.0), 3)  # noqa: S311 (test boards)
    (a_top, a_low), (b_top, b_low) = ([[t for t in net if t.side == s] for s in (0, 1)] for net in made.nets)
    same_side = *itertools.product(a_top, b_top), *itertools.product(a_low, b_low)
    flat = min((straight(one, two) for one, two in same_side), default=math.inf)
    over = min(across(made, a_top, b_low, need + 0.5), across(made, b_top, a_low, need + 0.5))
    out = []
    for name, mine, real in zip(("one side", "the other side"), least_gaps(made, need), (flat, over), strict=True):
        if min(mine, need) > real + LONGER or mine < real - SHORTER:
            out.append(f"{name}: check {mine:.3f}, reference {real:.3f}, asked {need:.3f}")
    if gc.LEAST < over < math.inf and least_gaps(made, round(over + JUST, 3))[1] == math.inf:
        out.append(f"the other side: nothing found, reference {over:.3f}, asked {over + JUST:.3f}")
    return out


@pytest.mark.parametrize("seed", range(10))
def test_random_clearances(seed: int) -> None:
    """The check never says more than the reference, and hardly less."""
    assert compare(seed) == []


EDGE = [(0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0)]


def two(first: Line, second: Line, *cuts: Box) -> Plan:
    """Return a 20 mm board with a track of each net."""
    return Plan(20, 20, EDGE, list(cuts), ([first], [second]))


def test_a_slot_does_not_lengthen_the_way_through_the_air() -> None:
    """Between two tracks 5 mm apart with a slot between them: the way along the surface is longer, this one is not."""
    slot = Box(8, 10, 1.0, 3.0)
    one, _other = least_gaps(two(Line((5, 9), (5, 11), 0.5, 0), Line((11, 9), (11, 11), 0.5, 0), slot), 6)
    assert one == pytest.approx(5.0, abs=0.02)


def test_the_way_to_the_other_side_slants_through_an_opening() -> None:
    """From one side of a slot to the other side of it: across and down at once. By the wall it would be longer."""
    slot = Box(8, 10, 1.0, 3.0)
    _one, over = least_gaps(two(Line((5, 9), (5, 11), 0.5, 0), Line((11, 9), (11, 11), 0.5, 1), slot), 8)
    assert over == pytest.approx(1.5 + math.hypot(2.0, THICK) + 1.5, abs=0.01)


@pytest.mark.parametrize("sides", [(0, 1), (1, 0)])
def test_a_slanted_way_just_too_short_is_found(sides: tuple[int, int]) -> None:
    """Copper far from one side of a slot and near the other: found whichever net comes first."""
    slot, (a, b) = Box(10, 10, 1.0, 5.0), sides
    lines = Line((5.4, 9), (5.4, 11), 0.2, a), Line((11.6, 9), (11.6, 11), 0.2, b)
    way = 3.4 + math.hypot(2.0, THICK) + 0.4
    for pair in (lines, lines[::-1]):
        assert least_gaps(two(*pair, slot), round(way + JUST, 3))[1] == pytest.approx(way, abs=0.01)


def test_without_an_opening_near_the_other_side_is_far() -> None:
    """Copper right above other copper, 10 mm from the edge: the board itself is no way through the air."""
    assert least_gaps(two(Line((10, 9), (10, 11), 0.5, 0), Line((10, 9), (10, 11), 0.5, 1)), 8) == (math.inf, math.inf)


def test_round_a_corner_of_the_board_the_way_stays_beside_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Straight from one edge to the next would go through the corner."""
    one, other = Line((0.8, 4), (0.8, 6), 0.5, 0), Line((4, 0.8), (6, 0.8), 0.5, 1)
    _one, over = least_gaps(two(one, other), 9)
    assert over == pytest.approx(across(two(one, other), [one], [other], 9), abs=0.01)
    monkeypatch.setitem(globals(), "beside", lambda *_: True)   # through the board it would be shorter
    assert over > across(two(one, other), [one], [other], 9) + 0.05


LAST = """(rule wide (condition "A.NetName == 'LINE'") (constraint clearance (min 5mm)))
(rule tracks (condition "A.NetName == 'LINE' && B.Type == 'Track'") (constraint clearance (min 3mm)))"""


@pytest.mark.parametrize(("text", "asked"), [
    (LAST, [(3.0, "tracks")]), ("\n".join(LAST.splitlines()[::-1]), [(5.0, "wide")]),
    (LAST.replace("(constraint clearance (min 5mm))", "(constraint physical_clearance (min 5mm))"), [(5.0, "wide")]),
    ("", [])])
def test_the_last_rule_that_fits_decides(text: str, asked: list[tuple[float, str]]) -> None:
    """As in KiCad, also where it asks less; physical_clearance is asked by itself. Tracks 2 mm apart."""
    found = places(two(Line((5, 9), (5, 11), 0.5, 0), Line((8, 9), (8, 11), 0.5, 0)), rule(text))
    assert [(p.need, p.rule) for p in found] == asked


def test_a_net_class_asks_too() -> None:
    """Without a custom rule the larger clearance of the two nets' classes counts, and is named."""
    book = kr.RuleBook({"Default": kr.NetClass("Default", 0.2), "Hot": kr.NetClass("Hot", 4.0)}, [("LINE", "Hot")])
    (found,) = places(two(Line((5, 9), (5, 11), 0.5, 0), Line((8, 9), (8, 11), 0.5, 0)), book)
    assert (found.need, found.rule) == (4.0, "net class 'Hot'")
    assert found.gap == pytest.approx(2.0, abs=0.02)


def test_two_faults_at_one_pad_are_both_told() -> None:
    """Another distance under another rule is another fault; the same one met twice is told once, the worse."""
    def at(need: float, gap: float, rule_name: str) -> air_gaps.Place:
        return air_gaps.Place("A", "B", 0, need, gap, 1000, 2000, rule_name)
    out: air_gaps.Places = {("A", "B", 0): []}
    for place in (at(6, 5.48, "one"), at(5.5, 5.07, "two"), at(6, 5.5, "one"), at(5.6, 5.07, "three")):
        air_gaps._keep(out, place)
    assert out["A", "B", 0] == [at(6, 5.48, "one"), at(5.6, 5.07, "three")]


def main(start: int, end: int) -> int:
    """Compare the boards of seeds start to end - 1, print the bad ones and return 1 if there is any."""
    bad = [(seed, wrong) for seed in range(start, end) if (wrong := compare(seed))]
    for seed, wrong in bad:
        print(f"{seed}:", *wrong, sep="\n    ")
    print(f"{len(bad)} of {end - start} boards bad")
    return int(bool(bad))


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
