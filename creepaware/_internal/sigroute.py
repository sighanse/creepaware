"""Grid signal router: route nets as tracks on two copper layers, keeping a per-pair copper gap.

Standard library only, and nothing here or in the modules below knows KiCad: board_reader.py and
board_files.py read and write its boards, and route_signals.py is the command.

How it works (ideas from KiCadRoutingTools' design notes, rewritten for plain Python):
  - Grid (grid.py, blocked_cells.py): square cells of Settings.cell mm on each layer, each with who blocks it.
    Obstacles are grown by gap + half track width (or via radius) plus half a cell diagonal, so a track drawn straight
    between two free cell centres keeps the gap everywhere on its length (quantisation rounds up, never down).
  - Slots and the other side (close_cells.py): the way along the surface goes round slots (slots.py), and over the
    board's edge or through a cut-out to copper on the other side (walls.py); the cells too close by that way are
    blocked too.
  - Search (path_search.py): A* over (layer, cell). It and the other hot loops run in C where a C compiler is at hand
    (sigsearch.py, sigsearch.c), some 25 times faster on a full board. The Python loops give the same routes and are
    the reference the C code is tested against.
  - Tight pins (tight_pins.py): a pin the grid sees walled in gets a short straight track to a free cell outside.
  - Multi-pad nets grow a tree: start at one pad, then repeatedly route from the whole tree to the nearest pad
    not yet connected.
  - Rip-up and reroute: when a net fails, it is searched again with other nets' tracks made costly instead of
    blocking; the nets that path crosses are ripped (at most Settings.rip_max, each net at most rips_per_net times), the
    failed net routed, and the ripped ones queued again. The change is kept only if it connects more pads.
  - Sealed pads: before a search, a flood fill proves a walled-in pad unreachable cheaply; a net whose
    central pad is walled in starts from the next pad (start_tries).
  - Negotiated congestion (Router.negotiate, after PathFinder): every net routes with other nets' copper priced,
    not blocking; the price rises each round and cells fought over keep a history cost, until no net crosses
    another; what still conflicts is then routed under the strict rules.
  - Router.plane_islands: how far a pour of a net (every cell its track fits, layers stitched) joins its pads.
  - The result is checked on exact distances, without the grid (exact_check.py); KiCad's DRC is the final judge.
"""
from __future__ import annotations

import math
import random
from array import array
from collections.abc import Callable, Iterable
from itertools import pairwise

from creepaware._internal import progress, sigsearch
from creepaware._internal.board_model import LAYERS, Board, Route, Rules
from creepaware._internal.geometry import Capsule, distance
from creepaware._internal.grid import Fill
from creepaware._internal.path_copper import PathCopper
from creepaware._internal.path_search import Search
from creepaware._internal.router_settings import DEFAULTS, Settings
from creepaware._internal.tight_pins import escape

# other orders (stretch()): a net's span counts up to 2 to this power more or less. No strength is best on every board
MIXES = (0.5, 1.0, 2.0)


def stretch(net: str, order: int) -> float:
    """Return the factor on a net's span in one of the other orders (Settings.order): 1 in order 0, else by chance.

    The same for the same net and order. How far it may go changes from one order to the next (MIXES).
    """
    if not order:
        return 1.0
    most = MIXES[(order - 1) % len(MIXES)]
    return float(2 ** random.Random(f"{order} {net}").uniform(-most, most))  # noqa: S311 (a tie-break, not crypto)


class Router(PathCopper):
    """Route nets on a Board with Rules (see the module docstring)."""

    def __init__(self, board: Board, rules: Rules, settings: Settings = DEFAULTS,
                 log: Callable[[str], None] | None = None) -> None:
        """Prepare to route on board; log receives one-line progress messages."""
        super().__init__(board, rules, settings, log)
        self.rips: dict[str, int] = {}   # net -> times it was ripped up
        self.prices: tuple[str, dict[str, list[array[float]]]] = "", {}   # for explain.py: a net's, per mover

    def search(self, net: str, sources: dict[int, set[int]], target: int, soft: bool = False,
               pres: float | None = None) -> list[tuple[int, int]] | None:
        """Return the cheapest path [(layer, cell), ...] from any source cell into the target pad, or None.

        soft: other routes' copper costs soft_cost instead of blocking (the rip-up probe).
        """
        goal = self.ends(target, net)
        if not soft and pres is None:   # a track may not start where another net's copper is too close
            sources = {layer: self._unshared(net, layer, cells) for layer, cells in sources.items()}
        if not goal or not any(sources.values()):
            return None
        if self.fast is None:
            return Search(self, net, goal, soft, pres).run(sources)
        return self._fast_search(self.fast, net, sources, goal, soft, pres)

    def _fast_search(self, fast: sigsearch.Searcher, net: str, sources: dict[int, set[int]],
                     goal: dict[int, list[int]], soft: bool, pres: float | None) -> list[tuple[int, int]] | None:
        """Return what Search(...).run(sources) returns, found by the C search."""
        prof, n = self.profile(net), self.grid.n
        cells = sigsearch.Cells(prof.fixed, prof.vfixed, prof.occ, prof.vocc, prof.hist, prof.vhist, self.dear(net))
        ends = ([layer * n + c for layer, cs in sources.items() for c in cs],
                [layer * n + c for layer, cs in goal.items() for c in cs])
        own = self.routes.get(net) if pres is None else None   # its own copper blocks a net only in negotiation
        if own:
            self._occupy(prof, own, -1)
        try:
            path = fast.run(cells, self.net_id[net], ends, self.change_cells(net, soft or pres is not None),
                            self.settings.soft_cost if soft else None, pres)
        finally:
            if own:
                self._occupy(prof, own, 1)
        return None if path is None else [divmod(state, n) for state in path]

    def route_net(self, net: str, soft: bool = False, pres: float | None = None) -> tuple[Route, set[str]]:
        """Route one net as a tree over its pads.

        Return the route (open pads listed) and, when soft, the routed nets its paths would cross. pres: route
        in negotiation (see negotiate()). The tree starts at the most central pad; if that pad joins nothing (it
        is walled in), the next ones are tried (settings.start_tries), so one sealed pad doesn't leave the rest open.
        Pads joined by copper already on the board need nothing more.
        """
        pads = list(self.pads_of.get(net, []))
        if len(pads) < 2 or self.whole(net):
            return Route(net, joined=set(pads) if len(pads) > 1 else set()), set()
        cx = sum(self.board.pads[i].x for i in pads) / len(pads)
        cy = sum(self.board.pads[i].y for i in pads) / len(pads)
        pads.sort(key=lambda i: math.hypot(self.board.pads[i].x - cx, self.board.pads[i].y - cy))
        first = self._grow(net, pads[0], pads[1:], soft, pres)
        if first[0].path or len(pads) < 3:   # two pads: starting from the other end proves nothing new
            return first
        for k in range(1, min(self.settings.start_tries, len(pads))):
            again = self._grow(net, pads[k], pads[:k] + pads[k + 1:], soft, pres)
            if again[0].path:
                return again
        return first

    def _grow(self, net: str, start: int, todo: list[int], soft: bool,
              pres: float | None) -> tuple[Route, set[str]]:
        """Return a tree from pad start to as many of the pads todo as it reaches, nearest first (see route_net)."""
        route = Route(net)
        tree = {layer: set(cells) for layer, cells in self.ends(start, net).items() if cells}
        if not tree:
            route.open = [start, *todo]
            return route, set()
        pads = self.board.pads
        route.joined.update(self.mates(start))
        # each open pad's distance to the nearest joined pad, updated as pads join (linear per step, not a sort)
        near = {i: min(math.dist((pads[i].x, pads[i].y), (pads[k].x, pads[k].y)) for k in self.mates(start))
                for i in todo if i not in route.joined}
        order = {i: k for k, i in enumerate(todo)}   # ties go to the earlier pad, so the result is repeatable
        crossed: set[str] = set()
        while near:
            target = min(near, key=lambda i: (near[i], order[i]))
            mates = self.mates(target)
            for i in mates:
                del near[i]
            path = self.search(net, tree, target, soft, pres)
            if path is None:
                route.open += mates
                continue
            if soft:
                crossed |= self.crossed(path, net)
            self.to_copper(net, path, route, strict=pres is None and not soft)
            route.path += path
            route.joined.update(mates)
            for layer, idx in path:
                tree.setdefault(layer, set()).add(idx)
            for layer, cells in self.ends(target, net).items():
                tree.setdefault(layer, set()).update(cells)
            for i, d in near.items():
                near[i] = min(d, *(math.dist((pads[i].x, pads[i].y), (pads[k].x, pads[k].y)) for k in mates))
        if covered := {i for i in route.open if self._covered(route, i)}:
            route.open = [i for i in route.open if i not in covered]
            route.joined |= covered
        return route, crossed

    def _covered(self, route: Route, pad: int) -> bool:
        """Return whether a track of route already lies over the middle of a pad, and there is copper there.

        A track wider than the pins' pitch that ends at one pin joins the pin beside it as well. No search finds
        that one: a track of its own to that pin would come too close to the next net's pin.
        """
        p = self.board.pads[pad]
        if not p.tht and distance(p.shape, p.x, p.y) > 0:   # its copper lies beside the place it is known by
            return False
        return any(layer in p.layers and distance(track, p.x, p.y) <= 0 for layer, track in route.tracks)

    def joined(self) -> int:
        """Return the number of pad-to-pad connections all routes make."""
        return sum(max(0, len(r.joined) - 1) for r in self.routes.values())

    def plane_cells(self, net: str) -> tuple[list[bytes], bytes]:
        """Return a pour of net on the grid: per layer 1 where pour copper may stand, and 1 where a via of net fits.

        A cell is pour copper when a track of net (its width = the narrowest neck kept) may stand there, past
        fixed obstacles and every routed net but net itself, and outside the areas without pours; a stitching via may
        go where a via of net fits.
        """
        return self.pour_cells(net)

    def plane_islands(self, net: str) -> list[list[int]]:
        """Return net's pads grouped by the copper a pour of net could join them with, largest group first.

        The pour is modelled on net's profile (plane_cells). Cells join their 8 neighbours on a layer (a free
        cell is a legal centre, so diagonal steps keep the neck); the layers join wherever a via of net fits
        (stitching vias) and inside net's through-hole pads. A pad sits in the island of the cells inside it, and
        joins every island it touches; a pad no pour reaches is a group of its own. Pads that copper already on the
        board joins stay together.
        """
        ok, stitch = self.plane_cells(net)
        fill = Fill(self.grid.nx, ok, stitch, ())
        left = {mates: [fill.cells(self.ends(mates[0], net).get(layer, ()), self.grid.n) & fill.free[layer]
                        for layer in LAYERS] for mates in map(self.mates, self.pads_of.get(net, []))}
        groups: list[list[int]] = []
        while left:
            first = next(iter(left))
            group, seen = list(first), left.pop(first)
            grown = True
            while grown:   # a pad on both layers may carry the island on to another one
                seen = fill.reach(seen)
                hit = [mates for mates, m in left.items() if any(a & b for a, b in zip(m, seen, strict=True))]
                for mates in hit:
                    seen = [a | b for a, b in zip(seen, left.pop(mates), strict=True)]
                    group += mates
                grown = bool(hit)
            groups.append(sorted(group))
        return sorted(groups, key=len, reverse=True)

    def _queue(self, nets: Iterable[str]) -> list[str]:
        """Return the nets with 2+ pads, shortest span (half perimeter of the pads' box) first, or as settings.order."""
        def span(net: str) -> float:
            ps = [self.board.pads[i] for i in self.pads_of[net]]
            return max(p.x for p in ps) - min(p.x for p in ps) + max(p.y for p in ps) - min(p.y for p in ps)

        # ties by name: equal spans would otherwise follow set order, which changes with PYTHONHASHSEED
        return sorted((n for n in set(nets) if len(self.pads_of.get(n, [])) > 1),
                      key=lambda n: (span(n) * stretch(n, self.settings.order), n))

    def run(self, nets: Iterable[str]) -> dict[str, Route]:
        """Route nets (shortest span first), then retry the incomplete ones with rip-up; return all routes."""
        queue = self._queue(nets)
        escape(self, queue)
        for k, net in enumerate(queue, 1):
            progress.say(f"routing: net {k} of {len(queue)}, {self._not_whole()} not complete")
            route, _ = self.route_net(net)
            self.commit(route)
            self.log(f"{net}: {len(route.joined)} pads joined, {len(route.open)} open")
        self._retry_open(queue)
        return self.routes

    def _not_whole(self) -> int:
        """Return how many of the nets routed so far have open pads."""
        return sum(bool(r.open) for r in self.routes.values())

    def _retry_open(self, queue: list[str]) -> None:
        """Give every net of queue that has open pads another try, with rip-up."""
        for k, net in enumerate(queue, 1):   # a try may open or complete one that comes later
            if self.routes[net].open:
                progress.say(f"trying the open nets again: net {k} of {len(queue)}, {self._not_whole()} not complete")
                self.retry(net)

    def conflicts(self, route: Route) -> list[tuple[int, int]]:
        """Return the states (layer, cell; layer -1 for a via) where route's path enters another route's keep-out.

        Read from the occupancy of the route's own profile, less the route's own share.
        """
        prof = self.profile(route.net)
        layers, vcells = self.route_cells(prof, route)
        mine, vmine = [set(c) for c in layers], set(vcells)
        tht = self.tht_cells(route.net)
        out = [(layer, idx) for layer, idx in route.path if prof.occ[layer][idx] - (idx in mine[layer]) > 0]
        out += [(-1, b) for (la, a), (lb, b) in pairwise(route.path)
                if la != lb and a == b and a not in tht and prof.vocc[a] - (a in vmine) > 0]
        return out

    def negotiate(self, nets: Iterable[str], rounds: int | None = None) -> dict[str, Route]:
        """Route nets by negotiated congestion (rounds: default settings.rounds), then make the result legal.

        Return all routes.

        Round 1 routes every net with other routes priced instead of blocking; each later round reroutes only
        the nets still crossing another's keep-out, with the price raised and history added on the cells fought
        over. What still conflicts after the last round is ripped and routed under the strict rules (as run()),
        and nets left incomplete get run()'s rip-up retry, so the result obeys every rule like run()'s.
        """
        queue = self._queue(nets)
        escape(self, queue)
        n = self.grid.n
        for prof in self.profiles.values():
            prof.hist, prof.vhist = [array("f", bytes(4 * n)) for _ in LAYERS], array("f", bytes(4 * n))
        pres, todo, bad = self.settings.price_start, list(queue), set(queue)
        for rnd in range(1, (self.settings.rounds if rounds is None else rounds) + 1):
            for k, net in enumerate(todo, 1):
                progress.say(f"negotiating: round {rnd}, net {k} of {len(todo)}"
                             + (" still in conflict" if rnd > 1 else ""))
                if net in self.routes:
                    self.take_off(net)
                self.commit(self.route_net(net, pres=pres)[0])
            clashes = {net: self.conflicts(self.routes[net]) for net in queue}
            bad = {net for net, c in clashes.items() if c}
            self.log(f"negotiation round {rnd}: {len(bad)} nets still cross another's keep-out (price {pres:.2f})")
            if not bad:
                break
            for net in bad:
                self._history(net, clashes[net])
            todo = [net for net in queue if net in bad]
            pres *= self.settings.price_growth
        self._legalise(queue, bad)
        return self.routes

    def _history(self, net: str, clashes: list[tuple[int, int]]) -> None:
        """Add history_step to the congestion history of the cells where net's path clashed (layer -1: a via)."""
        prof, step = self.profile(net), self.settings.history_step
        for layer, idx in clashes:
            if layer < 0:
                prof.vhist[idx] += step
            else:
                prof.hist[layer][idx] += step

    def _legalise(self, queue: list[str], bad: set[str]) -> None:
        """Rip the nets still in conflict, route them again under the strict rules, then retry the open ones.

        Most pads first: a net with many pads (a supply) loses the most when others have taken the room.
        """
        queue = sorted(queue, key=lambda net: -len(self.pads_of[net]))   # stable: then as queued, shortest first
        for net in bad & self.routes.keys():   # not there when no round ran (rounds=0)
            self.take_off(net)
        # the last bits into pads lie off the grid and were laid while nets could still cross
        for net in [n for n in queue if n in self.routes]:
            if any(self._meets_route(net, layer, cap) for layer, cap in self.routes[net].tracks if self._off_grid(cap)):
                self.take_off(net)
                bad = bad | {net}
        for prof in self.profiles.values():
            prof.hist, prof.vhist = [], array("f")
        for net in (n for n in queue if n in bad):
            route, _ = self.route_net(net)
            self.commit(route)
        self._retry_open(queue)

    def _off_grid(self, leg: Capsule) -> bool:
        """Return True if a track has an end that is no cell's centre."""
        g = self.grid
        return any(g.centre(g.nearest(*at)) != at for at in ((leg.x1, leg.y1), (leg.x2, leg.y2)))

    def rip(self, net: str) -> None:
        """Take net's route off the board."""
        self.rips[net] = self.rips.get(net, 0) + 1
        self.take_off(net)

    def retry(self, net: str) -> None:
        """Try to complete net by ripping the routes its soft path crosses.

        The failed net is routed first, then the ripped ones again; the result is kept only if it makes more
        connections than before, otherwise everything goes back as it was.
        """
        before, saved = self.joined(), dict(self.routes)
        self.rip(net)
        _, crossed = self.route_net(net, soft=True)
        victims = sorted(n for n in crossed if n in self.routes
                         and self.rips.get(n, 0) < self.settings.rips_per_net)[:self.settings.rip_max]
        for v in victims:
            self.rip(v)
        route, _ = self.route_net(net)
        self.commit(route)
        for v in victims:
            self.commit(self.route_net(v)[0])
        if self.joined() > before:
            self.log(f"{net}: rip-up of {victims or 'nothing'} joined {self.joined() - before} more")
            return
        for n in [n for n, r in self.routes.items() if saved.get(n) is not r]:
            self.take_off(n)   # the routes made during the attempt
        for n, r in saved.items():
            if n not in self.routes:
                self.commit(r)   # the ones it took off, back as they were
        self.log(f"{net}: rip-up of {victims or 'nothing'} gave no gain, undone")
