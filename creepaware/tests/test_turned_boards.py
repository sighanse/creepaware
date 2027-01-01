"""Measure a board again after it was moved, turned, turned over or its nets renamed: the distances must stay.

A few boards run with the other tests. For many more, from the folder that holds creepaware/ (about 3 s each):
  python -m creepaware.tests.test_turned_boards 0 200          # seeds 0 to 199: a line for each, exit 1 if one is bad
  python -m creepaware.tests.test_turned_boards 0 10 BOARD     # a board file of your own, in ten forms
Mixed up sides, directions or names give another answer in one form than in the other, whichever of the two is right.
"""
from __future__ import annotations

import math
import random
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import board_copper, board_files, gap_check  # noqa: E402 (after the skip)
from creepaware._internal import kicad_rules as kr  # noqa: E402
from creepaware._internal.errors import BoardError  # noqa: E402
from creepaware._internal.kicad.convert import given  # noqa: E402
from creepaware.tests import random_boards  # noqa: E402
from creepaware.tests.test_random_gaps import board_of, plan  # noqa: E402

NEAR = 0.03           # mm, how much a distance may change: a turned round shape gets its corners elsewhere
PLACE = 1.0           # mm, how far from its old place a gap may be found
MORE = 1.6            # random boards keep their rules, so these are asked for this many times their creepage
OWN_MORE = 1.05       # the same for a board file of your own, where more could give thousands of places

Key = tuple[frozenset[str], str, float, str]   # nets, side, distance asked, part whose own pads they are


@dataclass(frozen=True)
class Form:
    """What is done to a board: moved by (x, y) mm, turned (degrees), turned over, its nets renamed."""

    x: float = 0.0
    y: float = 0.0
    turn: float = 0.0
    over: bool = False
    renamed: bool = False

    def name(self, net: str) -> str:
        """Return a net's new name: the order of the names is another one, and none is found in another."""
        return f"~{255 - ord(net[0]):03d} {net[::-1]}" if self.renamed and net else net

    def side(self, where: str) -> str:
        """Return the report's word for a side after this."""
        return {"top": "bottom", "bottom": "top"}.get(where, where) if self.over else where

    def apply(self, board: Any) -> None:
        """Change a board."""
        middle, shift = pcbnew.VECTOR2I(*(pcbnew.FromMM(100),) * 2), pcbnew.VECTOR2I(
            pcbnew.FromMM(self.x), pcbnew.FromMM(self.y))
        for item in (*board.GetDrawings(), *board.GetFootprints(), *board.GetTracks(), *board.Zones()):
            if self.over:
                item.Flip(middle, pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
            item.Rotate(middle, pcbnew.EDA_ANGLE(self.turn, pcbnew.DEGREES_T))
            item.Move(shift)
        for net in board.GetNetsByName().values():
            net.SetNetname(self.name(net.GetNetname()))

    def rules(self, text: str) -> str:
        """Return a rule file's text for the changed board."""
        if self.over:
            swap = {"F.Cu": "B.Cu", "B.Cu": "F.Cu"}
            text = re.sub(r"[FB]\.Cu", lambda m: swap[m[0]], text)
        return re.sub(r"(NetName [!=]= ')([^']+)'", lambda m: f"{m[1]}{self.name(m[2])}'", text)

    def place(self, x: float, y: float) -> tuple[float, float]:
        """Return where a place on the sheet (mm) goes."""
        dx, dy, a = 100 - x if self.over else x - 100, y - 100, math.radians(self.turn)
        return (100 + dx * math.cos(a) + dy * math.sin(a) + self.x, 100 + dy * math.cos(a) - dx * math.sin(a) + self.y)

    def back(self, x: float, y: float) -> tuple[float, float]:
        """Return which place place() takes to (x, y)."""
        dx, dy, a = x - self.x - 100, y - self.y - 100, math.radians(self.turn)
        x, y = dx * math.cos(a) - dy * math.sin(a), dy * math.cos(a) + dx * math.sin(a)
        return 100 - x if self.over else x + 100, y + 100


FORMS = (Form(x=33.3, y=-17.77), Form(turn=90), Form(turn=180, over=True), Form(over=True), Form(renamed=True),
         Form(x=-41.0, y=7.123456, turn=37, over=True, renamed=True))


@dataclass
class Case:
    """A board file with its rules, and how its nets get their classes."""

    pcb: Path
    dru: str
    book: kr.RuleBook

    def measured(self, form: Form) -> dict[Key, list[tuple[float, float, float]]]:
        """Return the gaps of the board in a form, by its old names and sides: (mm, x, y) on the new sheet."""
        board = pcbnew.LoadBoard(str(self.pcb))
        old = {form.name(n): n for n in map(str, board.GetNetsByName())}
        classes = {new: tuple(c for c in self.book.net_classes(net) if c != "Default") for new, net in old.items()}
        form.apply(board)
        book = kr.RuleBook(self.book.classes, assignments=classes, priority=self.book.priority,
                           rules=kr.parse_rules(form.rules(self.dru)))
        out: dict[Key, list[tuple[float, float, float]]] = {}
        for g in gap_check.check(board, book):
            nets = frozenset(old.get(n, "no net") for n in (g.net, g.other))
            out.setdefault((nets, form.side(g.layer), g.need, g.part), []).append((g.gap, g.x, g.y))
        return out


def as_near(copper: board_copper.Copper, nets: frozenset[str], side: str, gap: float, at: tuple[float, float]) -> bool:
    """Return True if a place is on the edge of one of two nets and no farther than gap from the other."""
    if not nets <= copper.keys():   # copper without a net, which has another name here
        return False
    layer, spot = (pcbnew.F_Cu if side == "top" else pcbnew.B_Cu), pcbnew.VECTOR2I_MM(*at)
    far: list[float] = sorted(pcbnew.ToMM(math.sqrt(given(copper[net][layer]).SquaredDistance(spot, False)))
                              for net in nets)
    return far[0] <= NEAR and far[-1] <= gap + 2 * NEAR


def differences(case: Case, form: Form) -> list[str]:
    """Return where a board in a form measures otherwise than as it was.

    Places are compared too, but not where the nets have new names (a place is told on the copper of the net whose name
    comes second) nor for ways round the edge, which may cross it at several places at the same length. Of places
    equally near, any will do.
    """
    before, after, out = case.measured(Form()), case.measured(form), []
    copper = board_copper.copper_of(pcbnew.LoadBoard(str(case.pcb)))
    for key in before.keys() | after.keys():
        nets, side, need, part = key
        one, two = ([min(some.get(key, [(need, 0.0, 0.0)]))] for some in (before, after))
        what = f"{' / '.join(sorted(nets))}, {side}, {need:g} mm asked{', own pads of ' * bool(part)}{part}"
        if abs(one[0][0] - two[0][0]) > NEAR:
            out.append(f"{what}: {one[0][0]:.3f} mm, then {two[0][0]:.3f}")
            continue
        for gap, x, y in () if form.renamed or side == "round the edge" else before.get(key, ()):
            to = form.place(x, y)
            if gap < need - NEAR and not any(abs(g - gap) <= NEAR and (
                    math.dist(to, at) <= PLACE or as_near(copper, nets, side, gap, form.back(*at)))
                                             for g, *at in after.get(key, ())):
                out.append(f"{what}: {gap:.3f} mm at {x:.2f}, {y:.2f} not found again")
    return out


def drawn(seed: int, folder: Path) -> Case | None:
    """Return a board of test_random_gaps.py: cut-outs, and tracks of two nets close to each other."""
    made = plan(seed)
    if not all(made.nets):
        return None
    pcb = folder / "drawn.kicad_pcb"
    board_of(made).Save(str(pcb))
    need = random.Random(-seed - 1).uniform(3.0, 10.0)  # noqa: S311 (test boards)
    dru = f'(rule far (condition "A.NetName != B.NetName") (constraint creepage (min {need:.3f}mm)))'
    return Case(pcb, dru, kr.RuleBook({"Default": kr.NetClass("Default")}))


def with_parts(seed: int, folder: Path) -> Case:
    """Return a board of random_boards.py: parts, pads of every shape, cut-outs; its rules ask more than it keeps."""
    pcb = folder / "parts.kicad_pcb"
    random_boards.make(pcb, seed)
    board = pcbnew.LoadBoard(str(pcb))
    for zone in board.Zones():
        if not zone.GetIsRuleArea():
            board.Delete(zone)   # not filled: the check would refuse the board
    board.Save(str(pcb))
    return stricter(pcb)


def stricter(pcb: Path, more: float = MORE) -> Case:
    """Return a board file as a case, asked for more times the creepage of its own rules."""
    text = pcb.with_suffix(".kicad_dru").read_text(encoding="utf-8")
    dru = re.sub(r"(constraint creepage \(min )([\d.]+)", lambda m: f"{m[1]}{float(m[2]) * more:.3f}", text)
    return Case(pcb, dru, kr.load(pcb.with_suffix(".kicad_pro")))


def any_form(seed: int) -> Form:
    """Return a random form."""
    rng = random.Random(seed)  # noqa: S311 (test boards)
    return Form(rng.uniform(-60, 60), rng.uniform(-60, 60), rng.choice((0, 90, 180, 270, rng.uniform(0, 360))),
                rng.random() < 0.5, rng.random() < 0.5)


@pytest.mark.parametrize("form", FORMS)
def test_a_board_in_another_form_measures_the_same(form: Form, tmp_path: Path) -> None:
    """Each way a distance is measured on, each side, and pads as well as tracks: no figure depends on the form."""
    cases = [case for case in (drawn(3, tmp_path), with_parts(6, tmp_path)) if case]
    assert len(cases) == 2
    for case in cases:
        assert case.measured(Form())
        assert differences(case, form) == []


def test_a_difference_is_seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The comparison itself: a side or a place mixed up in one form does not pass."""
    case = with_parts(6, tmp_path)
    monkeypatch.setattr(Form, "side", lambda _self, where: where)
    assert differences(case, Form(over=True))
    monkeypatch.undo()
    monkeypatch.setattr(Form, "place", lambda _self, x, y: (x, y))
    assert differences(case, Form(turn=90))


def main(start: int, end: int, board: str = "") -> int:
    """Compare seeds start to end - 1, or a board file in that many forms; return 1 if one is bad."""
    bad = 0
    folder = board_files.OUT_DIR / "turned"
    folder.mkdir(parents=True, exist_ok=True)
    for seed in range(start, end):
        cases = ([stricter(Path(board), OWN_MORE)] if board
                 else [c for c in (drawn(seed, folder), with_parts(seed, folder)) if c])
        form, wrong, found = any_form(seed), [], 0
        for case in cases:
            try:
                found += sum(map(len, case.measured(Form()).values()))
                wrong += [f"{case.pcb.stem}: {d}" for d in differences(case, form)]
            except BoardError as e:
                found += str(e).startswith("the creepage rules fit no two nets") - 1
                wrong += [] if "fit no two nets" in str(e) else [str(e)]
        bad += bool(wrong)
        print(f"{seed}: {'BAD' if wrong else 'ok'}, {found} gaps, {form}", *wrong[:6], sep="\n    ", flush=True)
    print(f"{bad} of {end - start} boards bad")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2]), *sys.argv[3:]))
