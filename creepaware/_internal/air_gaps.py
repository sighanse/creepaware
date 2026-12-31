"""Measure the way through the air between the copper of two nets (clearance), for gap_check.py (needs pcbnew).

On one side of the board that is the straight line, over any slot. To the other side it bends at the rims of the
board's edge or of an opening, and may cross the opening at a slant (surface.Surface.through_air). KiCad's DRC measures
the first kind only.

What is asked is what KiCad would ask (RuleBook.asked_clearance): the last rule that fits, else the net classes. Rules
may tell kinds of copper and parts apart, so copper is kept by what they see of it (kicad_rules.Item) and measured
together where they ask the same of all of it. The clearance set on a single pad, part or zone isn't looked at.

Small distances are left to KiCad's DRC, but not those between two filled zones: it compares them only where the boxes
round them overlap, so of two that lie side by side it says nothing. Air.pours() measures those.
"""
from __future__ import annotations

import collections
import functools
import itertools
import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Any

from creepaware._internal import board_copper as bc
from creepaware._internal import close_places, surface
from creepaware._internal import kicad_rules as kr

SAME = 0.05   # mm, two places of the same nets this near are one, met under two kinds of copper
Name = tuple[str, str]                # net as board_copper names it, and the part's reference where a rule names one
Key = tuple[Name, kr.Item | None]     # None: all the copper of that name
Asked = tuple[float, str]             # mm, and the rule or net class that asks it
Pieces = Iterable[tuple[str, kr.Item, int, Any]]   # see board_copper.pieces_of()
Only = Callable[[str, str], bool]
Places = dict[tuple[str, str, int | None], list["Place"]]   # by the two nets and the layer


@dataclass(frozen=True)
class Place:
    """Where two nets come too close. layer: KiCad's, None for a way to the other side; x, y in KiCad's nm."""

    net: str
    other: str
    layer: int | None
    need: float
    gap: float
    x: float
    y: float
    rule: str
    path: close_places.Path = ()


def _copper(pieces: Pieces, area: Any,
            book: kr.RuleBook) -> tuple[dict[Key, bc.Sides], dict[Name, list[kr.Item]]]:
    """Return copper by name and item, and by name alone; and the items of each name. area: board_copper.cut_area()."""
    named = functools.cache(book.names_part)
    out: dict[Key, bc.Sides] = collections.defaultdict(bc.both_sides)
    items: dict[Name, dict[kr.Item, None]] = collections.defaultdict(dict)
    for net, seen, layer, shape in pieces:
        item = seen if named(seen.ref) else replace(seen, ref="")
        name = net, item.ref
        items[name][item] = None
        for key in ((name, item), (name, None)):
            out[key][layer].Append(shape)
    for sides in out.values():
        for layer, shape in sides.items():
            shape.Simplify()
            sides[layer] = bc.trimmed(area, shape)
    return dict(out), {name: list(found) for name, found in items.items()}


def _pairs(book: kr.RuleBook, items: dict[Name, list[kr.Item]], least: float,
           only: Only | None = None) -> Iterator[tuple[Key, Key, list[Asked]]]:
    """Yield what copper to measure against what, with what is asked on each layer, where that is least (mm) or more.

    only: tells which two nets to look at; None: all.
    """
    known: dict[tuple[object, ...], list[Asked]] = {}   # nets no rule can tell apart share an answer
    layered = any(rule.layer is not None for rule in book.rules if rule.air)

    def sight(item: kr.Item) -> tuple[object, ...]:
        return book.alias(item.net), item.kind, item.ref, item.pad_type, item.hole
    seen = {item: sight(item) for found in items.values() for item in found}

    def asked(a: kr.Item, b: kr.Item) -> list[Asked]:
        key = seen[a], seen[b], a.net == b.net
        if key not in known:
            known[key] = [book.asked_clearance(a, b, layer) for layer in kr.COPPER_LAYERS[:1 + layered]]
            known[key] *= 2 - layered   # both layers alike
        return known[key]

    for one, two in itertools.combinations(sorted(items), 2):
        if one[0] == two[0] or (only and not only(one[0], two[0])):   # one net, in and out of a named part
            continue
        table = {(a, b): asked(a, b) for a, b in itertools.product(items[one], items[two])}
        first = next(iter(table.values()))
        if all(gaps == first for gaps in table.values()):
            table = {(None, None): first}   # type: ignore[dict-item]
        for (a, b), gaps in table.items():
            if max(mm for mm, _rule in gaps) >= least:
                yield (one, a), (two, b), gaps


def _keep(out: Places, new: Place) -> None:
    """Keep a place, or the worse of two that are one.

    Two faults may meet at one pad: another distance asked by another rule is another place.
    """
    import pcbnew
    found = out[new.net, new.other, new.layer]
    for k, old in enumerate(found):
        alike = old.rule == new.rule or abs(old.gap - new.gap) <= bc.ROUND
        if alike and math.dist((old.x, old.y), (new.x, new.y)) <= pcbnew.FromMM(SAME):
            found[k] = max(old, new, key=lambda p: p.need - p.gap)
            return
    found.append(new)


def side(layer: int) -> int:
    """Return a layer as the side of a way: 0 top, 1 bottom."""
    import pcbnew
    return int(layer != pcbnew.F_Cu)


class Air:
    """The copper of one board, to measure between it through the air."""

    def __init__(self, board: Any, book: kr.RuleBook, zones: bc.Zones | None = None) -> None:
        """Take a board and its rules. zones: see board_copper.copper_of()."""
        self.board, self.book, self.zones = board, book, zones
        self.area = bc.cut_area(board)

    @functools.cached_property
    def _all(self) -> tuple[dict[Key, bc.Sides], dict[Name, list[kr.Item]], Callable[..., list[Any]]]:
        """Return all copper, its items (see _copper), and what finds its close pieces."""
        copper, items = _copper(bc.pieces_of(self.board, self.zones), self.area, self.book)
        return copper, items, bc.close_pieces(copper)

    def asked(self, least: float, only: Only | None = None) -> set[tuple[str, str, float, str]]:
        """Return every (net, net, mm, rule): a clearance of least or more asked between copper of theirs, by what."""
        return {(a[0][0], b[0][0], mm, rule) for a, b, gaps in _pairs(self.book, self._all[1], least, only)
                for mm, rule in gaps if mm >= least}

    def pours(self, below: float) -> list[Place]:
        """Return where two filled zones on one layer have less clearance than asked, if that is less than below (mm).

        find() measures from there on. Two zones without a net are one net to KiCad, which may fill them side by side:
        left out.
        """
        import pcbnew
        zones = bc.zones_of(self.board) if self.zones is None else self.zones
        copper, items = _copper(bc.poured(zones), self.area, self.book)
        close = bc.close_pieces(copper)
        out: Places = collections.defaultdict(list)
        for a, b, gaps in _pairs(self.book, items, 2 * bc.ROUND):   # less can't be told from nothing
            if not (bc.in_rules(a[0][0]) or bc.in_rules(b[0][0])):
                continue
            for layer, (need, rule) in zip((pcbnew.F_Cu, pcbnew.B_Cu), gaps, strict=True):
                if 2 * bc.ROUND <= need < below:
                    for spot in close(a, b, layer, need - bc.ROUND):
                        for p, _pieces in close_places.apart(copper[a][layer], spot, need, need, side(layer)):
                            _keep(out, Place(a[0][0], b[0][0], layer, need, p.gap, p.at.x, p.at.y, rule, p.path))
        return [place for found in out.values() for place in found]

    def find(self, ground: surface.Surface, least: float, reach: Callable[[float], float] = float,
             only: Only | None = None) -> list[Place]:
        """Return every place with less clearance than asked. least (mm): what asks less is left to KiCad's DRC.

        reach: how near (mm) a place must be to be told, from what is asked; as it is, a place closer than asked.
        only: see _pairs().
        """
        import pcbnew
        layers = (pcbnew.F_Cu, pcbnew.B_Cu)
        copper, items, close = self._all
        todo = list(_pairs(self.book, items, least, only))
        most = max((reach(mm) for _a, _b, gaps in todo for mm, _rule in gaps), default=0.0)
        thick = pcbnew.ToMM(ground.thick)
        band = ground.near_wall(max(most - thick, bc.SLACK))
        out: Places = collections.defaultdict(list)

        @functools.cache
        def edge(key: Key, layer: int) -> Any:
            """Return copper near a wall: the rest can't matter for a way to the other side."""
            return bc.common(band, copper[key][layer])

        def tell(a: Key, b: Key, layer: int | None, asked: Asked, p: close_places.Found) -> None:
            """Keep one place."""
            _keep(out, Place(a[0][0], b[0][0], layer, asked[0], p.gap, p.at.x, p.at.y, asked[1], p.path))

        for a, b, gaps in todo:
            for layer, asked in zip(layers, gaps, strict=True):
                if asked[0] >= least:
                    below = reach(asked[0])
                    for spot in close(a, b, layer, below - bc.ROUND):
                        for p, _pieces in close_places.apart(copper[a][layer], spot, below, asked[0], side(layer)):
                            tell(a, b, layer, asked, p)
            asked = max(gaps, key=lambda x: x[0])
            below = reach(asked[0])
            for near, far in (layers, layers[::-1]) if below > thick else ():
                for spot in bc.spots(bc.meet(edge(a, near), edge(b, far), below)):
                    for p in close_places.through_air(ground, edge(a, near), spot, below, asked[0], side(near)):
                        tell(a, b, None, asked, p)
        return [place for found in out.values() for place in found]
