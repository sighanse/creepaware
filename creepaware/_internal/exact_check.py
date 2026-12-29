"""Check routes on exact distances between shapes, without a grid, against the same gaps the router keeps."""
from __future__ import annotations

from collections.abc import Iterable, Iterator

from creepaware._internal.board_model import (
    LAYERS,
    Board,
    Buckets,
    Obstacle,
    Route,
    Rules,
    air,
    apart,
    is_own,
    one_of_each,
    via_keep,
)
from creepaware._internal.geometry import Capsule, Circle, Shape, bbox, capsule_gap, core, distance
from creepaware._internal.slots import MOST_SIDES, Slots

EPS = 1e-6   # mm: a gap this little short is rounding, not a break


def long_way(slots: Slots, copper: Shape, other: Shape, need: float) -> bool:
    """Return True if slots make the way along the surface between two shapes at least need long."""
    (one, r1), (two, r2) = core(copper), core(other)
    most = need + r1 + r2 - EPS
    return (len(one) <= MOST_SIDES and len(two) <= MOST_SIDES and bool(slots.near(bbox(copper), need))
            and slots.way(one, two, most) >= most)


def track_break(rules: Rules, net: str, layer: int, track: Capsule, ob: Obstacle,
                board: Board) -> tuple[float, float] | None:
    """Return (gap, gap needed) in mm if a track of net on a layer is too close to ob, else None (exact).

    The way along the surface counts for the creepage part of the gap: round the board's slots. To copper on
    the other side both ways count, over the board's walls and through the air of its openings.
    """
    if is_own(net, ob):
        return None
    slots = board.slots
    if layer not in ob.layers:
        if not board.walls:
            return None
        along, clear = apart(rules, net, ob)
        ways = ((board.walls.way(ob.shape, track, along - EPS), along),
                (board.walls.way(ob.shape, track, clear - EPS, along), clear))
        short = [(way, need) for way, need in ways if way < need]
        return max(short, key=lambda s: s[1] - s[0], default=None)
    keep = rules.inflate(net, ob, "track")
    if keep <= 0:   # no restriction; a no-go area without a gap of its own has keep = half the width, need = 0
        return None
    half = rules.width(net) / 2   # copper to copper, as gap; the track itself may be a thin neck
    need, gap = keep - half, capsule_gap(track, ob.shape)
    if gap >= need - EPS or (slots and gap >= air(rules, net, ob, "track") - half - EPS
                              and long_way(slots, track, ob.shape, need)):
        return None
    return gap, need


def route_copper(route: Route, rules: Rules) -> list[Obstacle]:
    """Return a route's copper as obstacles for other nets: its tracks, then each via followed by its hole."""
    drill = rules.via(route.net)[1]
    return [*(Obstacle(route.net, frozenset({layer}), cap, "track") for layer, cap in route.tracks),
            *(ob for v in route.vias for ob in (
                Obstacle(route.net, frozenset(LAYERS), v, "via"),
                Obstacle(route.net, frozenset(LAYERS), Circle(v.x, v.y, drill / 2), "hole")))]


class Break(str):
    """A clearance break as text, with what a picture of it needs."""

    x: float
    y: float
    layer: int | None         # None: a via's, on both sides
    need: float
    nets: tuple[str, ...]

    @classmethod
    def of(cls, text: str, at: tuple[float, float], layer: int | None, need: float, nets: tuple[str, ...]) -> Break:
        """Return the break at a place (mm)."""
        out = cls(text)
        (out.x, out.y), out.layer, out.need, out.nets = at, layer, need, nets
        return out


def _nearest(cap: Capsule, ob: Obstacle) -> tuple[float, float]:
    """Return about where on its middle line a track comes closest to an obstacle."""
    along = ((cap.x1 + (cap.x2 - cap.x1) * k / 50, cap.y1 + (cap.y2 - cap.y1) * k / 50) for k in range(51))
    return min(along, key=lambda p: distance(ob.shape, *p))


def _track_breaks(board: Board, net: str, layer: int, cap: Capsule, rules: Rules,
                  near: Iterable[Obstacle]) -> Iterator[Break]:
    """Yield where a track comes too close to one of the obstacles near it."""
    for ob in near:
        if short := track_break(rules, net, layer, cap, ob, board):
            gap, need = short
            across = "" if layer in ob.layers else " on the other side, round the edge or through a cut-out"
            yield Break.of(f"{net} track ({cap.x1:.2f}, {cap.y1:.2f})-({cap.x2:.2f}, {cap.y2:.2f}) "
                           f"L{layer}: {gap:.3f} mm from {ob.kind} {ob.net or '-'} {ob.ref}{across}, needs {need:.3f}",
                           _nearest(cap, ob), layer, need, (net, ob.net))


def _via_breaks(board: Board, net: str, via: Circle, rules: Rules, near: Iterable[Obstacle]) -> Iterator[Break]:
    """Yield where a via comes too close to one of the obstacles near it, its own two not among them."""
    for ob in near:
        keep = 0.0 if is_own(net, ob) else rules.inflate(net, ob, "via")
        gap = distance(ob.shape, via.x, via.y)
        if (board.slots and gap < keep - EPS and gap >= (least := air(rules, net, ob, "via")) - EPS
                and long_way(board.slots, via, ob.shape, keep - via.r)):
            keep = least
        need = max(keep, via_keep(rules, net, ob))
        if need > 0 and gap < need - EPS:
            yield Break.of(f"{net} via ({via.x:.2f}, {via.y:.2f}): {gap:.3f} mm from {ob.kind} "
                           f"{ob.net or '-'} {ob.ref}, needs {need:.3f}", (via.x, via.y), None, need, (net, ob.net))


def check(board: Board, routes: Iterable[Route], rules: Rules) -> list[Break]:
    """Return the clearance breaks of routes against the fixed obstacles and each other (exact geometry).

    A net's own copper needs no gap, but its vias still keep via_keep() from its own pads and drills.
    """
    problems: list[Break] = []
    routes = list(routes)
    copper: list[Obstacle] = list(board.obstacles)
    itself: list[list[set[int]]] = []   # per route and via: the ids of the via's own two obstacles
    for r in routes:
        own = route_copper(r, rules)
        vias = own[len(r.tracks):]
        itself.append([{id(ring), id(hole)} for ring, hole in zip(vias[::2], vias[1::2], strict=True)])
        copper += own
    near = Buckets(copper, board.area)
    kinds = one_of_each(copper)
    for r, mine in zip(routes, itself, strict=True):
        # no obstacle further than the net's largest keep-out can break a rule, so only buckets that close are read
        reach = max((rules.inflate(r.net, ob, mover) for ob in kinds for mover in ("track", "via")
                     if not is_own(r.net, ob)), default=0.0)
        reach = max([reach, *(via_keep(rules, r.net, ob) for ob in kinds)])
        for layer, cap in r.tracks:
            problems += _track_breaks(board, r.net, layer, cap, rules, near.around(bbox(cap), reach))
        for v, ids in zip(r.vias, mine, strict=True):
            others = [ob for ob in near.around(bbox(v), reach) if id(ob) not in ids]
            problems += _via_breaks(board, r.net, v, rules, others)
    return problems
