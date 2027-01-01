"""Find how near two nets, or the nets of two net classes, really come: also where that is far enough.

gap_check.py only looks for places closer than the rules ask, and its answer is the verdict. This looks on beyond that
distance, step by step, until it meets the nearest place: slower, and only done when asked for.
"""
from __future__ import annotations

import collections
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from creepaware._internal import board_copper as bc
from creepaware._internal import close_places, gap_check, progress
from creepaware._internal.gap_check import CLEARANCE, CREEPAGE, LEAST, Gap, Ruler
from creepaware._internal.geometry import mm
from creepaware._internal.kicad import board as kb

FAR = 30.0               # mm, how far a single pair is looked for, or twice what is asked when that is more
FIRST = 1.0              # mm, the first look for a pair the rules ask less of
REACH = (1.1, 1.5, 2.0)  # times the distance asked: the steps in which the table looks beyond it


@dataclass(frozen=True)
class Nearest:
    """Where two nets come nearest in one way."""

    kind: str            # CREEPAGE or CLEARANCE
    need: float          # mm, what the rules ask there
    rule: str
    searched: float      # mm, looked for so far
    place: Gap | None    # None: nothing that near
    close: tuple[Gap, ...] = ()      # every place closer than asked
    accepted: tuple[Gap, ...] = ()   # between the own pads of a part whose rule accepts it
    several: bool = False            # less is asked of some of the copper

    def lines(self) -> list[str]:
        """Return it as text."""
        how = "along the surface" if self.kind == CREEPAGE else "through the air"
        most = "up to " if self.several else ""
        asked = f"{most}{self.need:g} mm required ({self.rule or 'no rule'})" if self.need else "no rule requires any"
        found = (f"{self.place.gap:.2f} mm, {self.place.layer} at ({self.place.x:.1f}, {self.place.y:.1f})"
                 if self.place else f"more than {self.searched:g} mm")
        apart = "; apart from the own pads below" if self.accepted else ""
        return [f"  {self.kind}, {how}: {found}; {asked}{apart}",
                *("  " + gap_check.line(g) for g in (*self.close, *self.accepted))]

    def data(self) -> dict[str, object]:
        """Return it for the JSON report."""
        return {"needed_mm": self.need, "needed_differs": self.several, "rule": self.rule or None,
                "searched_mm": self.searched, "nearest": gap_check.data(self.place) if self.place else None}


def _far_enough(g: Gap) -> Gap:
    """Return a place that passed the check, its gap no less than asked where only the measuring makes it so.

    A gap is given up to SLACK too small. One much smaller lies where the rules ask less, and stays as it is.
    """
    return replace(g, gap=g.need) if 0 < g.need - g.gap <= bc.SLACK + bc.ROUND else g


def _nearest(places: Iterable[Gap]) -> Gap | None:
    return min(places, key=lambda g: (g.gap, g.x, g.y), default=None)


def pair(ruler: Ruler, a: str, b: str) -> tuple[Nearest, Nearest]:
    """Return how near two nets come along the surface and through the air, to FAR at least."""
    return _surface(ruler, a, b), _air(ruler, a, b)


def _surface(ruler: Ruler, a: str, b: str) -> Nearest:
    need = gap_check.needed(ruler.book, a, b)
    rule = gap_check.rule_behind(ruler.book, a, b, need) if need else ""
    under = list(ruler.along(a, b, need, need, need)) if need >= gap_check.TINY else []
    accepted = tuple(g for g in under if g.part)
    close = (*(g for g in under if not g.part), *(g for g in ruler.own_gaps() if {g.net, g.other} == {a, b}))
    if close:
        return Nearest(CREEPAGE, need, rule, need, _nearest(close), close, accepted)
    far, below = max(FAR, 2 * need), max(FIRST, need)
    while True:
        progress.say(f"looking for the nearest place, {below:g} mm")
        found = _nearest(g for g in ruler.along(a, b, need, below, below) if not g.part)
        if found or below >= far:
            return Nearest(CREEPAGE, need, rule, below, found and _far_enough(found), (), accepted)
        below = min(2 * below, far)


def _air(ruler: Ruler, a: str, b: str) -> Nearest:
    def only(one: str, two: str) -> bool:
        return {one, two} == {a, b}
    asked = sorted({(mm, why) for _one, _two, mm, why in ruler.air.asked(0.0, only)}, reverse=True)
    need, rule = asked[0] if asked else (0.0, "")
    several = len({mm for mm, _why in asked}) > 1
    if close := tuple(ruler.through_air(gap_check.TINY, only=only)):
        return Nearest(CLEARANCE, need, rule, need, _nearest(close), close, several=several)
    far = max(FAR, 2 * need)
    found = _straight(ruler, a, b, far)
    return Nearest(CLEARANCE, need, rule, far, found and _far_enough(replace(found, need=need, rule=rule)),
                   several=several)


def _straight(ruler: Ruler, a: str, b: str, far: float) -> Gap | None:
    """Return the nearest place of two nets through the air, if nearer than far (mm), whatever the rules ask there.

    So the copper needn't be kept apart by kind: a pour is grown once for each, and that is slow.
    """
    places: list[tuple[float, int, int, float, float, close_places.Path]] = []
    for side, layer in enumerate(kb.LAYERS):
        (one, _), (two, net) = sorted(((ruler.copper[n][layer], n) for n in (a, b)),
                                      key=lambda pair: pair[0].corners)
        if bc.meet(one, two, far):
            gap, at = bc.distance(one, two, far)
            path = close_places.straight(one, two, at, side)
            places.append((gap, layer, layer, *at, path if net == b else path[::-1]))
    for top, low in ((a, b), (b, a)):
        best = min((p[0] for p in places), default=far)   # a way to the other side only counts when it is shorter
        one, two = ruler.copper[top][kb.TOP], ruler.copper[low][kb.BOTTOM]
        if best > ruler.thick and one and two and (way := ruler.ground.through_air(one, two, best)):
            x, y, _side = way.path[1]   # where it takes the rim
            places.append((way.mm, *kb.LAYERS, x, y, way.path if top == a else way.path[::-1]))
    if not places:
        return None
    gap, near, other, x, y, path = min(places)
    return Gap(a, b, gap_check.side_name(near, other), 0.0, gap, mm(x), mm(y), kind=CLEARANCE,
               path=gap_check.on_page(path))


@dataclass(frozen=True)
class Row:
    """The nearest place between the nets of two net classes, or between a part's own pads."""

    kind: str
    between: tuple[str, str]
    need: float
    rule: str
    pairs: int            # net pairs
    place: Gap | None     # None: nothing within REACH[-1] times need
    close: int = 0        # places closer than asked

    def data(self) -> dict[str, object]:
        """Return the row for the JSON report."""
        return {"kind": self.kind, "between": self.between, "needed_mm": self.need, "rule": self.rule or None,
                "net_pairs": self.pairs, "too_close": self.close,
                "nearest": gap_check.data(self.place) if self.place else None,
                "more_than_mm": None if self.place else self.need * REACH[-1]}


Group = tuple[tuple[str, str], float]   # the two net classes, and what is asked


@dataclass
class _Found:
    """What is known of a group of net pairs so far."""

    rule: str
    pairs: set[frozenset[str]]
    places: list[Gap]
    close: int = 0


def table(ruler: Ruler, gaps: Sequence[Gap]) -> list[Row]:
    """Return the nearest place per two net classes and distance asked, creepage first. gaps: what check() found."""
    return [*_along_rows(ruler, gaps), *_own_rows(ruler), *_air_rows(ruler, gaps)]


def _classes(ruler: Ruler, a: str, b: str) -> tuple[str, str]:
    """Return the net classes of two nets, sorted; copper without a net is called so."""
    one, two = sorted(gap_check.class_of(ruler.book, bc.in_rules(n)) if bc.in_rules(n) else "(no net)" for n in (a, b))
    return one, two


def _rows(kind: str, groups: dict[Group, _Found]) -> list[Row]:
    return [Row(kind, between, need, g.rule, len(g.pairs),
                (_nearest(g.places) if g.close else (n := _nearest(g.places)) and _far_enough(n)), g.close)
            for (between, need), g in sorted(groups.items(), key=lambda item: (-item[0][1], item[0][0]))]


def _take(groups: dict[Group, _Found], gaps: Iterable[Gap], ruler: Ruler, kind: str) -> None:
    """Put the places too close into their groups."""
    for g in gaps:
        if g.kind == kind and not g.part and (group := groups.get((_classes(ruler, g.net, g.other), g.need))):
            group.places.append(g)
            group.close += 1


def _along_rows(ruler: Ruler, gaps: Sequence[Gap]) -> list[Row]:
    todo: dict[Group, list[tuple[str, str]]] = collections.defaultdict(list)
    for a, b, need in gap_check.pairs(ruler.book, ruler.copper):
        todo[_classes(ruler, a, b), need].append((a, b))
    groups = {key: _Found(gap_check.rule_behind(ruler.book, *nets[0], key[1]), set(map(frozenset, nets)), [])
              for key, nets in todo.items()}
    own = [g for g in gaps if not g.rule.startswith("own pads of ")]
    _take(groups, own, ruler, CREEPAGE)
    for k, ((between, need), group) in enumerate(groups.items(), 1):
        progress.say(f"nearest places along the surface: {k} of {len(groups)} pairs of net classes")
        for reach in REACH:
            if group.places:
                break
            below = need * reach
            group.places += [g for a, b in todo[between, need] for g in ruler.along(a, b, need, below, below)
                             if not g.part]
    return _rows(CREEPAGE, groups)


def _own_rows(ruler: Ruler) -> list[Row]:
    """Return a row for each part with a stricter rule of its own."""
    close = collections.Counter(g.rule for g in ruler.own_gaps())
    near = collections.defaultdict(list)
    for g in ruler.own_gaps(REACH[-1]):
        near[g.rule].append(g)
    needs: dict[str, list[float]] = collections.defaultdict(list)
    for ref, _a, _b, need in ruler.strict:
        needs[f"own pads of {ref}"].append(need)
    out = []
    for name, asked in needs.items():
        place = _nearest(near[name])
        out.append(Row(CREEPAGE, (name, name), asked[0], name, len(asked),
                       place if close[name] or not place else _far_enough(place), close[name]))
    return out


def _air_rows(ruler: Ruler, gaps: Sequence[Gap]) -> list[Row]:
    groups: dict[Group, _Found] = {}
    for a, b, need, rule in sorted(ruler.air.asked(LEAST)):
        group = groups.setdefault((_classes(ruler, a, b), need), _Found(rule, set(), []))
        group.pairs.add(frozenset((a, b)))
    _take(groups, gaps, ruler, CLEARANCE)
    for reach in REACH:
        left = {key: g for key, g in groups.items() if not g.places}
        if not left:
            break
        progress.say(f"nearest places through the air: {len(left)} pairs of net classes left")
        wanted = {nets for g in left.values() for nets in g.pairs}
        found = ruler.through_air(LEAST, lambda asked, reach=reach: asked * reach,   # type: ignore[misc]
                                  lambda a, b, wanted=wanted: frozenset((a, b)) in wanted)   # type: ignore[misc]
        for g in found:
            if open_group := left.get((_classes(ruler, g.net, g.other), g.need)):   # else found in an earlier step
                open_group.places.append(g)
    return _rows(CLEARANCE, groups)
