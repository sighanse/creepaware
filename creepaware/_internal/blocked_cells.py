"""Who keeps a net off which cells: the fixed parts of the board and the routes made so far.

For every net being routed, each cell holds who blocks it there: a cell is blocked for net N when a centre line of N's
track (or a via of N) through it would come closer to another net's copper than the pair's gap. Nets whose gaps to
every obstacle are the same share one grid (a grid.Profile); most signal nets share one.
"""
from __future__ import annotations

import math
from array import array
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace

from creepaware._internal import sigsearch
from creepaware._internal.board_model import (
    LAYERS,
    NOBODYS,
    ROUTE_KINDS,
    Apart,
    Board,
    Covered,
    Gaps,
    Keep,
    Obstacle,
    Route,
    Rules,
    air,
    apart,
    foreign,
    islands,
    via_keep,
)
from creepaware._internal.close_cells import CloseCells
from creepaware._internal.geometry import Capsule, Circle, Pt, Shape
from creepaware._internal.grid import FREE, MULTI, Grid, Profile, blank, cells_equal, count_cells, mark_cells
from creepaware._internal.router_settings import DEFAULTS, Settings, cost_tables

EXPAND_LEAST = 400_000  # A* states, and per grid cell: more found nothing more on boards of 0.3 to 3 million cells
EXPAND_PER_CELL = 4


class BlockedCells:
    """The grid of a board, with who keeps each net off which cells, and the routes that are on the board."""

    def __init__(self, board: Board, rules: Rules, settings: Settings = DEFAULTS,
                 log: Callable[[str], None] | None = None) -> None:
        """Lay a grid over board; raise ValueError for one no grid can hold. log receives one-line messages."""
        self.settings = settings
        self.board = replace(board, obstacles=list(board.obstacles))   # add_stub() adds to the obstacles
        self.rules = rules
        self.stubs: dict[int, tuple[int, int]] = {}   # pad -> (layer, cell) its stub ends at, see add_stub()
        self.grid = Grid(board.area, settings.cell)
        self.limit = settings.max_expand or max(EXPAND_LEAST, EXPAND_PER_CELL * self.grid.n)
        self.log = log or (lambda _msg: None)
        nets = sorted({o.net for o in board.obstacles} | {p.net for p in board.pads})
        if len(nets) >= MULTI:   # ids live in array("H") beside FREE and MULTI
            raise ValueError(f"{len(nets)} nets: the grid holds at most {MULTI - 1}")
        bad = {lay for o in board.obstacles for lay in o.layers} | {lay for p in board.pads for lay in p.layers}
        if bad - set(LAYERS):
            raise ValueError(f"layers {sorted(bad - set(LAYERS))} not in {LAYERS}: read the board's two outer layers")
        self.net_id = {n: i + 1 for i, n in enumerate(nets)}   # "" gets an id too: it blocks every net
        self.pads_of: dict[str, list[int]] = {}               # net -> its pads' indices in board.pads
        for i, p in enumerate(board.pads):
            self.pads_of.setdefault(p.net, []).append(i)
        self.profiles: dict[tuple[object, ...], Profile] = {}
        self.profile_of: dict[str, tuple[object, ...]] = {}
        self.routes: dict[str, Route] = {}
        self.islands = {i: isl for isl in islands(board) for i in isl.pads}   # pad -> the drawn copper it is on
        self.close = CloseCells(self.grid, board.slots, board.walls, self._load_fast())
        self._island_cells: dict[tuple[int, str], dict[int, list[int]]] = {}   # see ends()
        self._tht: dict[str, set[int]] = {}   # see tht_cells
        self._no_pour: dict[int, Obstacle] = {}   # areas without pours (index) as keep-outs, see pour_cells
        self._pour_fixed: dict[tuple[str, int], list[array[int]]] = {}   # what blocks a pour of a net, see pour_cells
        self._dear: dict[float, array[float]] = {}   # see dear
        self._kinds: tuple[int, list[Obstacle], list[Obstacle]] | None = None   # see _key
        self._route_gaps: dict[tuple[str, str, str], tuple[Keep, Keep, Apart | None]] = {}   # see _gaps

    @property
    def fast(self) -> sigsearch.Searcher | None:
        """Return the C loops, None where Python does it all, slower and with the same result."""
        return self.close.fast

    def dear(self, net: str) -> array[float] | None:
        """Return per cell what a track of net costs more there, beside the board's edge; None: nowhere more."""
        room, half = self.settings.edge_room, self.rules.width(net) / 2
        if not room or not self.board.rim:
            return None
        if half not in self._dear:
            self._dear[half] = cells = array("f", bytes(4 * self.grid.n))
            for side in self.board.rim:
                for c in self.close.within(side, room + half):
                    cells[c] = self.settings.edge_cost * self.settings.cell
        return self._dear[half]

    def edge_price(self, net: str, a: Pt, b: Pt) -> float:
        """Return what a track of net from a to b costs more for running beside the board's edge."""
        dear, long = self.dear(net), math.dist(a, b)
        if dear is None or not long:
            return 0.0
        n = math.ceil(long / self.grid.cell)
        beside = sum(dear[self.grid.nearest(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)] > 0
                     for k in range(n + 1))
        return self.settings.edge_cost * long * beside / (n + 1)

    def _load_fast(self) -> sigsearch.Searcher | None:
        """Return the C loops for this grid, or None where they can't be had; log which and why."""
        dll, what = sigsearch.load()
        fast = None
        if dll:
            area = sigsearch.Area(self.grid.x0, self.grid.y0, self.grid.cell, self.grid.nx, self.grid.ny)
            try:
                fast = sigsearch.Searcher(dll, area, cost_tables(self.settings), self.limit)
            except (OSError, ValueError) as e:   # no memory for its buffers, or a grid too big for it
                what = str(e)
        self.log(f"path search in {'C' if fast else 'Python'} ({what})")
        return fast

    def _key(self, net: str) -> tuple[object, ...]:
        """Return the profile key of net: its sizes and the distances it keeps from every fixed obstacle and net."""
        r = self.rules
        if self._kinds is None or self._kinds[0] != len(self.board.obstacles):
            probes = [Obstacle(n, frozenset(LAYERS), Circle(0, 0, 0), kind) for n in self.net_id
                      for kind in ROUTE_KINDS]
            self._kinds = (len(self.board.obstacles), self._distinct(self.board.obstacles),
                           self._distinct([*self.board.obstacles, *probes]))
        _n, vias, every = self._kinds
        return (r.width(net), r.via(net), tuple(round(via_keep(r, net, o), 4) for o in vias),
                tuple(self._rounded(net, o) for o in every),
                tuple(round(k, 4) for o in every for m in ("track", "via") for k in self.keeps(net, o, m)))

    def _rounded(self, net: str, ob: Obstacle) -> Apart | None:
        """Return through() for a profile key."""
        need = self.through(net, ob)
        return need and (round(need[0], 4), round(need[1], 4))

    def _distinct(self, obstacles: Sequence[Obstacle]) -> list[Obstacle]:
        """Return one of each kind of obstacle the rules can tell apart (all of them for rules that can't say)."""
        same = getattr(self.rules, "same_kind", None)
        if same is None:
            return list(obstacles)
        return list({same(o): o for o in reversed(obstacles)}.values())[::-1]

    def profiles_for(self, nets: Iterable[str]) -> int:
        """Return how many profiles nets need, without building them."""
        return len({self._key(net) for net in nets})

    def profile(self, net: str) -> Profile:
        """Return (building it the first time) the blocked-cell profile net routes with."""
        if net not in self.profile_of:
            self.profile_of[net] = self._key(net)
        key = self.profile_of[net]
        if key not in self.profiles:
            n = self.grid.n
            prof = Profile(net, [blank(n) for _ in LAYERS], blank(n), [blank(n) for _ in LAYERS], blank(n))
            for ob in self.board.obstacles:
                self._mark_fixed(prof, ob)
            self.profiles[key] = prof
            for route in self.routes.values():   # nets routed before this profile existed
                self._occupy(prof, route, 1)
            self.log(f"profile {len(self.profiles)} built for {net}")
        return self.profiles[key]

    def keeps(self, net: str, ob: Obstacle, mover: str) -> Keep:
        """Return how far a mover's centre of net keeps from ob, for marking a profile: on the surface, in the air.

        Both are the same on a board without slots, where the air alone never decides.

        net's own obstacles get the gap another net would keep (TWIN): the profile then serves every net with
        the same key, and net itself still passes them because their cells carry its id.
        """
        ob = foreign(net, ob)
        keep = self.rules.inflate(net, ob, mover)
        return keep, min(keep, air(self.rules, net, ob, mover)) if self.board.slots else keep

    def through(self, net: str, ob: Obstacle) -> Apart | None:
        """Return what a track of net keeps from ob when that is on the other side only; None: any way is enough.

        A net's own obstacles get the gap another net would keep, as in keeps().
        """
        walls = self.board.walls
        need = apart(self.rules, net, foreign(net, ob)) if walls else None
        return need if walls and need and max(need) > walls.thick else None

    def _mark_fixed(self, prof: Profile, ob: Obstacle) -> None:
        """Block the cells of prof that its nets' track and via centres must not use because of the fixed ob."""
        owner = self._owner(ob)
        self._mark_tracks(prof.fixed, prof.rep, ob)
        via = self.close.with_margin(self.keeps(prof.rep, ob, "via"))
        if via[0] > 0:
            self._mark(prof.vfixed, self.close.to_obstacle(ob, via), owner)
        if (vk := via_keep(self.rules, prof.rep, ob)) > 0:   # MULTI: the net's own vias keep off too
            self._mark(prof.vfixed, self.close.to_obstacle(ob, (vk, vk)), MULTI)

    def _owner(self, ob: Obstacle) -> int:
        """Return who blocks the cells near ob: its net's id, or MULTI for what is nobody's."""
        return MULTI if ob.kind in NOBODYS else self.net_id[ob.net]

    def _mark_tracks(self, fixed: list[array[int]], net: str, ob: Obstacle) -> None:
        """Block the cells per layer that the centre of a track of net must not use because of the fixed ob."""
        owner = self._owner(ob)
        track = self.close.with_margin(self.keeps(net, ob, "track"))
        if track[0] > 0:
            for layer in ob.layers:
                self._mark(fixed[layer], self.close.to_obstacle(ob, track), owner)
        if len(ob.layers) == 1 and (need := self.through(net, ob)):   # a via is on ob's own side as well
            (layer,) = ob.layers
            self._mark(fixed[1 - layer], self.close.other_side(ob.shape, need, self.rules.width(net) / 2), owner)

    def _mark(self, owners: array[int], cells: array[int], owner: int) -> None:
        """Record owner as a blocker of cells."""
        if self.fast:
            self.fast.mark(owners, cells, owner)
        else:
            mark_cells(owners, cells, owner)

    def copper(self, route: Route) -> Iterator[tuple[str, Iterable[int], Capsule]]:
        """Yield a route's copper as (kind, layers, shape): tracks, and vias with their holes (as points)."""
        for layer, cap in route.tracks:
            yield "track", (layer,), cap
        drill = self.rules.via(route.net)[1]
        for v in route.vias:
            yield "via", LAYERS, Capsule(v.x, v.y, v.x, v.y, v.r)
            yield "hole", LAYERS, Capsule(v.x, v.y, v.x, v.y, drill / 2)

    def _gaps(self, prof: Profile, net: str, kind: str) -> tuple[Keep, Keep, Apart | None]:
        """Return how far a track and a via centre of prof's nets keep from a route of net's copper of one kind.

        Last comes what a track keeps from it on the other side (through). 0 where they needn't. The size
        and shape of the copper don't matter to the rules (Rules.inflate).
        """
        key = (prof.rep, net, kind)
        if key not in self._route_gaps:
            ob = Obstacle(net, frozenset(LAYERS), Circle(0.0, 0.0, self.rules.via(net)[1] / 2), kind)
            track, via = (self.close.with_margin(self.keeps(prof.rep, ob, mover)) for mover in ("track", "via"))
            self._route_gaps[key] = track, via, self.through(prof.rep, ob) if kind == "track" else None
        return self._route_gaps[key]

    def route_cells(self, prof: Profile, route: Route) -> Covered:
        """Return the cells route's copper keeps prof's nets off, each once: track centres per layer, via centres.

        Profiles that keep the same distances share the answer, which is worked out once per route.
        """
        gaps = tuple(self._gaps(prof, route.net, kind) for kind in ROUTE_KINDS)
        half = self.rules.width(prof.rep) / 2
        if (gaps, half) not in route.cells:
            route.cells[gaps, half] = (self._cover(self.fast, route, gaps, half) if self.fast
                                       else self._cover_py(route, gaps, half))
        return route.cells[gaps, half]

    def _cover(self, fast: sigsearch.Searcher, route: Route, gaps: Gaps, half: float) -> Covered:
        """Return the cells within gaps (per ROUTE_KINDS) of route's copper, found by the C code.

        half: half the width of the tracks that keep off.
        """
        caps = [array("d") for _ in (*LAYERS, "via")]
        past: list[set[int]] = [set() for _ in caps]   # the cells of pieces beside a slot
        for kind, layers, c in self.copper(route):
            track, via, through = gaps[ROUTE_KINDS.index(kind)]
            if through:
                for k in layers:
                    past[1 - k].update(self.close.other_side(c, through, half))
            for keep, where in ((track, layers), (via, (-1,))):
                if keep[0] <= 0:
                    continue
                cells = self.close.past_slots(c, keep)
                for k in where:
                    if cells is None:
                        caps[k].extend((c.x1, c.y1, c.x2, c.y2, c.r + keep[0]))
                    else:
                        past[k].update(cells)
        *tracks, vias = (array("I", sorted(more.union(fast.cover(cap)))) if more else fast.cover(cap)
                         for cap, more in zip(caps, past, strict=True))
        return tracks, vias

    def _cover_py(self, route: Route, gaps: Gaps, half: float) -> Covered:
        """Return the same cells as _cover without it."""
        tracks: list[set[int]] = [set() for _ in LAYERS]
        vias: set[int] = set()
        for kind, layers, shape in self.copper(route):
            track, via, through = gaps[ROUTE_KINDS.index(kind)]
            if through:
                for k in layers:
                    tracks[1 - k].update(self.close.other_side(shape, through, half))
            for keep, into in ((track, [tracks[k] for k in layers]), (via, [vias])):
                if keep[0] > 0:
                    cells = self.close.past_slots(shape, keep)
                    for found in into:
                        found.update(self.grid.cells_within(shape, keep[0]) if cells is None else cells)
        return [array("I", sorted(c)) for c in tracks], array("I", sorted(vias))

    def _occupy(self, prof: Profile, route: Route, step: int) -> None:
        """Add (step 1) or take away (step -1) route's cells in prof's occupancy."""
        layers, vcells = self.route_cells(prof, route)
        for counts, cells in zip((*prof.occ, prof.vocc), (*layers, vcells), strict=True):
            if self.fast:
                self.fast.count(counts, cells, step)
            else:
                count_cells(counts, cells, step)

    def _open(self, prof: Profile, nid: int) -> tuple[list[int], int]:
        """Return the track cells per layer and the via cells no fixed obstacle of another net blocks, as masks."""
        if nid not in prof.open:
            prof.open[nid] = ([cells_equal(f, FREE) | cells_equal(f, nid) for f in prof.fixed],
                              cells_equal(prof.vfixed, FREE) | cells_equal(prof.vfixed, nid))
        return prof.open[nid]

    def _alone(self, cells: array[int], own: Iterable[int] | None) -> int:
        """Return where no route but the net's own (its cells own, or None) keeps off, as a mask (cells_equal)."""
        if own is not None:
            cells = array("H", cells)
            count_cells(cells, own, -1)
        return cells_equal(cells, 0)

    def passable(self, net: str, soft: bool = False) -> tuple[list[bytes], bytes]:
        """Return a byte per cell for net's track centres (per layer) and via centres: 0 blocked, 1 free.

        soft: cells only other routes block are 2 (enterable at a price) instead of 0.
        """
        return self._cells(net, self._open(self.profile(net), self.net_id[net]), soft)

    def pour_cells(self, net: str) -> tuple[list[bytes], bytes]:
        """Return passable(net) for a pour: it may enter an area without tracks, but not one without pours."""
        prof, nid = self.profile(net), self.net_id[net]
        tracks, vias = self._open(prof, nid)
        if any(ob.kind in {"no_tracks", "no_pour"} for ob in self.board.obstacles):
            key = prof.rep, len(self.board.obstacles)   # only a stub adds to them
            if key not in self._pour_fixed:
                fixed = [blank(self.grid.n) for _ in LAYERS]
                for ob in self._off_pour():
                    self._mark_tracks(fixed, prof.rep, ob)
                self._pour_fixed[key] = fixed
            tracks = [cells_equal(f, FREE) | cells_equal(f, nid) for f in self._pour_fixed[key]]
        return self._cells(net, (tracks, vias))

    def _off_pour(self) -> Iterator[Obstacle]:
        """Yield the fixed obstacles a pour keeps off: to the rules, an area without pours is a keep-out for it."""
        for k, ob in enumerate(self.board.obstacles):
            if ob.kind == "no_pour":
                yield self._no_pour.setdefault(k, replace(ob, kind="keepout"))
            elif ob.kind != "no_tracks":
                yield ob

    def pour_edges(self, net: str, layer: int) -> tuple[list[tuple[Shape, float]], bytes]:
        """Return what the edge of a pour of net is drawn round on a layer: shapes, each with the distance kept (mm).

        And a byte per cell, 1 where something keeps the pour off by a way round a slot or over the board's edge,
        which no shape can say.
        """
        half = self.rules.width(net) / 2
        shapes, winding = [], bytearray(self.grid.n)
        for ob in self._off_pour():
            if ob.net == net and ob.kind not in NOBODYS:
                continue
            cells: Iterable[int] | None = None
            if layer in ob.layers:
                keep = self.keeps(net, ob, "track")
                if keep[0] > 0:
                    cells = self.close.past_slots(ob.shape, self.close.with_margin(keep))
                    if cells is None:
                        shapes.append((ob.shape, max(keep[0] - half, 0.0)))
            elif need := self.through(net, ob):
                cells = self.close.other_side(ob.shape, need, half)
            for c in cells or ():
                winding[c] = 1
        return shapes, bytes(winding)

    def _cells(self, net: str, fixed_ok: tuple[list[int], int], soft: bool = False) -> tuple[list[bytes], bytes]:
        """Return passable()'s answer from the masks of the cells no fixed obstacle blocks."""
        prof, (tracks, vias) = self.profile(net), fixed_ok
        mine = self.route_cells(prof, self.routes[net]) if net in self.routes else None

        def cells(fixed_ok: int, occ: array[int], own: Iterable[int] | None) -> bytes:
            alone = fixed_ok & self._alone(occ, own)
            return (2 * fixed_ok - alone if soft else alone).to_bytes(self.grid.n, "little")

        return ([cells(tracks[k], prof.occ[k], mine[0][k] if mine else None) for k in LAYERS],
                cells(vias, prof.vocc, mine[1] if mine else None))

    def commit(self, route: Route) -> None:
        """Add route to the copper every profile sees (replacing the net's earlier route, if any)."""
        if route.net in self.routes:
            self.take_off(route.net)
        self.routes[route.net] = route
        for prof in self.profiles.values():
            self._occupy(prof, route, 1)

    def take_off(self, net: str) -> None:
        """Remove net's route from every profile's occupancy, touching only the cells it kept others off."""
        route = self.routes.pop(net)
        for prof in self.profiles.values():
            self._occupy(prof, route, -1)

    def add_stub(self, pad: int, layer: int, cell: int) -> None:
        """Make a straight track from the middle of a pad to a cell fixed copper of its net (tight_pins.py).

        Other nets keep off it from the start; a route that ends at the pad draws it (PathCopper.to_copper).
        """
        p = self.board.pads[pad]
        self.stubs[pad] = layer, cell
        line = Capsule(*self.grid.centre(cell), p.x, p.y, self.rules.width(p.net) / 2)
        ob = Obstacle(p.net, p.layers, line, "track")
        self.board.obstacles.append(ob)
        for prof in self.profiles.values():
            self._mark_fixed(prof, ob)
            prof.pad_cells.clear()
            prof.open.clear()
        self._tht.clear()
        self._island_cells.clear()

    def pad_cells(self, pad: int, net: str) -> dict[int, list[int]]:
        """Return {layer: cells} inside a pad of net that net's tracks may use (fixed obstacles only).

        For a tight pin it is the cell its stub ends at.
        """
        if pad in self.stubs:
            layer, cell = self.stubs[pad]
            return {layer: [cell]}
        prof, nid = self.profile(net), self.net_id[net]
        if pad not in prof.pad_cells:
            p = self.board.pads[pad]
            cells = self.grid.cells_within(p.shape, 0.0) or [self.grid.nearest(p.x, p.y)]
            prof.pad_cells[pad] = {layer: ok for layer in p.layers
                                   if (ok := [c for c in cells if prof.fixed[layer][c] in (FREE, nid)])}
        return prof.pad_cells[pad]

    def mates(self, pad: int) -> tuple[int, ...]:
        """Return the pads that copper already on the board joins to pad, itself included."""
        return self.islands[pad].pads if pad in self.islands else (pad,)

    def whole(self, net: str) -> bool:
        """Return whether copper already on the board joins every pad of net."""
        pads = self.pads_of.get(net, [])
        return len(pads) > 1 and len(self.mates(pads[0])) == len(pads)

    def ends(self, pad: int, net: str) -> dict[int, list[int]]:
        """Return {layer: cells} a track of net may start or end in to reach pad.

        Those inside it (pad_cells) and, where tracks or vias drawn before run to it, inside them and their pads.
        """
        if pad not in self.islands:
            return self.pad_cells(pad, net)
        isl = self.islands[pad]
        key = isl.pads[0], net
        if key not in self._island_cells:
            prof, nid = self.profile(net), self.net_id[net]
            cells: dict[int, dict[int, None]] = {}   # a dict keeps the order, so the result is repeatable
            for i in isl.pads:
                for layer, inside in self.pad_cells(i, net).items():
                    cells.setdefault(layer, {}).update(dict.fromkeys(inside))
            for ob in isl.laid:
                inside = self.grid.cells_within(ob.shape, 0.0)
                for layer in sorted(ob.layers):
                    cells.setdefault(layer, {}).update(
                        dict.fromkeys(c for c in inside if prof.fixed[layer][c] in (FREE, nid)))
            self._island_cells[key] = {layer: list(found) for layer, found in cells.items() if found}
        return self._island_cells[key]

    def tht_cells(self, net: str) -> set[int]:
        """Return the cells inside net's through-hole pads free on both layers (a free layer change there).

        Worked out once: only fixed obstacles count, and they stay. Callers must not change the set.
        """
        if net not in self._tht:
            self._tht[net] = set()
            for i in self.pads_of.get(net, []):
                if self.board.pads[i].tht:
                    cells = self.pad_cells(i, net)
                    self._tht[net] |= {c for c in set(cells.get(0, [])) & set(cells.get(1, []))
                                       if self.board.pads[i].holds(*self.grid.centre(c))}
        return self._tht[net]

    def change_cells(self, net: str, crossing: bool) -> set[int]:
        """Return the cells in through-hole pads where a search for net may change sides for free.

        crossing: the search may cross other nets' routes; else no route may be too close on either side.
        """
        cells = self.tht_cells(net)
        return cells if crossing else self._unshared(net, 0, cells) & self._unshared(net, 1, cells)

    def _unshared(self, net: str, layer: int, cells: set[int]) -> set[int]:
        """Return those of some cells on which no other net's route keeps net off."""
        prof = self.profile(net)
        shut = {c for c in cells if prof.occ[layer][c]}
        if shut and net in self.routes:   # its own copper is counted too
            mine = set(self.route_cells(prof, self.routes[net])[0][layer])
            shut = {c for c in shut if prof.occ[layer][c] > (c in mine)}
        return cells - shut

    def crossed(self, path: Sequence[tuple[int, int]], net: str) -> set[str]:
        """Return the routed nets whose copper the cells of path come too close to (for net's profile)."""
        prof = self.profile(net)
        on = [{c for layer2, c in path if layer2 == layer} for layer in LAYERS]
        out = set()
        for other, route in self.routes.items():
            layers, vcells = self.route_cells(prof, route)
            if other != net and (any(on[layer].intersection(layers[layer]) for layer in LAYERS)
                                 or (on[0] | on[1]).intersection(vcells)):
                out.add(other)
        return out
