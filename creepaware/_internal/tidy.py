"""Tidy a finished routing: fewer vias, bends and detours, with every distance kept.

Two steps (Tidy). settle() routes each net once more: the prices and the nets that forced it into a detour may be gone
by now. straighten() then works off the grid: it replaces parts of a line by shorter ones with fewer bends, and the
odd-angled last bits into pads by lines at 45 degrees. A change is kept only where the exact check finds nothing.
"""
from __future__ import annotations

import math
import operator
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace
from itertools import pairwise

from creepaware._internal import progress
from creepaware._internal.board_model import ROUTE_KINDS, Buckets, Obstacle, Route, is_own, one_of_each
from creepaware._internal.exact_check import check, route_copper, track_break
from creepaware._internal.geometry import Box, Capsule, Circle, Pt, bbox, capsule_gap, distance, seg_point
from creepaware._internal.sigroute import Router

ROUNDS = 3        # over all nets, at most: what one net gives up, another may use
SPAN = 16         # corners one change may take out at most; a longer way is tidied in parts
ODD = 1.0         # mm of track a piece that isn't at a multiple of 45 degrees counts extra
STEP = math.pi / 4
TRIES = 8         # changes that did harm taken back one by one, at most; then everything after the first
SAME = 1e-6       # mm: points this close are one
LEAST = 1e-3      # mm a change must save: less is rounding
SHARES = (0.25, 0.5, 0.75)   # of the way, where the middle piece of a line of three may lie

Line = tuple[Pt, ...]


def _heading(a: Pt, b: Pt) -> float:
    """Return the direction from a to b in steps of 45 degrees, 0 up to 8."""
    return math.atan2(b[1] - a[1], b[0] - a[0]) / STEP % 8


def _turn(one: float, two: float) -> float:
    """Return how far two directions are apart, in steps of 45 degrees, 0 to 4."""
    apart = abs(one - two) % 8
    return min(apart, 8 - apart)


def _is_odd(heading: float) -> bool:
    """Return whether a direction is no multiple of 45 degrees."""
    return abs(heading - round(heading)) > 1e-4


def cost(line: Line, turn_cost: float) -> float:
    """Return what a line costs: its length (mm), its bends and its pieces at odd angles."""
    ways = [_heading(a, b) for a, b in pairwise(line)]
    return (sum(math.dist(a, b) for a, b in pairwise(line)) + turn_cost * sum(_turn(a, b) for a, b in pairwise(ways))
            + ODD * sum(map(_is_odd, ways)))


def shapes(a: Pt, b: Pt) -> Iterator[Line]:
    """Yield the lines from a to b in up to three pieces at multiples of 45 degrees, none longer than it must be."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    slant = min(abs(dx), abs(dy))
    diagonal = math.copysign(slant, dx), math.copysign(slant, dy)
    straight = dx - diagonal[0], dy - diagonal[1]
    if slant < SAME or math.hypot(*straight) < SAME:
        yield a, b
        return
    for first, second in ((straight, diagonal), (diagonal, straight)):
        yield a, (a[0] + first[0], a[1] + first[1]), b
        for share in SHARES:   # part of the first, all of the second, the rest of the first
            at = a[0] + first[0] * share, a[1] + first[1] * share
            yield a, at, (at[0] + second[0], at[1] + second[1]), b


def _key(at: Pt) -> tuple[int, int]:
    """Return a point as whole steps of SAME, to tell which ends meet."""
    return round(at[0] / SAME), round(at[1] / SAME)


def _split(tracks: Iterable[tuple[int, Capsule]], marks: Sequence[Pt]) -> list[tuple[int, Capsule]]:
    """Return tracks cut where another one of their layer ends on them, and at the points marks; each piece once."""
    tracks = list(tracks)
    out: dict[object, tuple[int, Capsule]] = {}
    for layer, c in tracks:
        a, b = (c.x1, c.y1), (c.x2, c.y2)
        ends = [p for other, d in tracks if other == layer for p in ((d.x1, d.y1), (d.x2, d.y2))]
        at = {_key(p): p for p in (a, *(p for p in (*ends, *marks) if seg_point(*p, *a, *b) < SAME), b)}
        for p, q in pairwise(sorted(at.values(), key=lambda p: math.dist(p, a))):
            out.setdefault((layer, frozenset((_key(p), _key(q))), c.r), (layer, Capsule(*p, *q, c.r)))
    return list(out.values())


class _Ground:
    """What is on the board: its own obstacles and the copper of every route, filed by where it lies."""

    def __init__(self, router: Router) -> None:
        """File the board's own obstacles; routes are filed when they are first asked for."""
        self.router, self.fixed = router, Buckets(router.board.obstacles, router.board.area)
        self.farthest: dict[str, float] = {}   # see reach
        self.filed: dict[str, tuple[Route, Box, Buckets]] = {}   # net -> its route, the box round it, its copper

    def routes(self) -> list[tuple[Box, Buckets]]:
        """Return the copper of each route on the board and the box round it; only changed routes are filed anew."""
        out = []
        for net, route in self.router.routes.items():
            if net not in self.filed or self.filed[net][0] is not route:
                near = Buckets(route_copper(route, self.router.rules), self.router.board.area)
                xs, ys, xe, ye = zip(*near.boxes, strict=True) if near.boxes else ((0.0,),) * 4
                self.filed[net] = route, (min(xs), min(ys), max(xe), max(ye)), near
            if route.tracks or route.vias:
                out.append(self.filed[net][1:])
        return out

    def reach(self, net: str) -> float:
        """Return the largest distance (mm) the middle of net's tracks keeps from anything, a route of any net too."""
        if net not in self.farthest:
            board, rules = self.router.board, self.router.rules
            routes = [Obstacle(other, frozenset({0}), Circle(0.0, 0.0, rules.via(other)[1] / 2), kind)
                      for other in {p.net for p in board.pads} for kind in ROUTE_KINDS]
            self.farthest[net] = max((rules.inflate(net, ob, "track") for ob in one_of_each([*board.obstacles, *routes])
                                      if not is_own(net, ob)), default=0.0)
        return self.farthest[net]

    def round(self, route: Route) -> tuple[Route, ...]:
        """Return the routes on the board that lie near enough to another one, which is off it, to matter to it."""
        self.routes()
        ends = [p for _layer, c in route.tracks for p in ((c.x1, c.y1, c.r), (c.x2, c.y2, c.r))]
        far = self.reach(route.net) + max(r for _x, _y, r in ends)
        x0, y0 = (min(p[k] for p in ends) - far for k in (0, 1))
        x1, y1 = (max(p[k] for p in ends) + far for k in (0, 1))
        return tuple(self.filed[net][0] for net in self.router.routes
                     if (a := self.filed[net][1])[0] <= x1 and x0 <= a[2] and a[1] <= y1 and y0 <= a[3])


class _Net:
    """One net's tracks as lines between the places that must stay, and what those lines keep off."""

    def __init__(self, router: Router, route: Route, ground: _Ground) -> None:
        """Prepare to tidy route, which is off the board."""
        self.router, self.route, self.net = router, route, route.net
        self.fixed, self.others = ground.fixed, ground.routes()
        self.reach = ground.reach(self.net)
        pads = [router.board.pads[i] for i in router.pads_of.get(self.net, [])]
        self.stay = [*((v.x, v.y) for v in route.vias), *((p.x, p.y) for p in pads)]
        self.tracks = _split(route.tracks, self.stay)
        self.own = [ob for ob in ground.fixed.obs if is_own(self.net, ob)]

    def lines(self) -> list[tuple[int, float, Line]]:
        """Return the tracks as lines (layer, half width, corners) from one place that must stay to the next.

        Such a place is a via, the middle of a pad, a fork, an open end, and where the width changes.
        """
        at: dict[tuple[int, tuple[int, int]], list[int]] = defaultdict(list)
        ends = []
        for k, (layer, c) in enumerate(self.tracks):
            ends.append(((layer, _key((c.x1, c.y1))), (layer, _key((c.x2, c.y2)))))
            for end in ends[-1]:
                at[end].append(k)
        stay = {_key(p) for p in self.stay}
        stops = {end for end, ks in at.items()
                 if len(ks) != 2 or end[1] in stay or self.tracks[ks[0]][1].r != self.tracks[ks[1]][1].r}
        out, done = [], set()
        for stop in sorted(stops):
            for first in at[stop]:
                if first in done:
                    continue
                line: list[Pt] = []
                here, k = stop, first
                while True:
                    done.add(k)
                    c = self.tracks[k][1]
                    way = [(c.x1, c.y1), (c.x2, c.y2)]
                    if ends[k][0] != here:
                        way.reverse()
                    line += way if not line else way[1:]
                    here = ends[k][1] if ends[k][0] == here else ends[k][0]
                    if here in stops:
                        break
                    k = next(j for j in at[here] if j != k)
                out.append((stop[0], self.tracks[first][1].r, tuple(line)))
        # a ring without any such place stays as it is
        out += [(layer, c.r, ((c.x1, c.y1), (c.x2, c.y2))) for k, (layer, c) in enumerate(self.tracks) if k not in done]
        return out

    def copper(self, lines: Iterable[tuple[int, float, Line]]) -> list[Obstacle]:
        """Return the net's own copper: what the board has of it, its vias, and the lines given."""
        vias = replace(self.route, tracks=[])
        return [*self.own, *route_copper(vias, self.router.rules),
                *(Obstacle(self.net, frozenset({layer}), Capsule(*a, *b, r), "track")
                  for layer, r, line in lines for a, b in pairwise(line))]

    def around(self, layer: int, box: Box) -> list[tuple[Box, Obstacle]]:
        """Return what may come too close to a track on a layer inside box, each with the box a track must touch to."""
        x0, y0, x1, y1 = box
        out, reach, walls = [], self.reach, self.router.board.walls
        for (a0, b0, a1, b1), near in [(box, self.fixed), *self.others]:
            if a0 - reach > x1 or x0 > a1 + reach or b0 - reach > y1 or y0 > b1 + reach:
                continue
            for ob in near.around(box, reach):
                if is_own(self.net, ob) or not (walls or layer in ob.layers):
                    continue
                keep = self.router.rules.inflate(self.net, ob, "track") if layer in ob.layers else reach
                c0, d0, c1, d1 = bbox(ob.shape)
                out.append(((c0 - keep, d0 - keep, c1 + keep, d1 + keep), ob))
        return out

    def forks(self, lines: Iterable[tuple[int, float, Line]], layer: int, at: Pt) -> list[float]:
        """Return the directions in which the lines given leave a fork; none at a via or in the middle of a pad."""
        here = _key(at)
        if here in {_key(p) for p in self.stay}:
            return []
        return [_heading(*way) for other, _half, line in lines if other == layer
                for way in (line[:2], line[:-3:-1]) if _key(way[0]) == here]

    def tidied(self) -> list[tuple[int, Capsule]] | None:
        """Return the net's tracks, tidied; None where nothing changes."""
        before = self.lines()
        lines = list(before)
        for k, (layer, r, line) in enumerate(lines):
            rest = lines[:k] + lines[k + 1:]
            own = [ob for ob in self.copper(rest) if layer in ob.layers]
            forks = {end: self.forks(rest, layer, end) for end in (line[0], line[-1])}
            lines[k] = layer, r, _Line(self, layer, r, own, forks).tidied(line)
        if lines == before:
            return None
        return [(layer, Capsule(*a, *b, r)) for layer, r, line in lines for a, b in pairwise(line)]


class _Line:
    """Tidies one line between two places that must stay."""

    def __init__(self, net: _Net, layer: int, half: float, own: list[Obstacle], forks: dict[Pt, list[float]]) -> None:
        """Prepare for a line of this half width; own: the net's other copper on its layer.

        forks: the directions in which other lines leave its two ends.
        """
        self.net, self.layer, self.half, self.own, self.forks = net, layer, half, own, forks
        self.turn_cost = net.router.settings.turn_cost
        self.near: list[tuple[Box, Obstacle]] = []
        self.known: dict[tuple[Pt, Pt], bool] = {}
        self.priced: dict[tuple[Pt, Pt], float] = {}

    def touches(self, a: Pt, b: Pt, own: Iterable[tuple[Box, Obstacle]]) -> bool:
        """Return whether a piece from a to b touches any of the net's own copper given, each with its bbox."""
        piece = Capsule(*a, *b, self.half)
        x0, y0, x1, y1 = bbox(piece)
        return any(capsule_gap(piece, ob.shape) <= 0 for (a0, b0, a1, b1), ob in own
                   if a0 <= x1 and x0 <= a1 and b0 <= y1 and y0 <= b1)

    def tidied(self, line: Line) -> Line:
        """Return the line tidied; a piece that touches other copper of the net than its ends do stays where it is.

        It may be all that joins that copper, such as a pad the line runs over.
        """
        apart = [(bbox(ob.shape), ob) for ob in self.own
                 if all(distance(ob.shape, *end) > 0 for end in (line[0], line[-1]))]
        # a change stays between the corners it joins, so inside the box round the line
        xs, ys = zip(*line, strict=True)
        self.near = self.net.around(self.layer, (min(xs) - self.half, min(ys) - self.half,
                                                 max(xs) + self.half, max(ys) + self.half))
        out, free = [line[0]], [line[0]]
        for a, b in pairwise(line):
            if self.touches(a, b, apart):
                out += [*self._shorter(tuple(free), apart)[1:], b]
                free = [b]
            else:
                free.append(b)
        return tuple(out + list(self._shorter(tuple(free), apart)[1:]))

    def _shorter(self, line: Line, apart: list[tuple[Box, Obstacle]]) -> Line:
        """Return a line with the same ends, changed as long as a change that saves something fits."""
        while better := next((new for _gain, new, pieces in self._changes(line)
                              if all(self._fits(a, b, apart) for a, b in pairwise(pieces))), None):
            line = better
        return line

    def _cost(self, line: Line) -> float:
        """Return what a line costs, with the bends it makes with the lines it meets at its ends."""
        bends = [min(4 - _turn(way, _heading(end, to)) for way in ways)
                 for end, to in ((line[0], line[1]), (line[-1], line[-2])) if (ways := self.forks.get(end))]
        return (cost(line, self.turn_cost) + self.turn_cost * sum(bends)
                + sum(self._beside(a, b) for a, b in pairwise(line)))

    def _beside(self, a: Pt, b: Pt) -> float:
        """Return what a piece costs more for running beside the board's edge."""
        if not self.net.router.settings.edge_room:
            return 0.0
        if (a, b) not in self.priced:
            self.priced[a, b] = self.net.router.edge_price(self.net.net, a, b)
        return self.priced[a, b]

    def _changes(self, line: Line) -> list[tuple[float, Line, Line]]:
        """Return what could replace a part of line and saves something, the most first: (gain, new line, new part)."""
        out = []
        for i in range(len(line) - 1):
            for j in range(i + 1, min(i + SPAN, len(line) - 1) + 1):
                before, after = line[max(i - 1, 0):i], line[j + 1:j + 2]   # the bends at both ends count too
                now = self._cost((*before, *line[i:j + 1], *after))
                for part in shapes(line[i], line[j]):
                    gain = now - self._cost((*before, *part, *after))
                    if gain > LEAST:
                        out.append((gain, (*line[:i], *part, *line[j + 1:]), part))
        return sorted(out, key=lambda change: -change[0])

    def _fits(self, a: Pt, b: Pt, apart: list[tuple[Box, Obstacle]]) -> bool:
        """Return whether a new piece keeps every distance and touches no more of its own net than the old ones."""
        if (a, b) not in self.known:
            self.known[a, b] = not self.touches(a, b, apart) and self._clear(Capsule(*a, *b, self.half))
        return self.known[a, b]

    def _clear(self, piece: Capsule) -> bool:
        """Return whether a piece of track keeps every distance (exact)."""
        x0, y0, x1, y1 = bbox(piece)
        for k, ((a0, b0, a1, b1), ob) in enumerate(self.near):
            if (a0 <= x1 and x0 <= a1 and b0 <= y1 and y0 <= b1
                    and track_break(self.net.router.rules, self.net.net, self.layer, piece, ob, self.net.router.board)):
                self.near.insert(0, self.near.pop(k))   # the next piece often comes too close to the same
                return False
        return True


def _route_cost(router: Router, route: Route) -> float:
    """Return what a route costs: its tracks by layer, bends and vias, at the prices of the search."""
    use = router.settings
    at: dict[tuple[int, tuple[int, int]], list[float]] = defaultdict(list)
    total = use.via_cost * len(route.vias)
    for layer, c in route.tracks:
        a, b = (c.x1, c.y1), (c.x2, c.y2)
        total += math.dist(a, b) * use.layer_cost[layer] + router.edge_price(route.net, a, b)
        at[layer, _key(a)].append(_heading(a, b))
        at[layer, _key(b)].append(_heading(b, a))
    return total + use.turn_cost * sum(4 - _turn(*ways) for ways in at.values() if len(ways) == 2)


def _cells(router: Router, tracks: Iterable[tuple[int, Capsule]]) -> list[tuple[int, int]]:
    """Return the cells tracks run over, (layer, cell), as Route.path has them: a search may start there."""
    grid = router.grid
    out: dict[tuple[int, int], None] = {}
    for layer, c in tracks:
        n = math.ceil(math.hypot(c.x2 - c.x1, c.y2 - c.y1) / grid.cell) or 1
        out.update({(layer, grid.nearest(c.x1 + (c.x2 - c.x1) * k / n, c.y1 + (c.y2 - c.y1) * k / n)): None
                    for k in range(n + 1)})
    return list(out)


class Tidy:
    """Tidies a router's finished run, and takes back what does harm beyond the distances."""

    def __init__(self, router: Router, nets: Iterable[str]) -> None:
        """Prepare to tidy the routes of nets, those with the most tracks last."""
        self.router = router
        self.queue = sorted((n for n in nets if n in router.routes), key=lambda n: (len(router.routes[n].tracks), n))
        self.done: list[tuple[Route, Route]] = []   # every change so far, before and after
        self.ground = _Ground(router)
        # net -> its route, those near it, and what straighten() made of it
        self.known: dict[str, tuple[Route, tuple[Route, ...], Route | None]] = {}

    def run(self, holds: Callable[[], bool]) -> None:
        """Tidy the nets (see the module docstring) as long as holds() is true of the board.

        Where it isn't at the end, the first change that did the harm is looked for and taken back; the later ones
        are made again without it.
        """
        self._steps()
        for k in range(TRIES):
            if holds():
                return
            changes, good, bad = list(self.done), 0, len(self.done)   # so many changes do no harm, so many do
            while bad - good > 1:
                middle = (good + bad) // 2
                self._go_to(changes, middle)
                good, bad = (middle, bad) if holds() else (good, middle)
            self._go_to(changes, good)
            self.router.log(f"tidying: {changes[good][0].net} keeps the route it had")
            if k < TRIES - 1:   # else it ends here, where no harm was done yet
                self._without_first(changes[good:])

    def _without_first(self, changes: list[tuple[Route, Route]]) -> None:
        """Make changes again but the first, as far as they keep their distance from what is now another way.

        All other nets are as they were when a change was made, so only the nets that differ need the exact check.
        """
        router, other = self.router, {changes[0][0].net}
        bare = replace(router.board, obstacles=[])
        for old, new in changes[1:]:
            if old.net in other:
                continue
            if check(bare, [new, *(router.routes[net] for net in other)], router.rules):
                other.add(old.net)
                continue
            router.commit(new)
            self.done.append((old, new))

    def _go_to(self, changes: list[tuple[Route, Route]], count: int) -> None:
        """Bring the board to where it was after so many of the changes, one at a time: each state was checked."""
        while len(self.done) > count:
            self.router.commit(self.done.pop()[0])
        for change in changes[len(self.done):count]:
            self.router.commit(change[1])
            self.done.append(change)

    def _steps(self) -> None:
        """Take both steps, each until no net gets better."""
        for step in (self.settle, self.straighten):
            for k in range(ROUNDS):
                before = len(self.done)
                for n, net in enumerate(self.queue, 1):
                    progress.say(f"tidying: {step.__name__}, round {k + 1}, net {n} of {len(self.queue)}")
                    old = self.router.routes[net]
                    self.router.take_off(net)
                    new = step(old)
                    self.router.commit(new or old)
                    if new:
                        self.done.append((old, new))
                self.router.log(f"tidying, {step.__name__} {k + 1}: {len(self.done) - before} nets better")
                if len(self.done) == before:
                    break

    def settle(self, old: Route) -> Route | None:
        """Return another route for a net that is off the board: with fewer open pads, or as many and cheaper."""
        new, _ = self.router.route_net(old.net)
        gain = (len(new.open), _route_cost(self.router, new) + LEAST) < (len(old.open), _route_cost(self.router, old))
        return new if gain else None

    def straighten(self, old: Route) -> Route | None:
        """Return the route of a net that is off the board with its lines straightened; None where nothing changes."""
        if not old.tracks:
            return None
        near = self.ground.round(old)
        if old.net in self.known:
            before, others, new = self.known[old.net]
            if before is old and len(near) == len(others) and all(map(operator.is_, near, others)):
                return new
        tracks = _Net(self.router, old, self.ground).tidied()
        new = replace(old, tracks=tracks, cells={}, path=_cells(self.router, tracks)) if tracks else None
        self.known[old.net] = old, near, new
        return new
