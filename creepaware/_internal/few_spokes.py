"""Say why a pad of a filled pour has fewer thermal spokes than KiCad draws round one (needs pcbnew).

For each spoke that isn't there in full, this looks at the place where it would meet the pour. What stands nearest,
counted from the distance the rules keep the pour away from it, is the cause: copper of another net, a hole, the board's
edge, an area without pours, or the next pad of the same net with its own gap. Where nothing is near enough, the pour
itself ends there. It explains and judges nothing: thermal_spokes.py counts and turns, KiCad's DRC judges.
"""
from __future__ import annotations

import functools
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from creepaware._internal import kicad_rules as kr
from creepaware._internal import thermal_spokes as ts
from creepaware._internal.areas import Area
from creepaware._internal.board_copper import cut_area, item_of
from creepaware._internal.geometry import mm, nm
from creepaware._internal.kicad import board as kb
from creepaware._internal.own_pours import pours

ENDS = "the pour ends there"
NOT_DRAWN = "copper is there, but KiCad drew no whole spoke"
EDGE = "the board's edge or a cut-out"
NO_POUR = "an area without pours"
STEPS = 8   # halvings with which a distance is found: to a few hundredths of a mm, enough to tell which is nearest
NEAR = 5.0   # mm round a pad in which others of its net are looked at: more than two reliefs and a neck
SIDES = {kb.LAYERS[0]: "top", kb.LAYERS[1]: "bottom"}


@dataclass(frozen=True)
class Few:
    """A pad with fewer whole spokes than FULL on one side."""

    pad: str               # "U1.3"
    side: str              # "top" or "bottom"
    at: tuple[float, float]   # mm
    spokes: int
    why: tuple[str, ...]   # a cause for each spoke that is missing or cut

    def __str__(self) -> str:
        """Return it as a line of text."""
        causes = ", ".join(cause + (f" ({n} times)" if n > 1 else "") for cause, n in Counter(self.why).items())
        return f"{self.pad} {self.side}: {self.spokes} of {ts.FULL}; {causes}"

    def data(self) -> dict[str, Any]:
        """Return it for the JSON report."""
        return {"pad": self.pad, "side": self.side, "x_mm": round(self.at[0], 3), "y_mm": round(self.at[1], 3),
                "spokes": self.spokes, "why": list(self.why)}


@dataclass(frozen=True)
class _Thing:
    """Something a pour keeps away from: what to call it, its shape on a layer, and how far (mm) the pour stays off."""

    name: str
    shape: Area
    keep: float

    def short(self, spot: Area, most: float) -> float | None:
        """Return how far (mm) spot is from where the pour may begin, 0 or less inside; None: more than most."""
        reach = self.keep + most
        if not self.shape.may_meet(spot, nm(reach)) or not (near := spot.grown(nm(reach)).common(self.shape)):
            return None
        low, high = 0.0, reach
        for _ in range(STEPS):
            mid = (low + high) / 2
            low, high = (low, mid) if spot.grown(nm(mid)).common(near) else (mid, high)
        return high - self.keep


def few_spokes(board: Any, net: str, book: kr.RuleBook, slack: float) -> list[Few]:
    """Return the pads of net in a zone of it with fewer than FULL whole spokes, in the order of their names.

    board: filled. slack: mm the pour's edge may lie past the distance it keeps: its narrowest neck and the grid's step.
    A pad joined without relief lacks nothing.
    """
    around: dict[tuple[int, str], list[_Thing]] = {}
    out = []
    pads = [pad.id for pad in kb.pads(board) if pad.net == net]
    for _key, pad, layer, zones in ts.in_pour(board, net, pads):
        gaps = ts.missing(pad, layer, zones, book, kb.layer_name(board, layer))
        if not gaps:
            continue
        zone = zones[0]
        if (layer, zone.id) not in around:
            around[layer, zone.id] = list(_things(board, zone, layer, book))
        things = [*around[layer, zone.id], *_own_pads(board, pad, zone, layer, book, slack)]
        why = tuple(_cause(spot, [z.fill(layer) for z in zones], things, slack) for spot in gaps)
        x, y = pad.at
        out.append(Few(f"{pad.ref}.{pad.number}", SIDES[layer], (mm(x), mm(y)), ts.FULL - len(gaps), why))
    return sorted(out, key=lambda few: (few.pad, few.at, few.side))


def _cause(spot: Area, fills: Iterable[Area], things: Iterable[_Thing], slack: float) -> str:
    """Return what keeps the pour from where a spoke would meet it."""
    if sum(spot.common(fill).size for fill in fills) >= ts.WHOLE * spot.size:
        return NOT_DRAWN
    near = [(short, thing.name) for thing in things if (short := thing.short(spot, slack)) is not None]
    return min(near)[1] if near else ENDS


def _things(board: Any, zone: kb.Zone, layer: int, book: kr.RuleBook) -> Iterator[_Thing]:
    """Yield all that a zone keeps away from on a layer, but for the pads of its own net."""
    own, name = item_of(zone), kb.layer_name(board, layer)
    spacing = functools.cache(lambda item: book.spacing(own, item, name))   # a net has many tracks, all alike to a rule
    other = [thing for thing in (*kb.pads(board), *kb.tracks(board), *pours(board)) if thing.net != zone.net]
    for thing in other:
        item, what = item_of(thing), _name(thing)
        if thing.on(layer) and not (isinstance(thing, kb.Zone) and not thing.filled(layer)):
            shape = thing.fill(layer) if isinstance(thing, kb.Zone) else thing.copper(layer)
            yield _Thing(what, shape, spacing(item))
        if isinstance(thing, kb.Pad) and thing.has_hole:
            yield _Thing(f"the hole of {what}", thing.hole(), book.hole_gap(item, own, name))
    for drawn in kb.drawings(board):
        if drawn.on(layer) and drawn.visible and drawn.net != zone.net:
            yield _Thing("a text or drawing on the copper", drawn.covered(layer),
                         spacing(kr.Item(drawn.net, "Graphic", plated=False)))
    for area in kb.zones(board):
        if area.rule_area and area.on(layer) and area.forbids["no_pour"]:
            yield _Thing(NO_POUR, area.outline, 0.0)
    on_board = cut_area(board)
    yield _Thing(EDGE, on_board.grown(nm(1.0)).less(on_board), book.edge_gap(own, name))


def _own_pads(board: Any, pad: kb.Pad, zone: kb.Zone, layer: int, book: kr.RuleBook,
              slack: float) -> Iterator[_Thing]:
    """Yield the next pads of the zone's net: the pour keeps the gap of its thermal relief from them too."""
    box = pad.copper(layer, nm(NEAR + slack)).box
    for other in kb.pads(board):
        if other.net == pad.net and other.id != pad.id and other.on(layer) and other.near(box):
            yield _Thing(f"{_name(other)} of the same net", other.copper(layer),
                         ts.relief(other, zone, book, kb.layer_name(board, layer))[0])


def _name(thing: kb.Item) -> str:
    """Return what to call a pad, track, via or zone."""
    if isinstance(thing, kb.Pad):
        return f"pad {thing.ref}.{thing.number}" if thing.number else f"a hole or pad of {thing.ref}"
    kind = "via" if isinstance(thing, kb.Via) else "pour" if isinstance(thing, kb.Zone) else "track"
    return f"a {kind} of {thing.net}" if thing.net else f"a {kind} without a net"
