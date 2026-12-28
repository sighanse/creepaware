"""Turn a path of cells into tracks and vias, and run its ends on to the middle of the pads."""
from __future__ import annotations

import bisect
import math
from collections.abc import Callable, Sequence
from dataclasses import replace
from itertools import pairwise

from creepaware._internal.blocked_cells import BlockedCells
from creepaware._internal.board_model import ROUTE_KINDS, Board, Buckets, Obstacle, Pad, Route, Rules, one_of_each
from creepaware._internal.exact_check import track_break
from creepaware._internal.geometry import Box, Capsule, Circle, Pt, bbox, distance, on_line
from creepaware._internal.router_settings import DEFAULTS, Settings

JOIN = 0.001     # mm, how far inside a pad a track has to end to count as joined to it (_run_on)
END_STEPS = 64   # places tried on the way from a track's end to the pad's centre (_deepest)


def _deepest(pad: Pad, end: Pt, half: float, fits: Callable[[Pt], bool]) -> Pt:
    """Return where a track with half this width that ends at end stops in pad: the centre, else as deep as fits.

    Half the width inside the pad is deep enough. Where nothing fits it is the centre too: the checks report it.
    """
    centre = pad.x, pad.y
    if fits(centre):
        return centre
    way = [(end[0] + (pad.x - end[0]) * k / END_STEPS, end[1] + (pad.y - end[1]) * k / END_STEPS)
           for k in range(END_STEPS)]
    last = bisect.bisect_left(way, True, lo=1, key=lambda at: not fits(at))   # a longer leg fits no better
    depths = [(-distance(pad.inside or pad.shape, *at), at) for at in way[:last]]
    if max(depths)[0] < JOIN:
        return centre
    return next((at for deep, at in depths if deep >= half), max(depths)[1])


class PathCopper(BlockedCells):
    """Blocked cells, and what turns a path over the free ones into copper."""

    def __init__(self, board: Board, rules: Rules, settings: Settings = DEFAULTS,
                 log: Callable[[str], None] | None = None) -> None:
        """Prepare for board (see BlockedCells)."""
        super().__init__(board, rules, settings, log)
        self._ends: dict[tuple[str, int, int, int], Pt] = {}   # see _run_on
        self._index: tuple[int, Buckets] | None = None         # see _near_ends
        self._reach: dict[str, float] = {}                     # net -> its largest keep-out, see _near_ends

    def to_copper(self, net: str, path: Sequence[tuple[int, int]], route: Route, strict: bool = True) -> None:
        """Append the tracks and vias of a cell path to route.

        Collinear runs are merged, and a layer change inside a through-hole pad of the net needs no via. strict: the
        ends keep off the tracks of other nets too (see _run_on).
        """
        g = self.grid
        half, via = self.rules.width(net) / 2, self.rules.via(net)[0] / 2
        tht = [self.board.pads[i] for i in self.pads_of.get(net, []) if self.board.pads[i].tht]
        runs: list[tuple[int, list[int]]] = []
        for layer, idx in path:
            if runs and runs[-1][0] == layer:
                runs[-1][1].append(idx)
                continue
            if runs and not any(p.holds(*g.centre(idx)) for p in tht):
                route.vias.append(Circle(*g.centre(idx), via))
            runs.append((layer, [idx]))
        for layer, cells in runs:
            route.tracks.extend((layer, Capsule(*g.centre(p), *g.centre(q), half))
                                for p, q in pairwise(self._corners(cells)))
        for layer, idx in dict.fromkeys((path[0], path[-1])):
            end = g.centre(idx)
            if (to := self._last_bit(net, layer, idx, strict)) != end:
                route.tracks.append((layer, Capsule(*end, *to, half)))

    def _corners(self, cells: Sequence[int]) -> list[int]:
        """Return the first and last of a run of cells, and those where its direction changes (exact, on cell steps)."""
        nx = self.grid.nx

        def step(i: int, j: int) -> tuple[int, int]:
            (iy, ix), (jy, jx) = divmod(i, nx), divmod(j, nx)
            return jx - ix, jy - iy

        turns = [b for a, b, c in zip(cells, cells[1:], cells[2:], strict=False) if step(a, b) != step(b, c)]
        return [cells[0], *turns, cells[-1]] if len(cells) > 1 else [cells[0]]

    def _last_bit(self, net: str, layer: int, idx: int, strict: bool) -> Pt:
        """Return where a path that ends at a cell runs on to; the cell's own centre when nowhere.

        That is the centre of the net's pad the cell is in, or as near it as fits (_run_on), so a pad too small to
        hold a cell centre (pad_cells falls back to the nearest cell) is still reached by copper. An end in a track or
        via drawn before runs on to its middle in the same way.
        """
        # tight pins first: the cell a stub ends at may lie in another pad of the net, and the stub must be drawn
        for i in sorted(self.pads_of.get(net, []), key=lambda i: i not in self.stubs):
            if idx in self.pad_cells(i, net).get(layer, ()):
                return self._run_on(net, layer, idx, i, strict)
        end = self.grid.centre(idx)
        at = self._middle(net, layer, end)
        return at if at and self._leg_fits(net, layer, Capsule(*end, *at, self.rules.width(net) / 2), strict) else end

    def _middle(self, net: str, layer: int, at: Pt) -> Pt | None:
        """Return the nearest point on the middle of net's drawn copper round at; None: no such copper, or at is it."""
        found = [on_line(ob.shape, *at) for i in self.pads_of.get(net, []) if i in self.islands
                 for ob in self.islands[i].laid if layer in ob.layers and distance(ob.shape, *at) <= 0]
        best = min(found, key=lambda p: math.dist(p, at), default=at)
        return best if math.dist(best, at) > JOIN else None

    def _leg_fits(self, net: str, layer: int, leg: Capsule, strict: bool) -> bool:
        """Return whether a short track keeps every distance; strict: those to the tracks of other nets too."""
        near = self._near_ends(net, (leg.x1, leg.y1, leg.x2, leg.y2))
        return (not any(track_break(self.rules, net, layer, leg, ob, self.board) for ob in near)
                and not (strict and self._meets_route(net, layer, leg)))

    def _run_on(self, net: str, layer: int, cell: int, pad: int, strict: bool) -> Pt:
        """Return where a track of net that ends at cell, in pad, runs on to: the pad's centre where that fits.

        Else as deep into the pad as fits, half the track's width being enough: a track as wide as the pad is no part
        of the footprint, so the smaller distance a rule allows between a part's own pads doesn't cover it. The cell
        itself keeps every distance. strict: the tracks of other nets count too (not while nets may still cross).
        """
        p, end, half = self.board.pads[pad], self.grid.centre(cell), self.rules.width(net) / 2
        near = self._near_ends(net, (*end, p.x, p.y))

        def fits(at: Pt) -> bool:
            leg = Capsule(*end, *at, half)
            return not any(track_break(self.rules, net, layer, leg, ob, self.board) for ob in near)

        key = net, layer, cell, pad
        if key not in self._ends:
            self._ends[key] = _deepest(p, end, half, fits)
        to = self._ends[key]
        if strict and self._meets_route(net, layer, Capsule(*end, *to, half)):
            to = _deepest(p, end, half, lambda at: fits(at) and not self._meets_route(net, layer,
                                                                                      Capsule(*end, *at, half)))
        return to

    def _near_ends(self, net: str, box: Box) -> list[Obstacle]:
        """Return the board's obstacles within net's largest keep-out of the box of two points, in board order.

        No other obstacle can come too close to a track of net inside that box. The index is made again when
        obstacles were added (stubs).
        """
        obstacles = self.board.obstacles
        if self._index is None or self._index[0] != len(obstacles):
            self._index = len(obstacles), Buckets(obstacles, self.board.area)
            self._reach.clear()
        if net not in self._reach:
            self._reach[net] = max((self.rules.inflate(net, ob, "track") for ob in one_of_each(obstacles)),
                                   default=0.0)
        x1, y1, x2, y2 = box
        return self._index[1].around((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)), self._reach[net])

    def _meets_route(self, net: str, layer: int, leg: Capsule) -> bool:
        """Return True if a short track of net comes too close to the copper of another net's route."""
        occ, dx, dy = self.profile(net).occ[layer], leg.x2 - leg.x1, leg.y2 - leg.y1
        steps = math.ceil(2 * math.hypot(dx, dy) / self.grid.cell) + 1
        x0, y0, x1, y1 = self.board.area
        inside = all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in ((leg.x1, leg.y1), (leg.x2, leg.y2)))
        if inside and not any(occ[c] for k in range(steps + 1)
                              for c in self.grid.beside(leg.x1 + dx * k / steps, leg.y1 + dy * k / steps)):
            return False   # no route keeps net off those cells: the quick answer, nearly always (off the grid: unknown)
        prof, (x0, y0, x1, y1) = self.profile(net), bbox(replace(leg, r=0.0))
        for other, route in self.routes.items():
            if other == net:
                continue
            keep = {kind: self._gaps(prof, other, kind)[0][0] for kind in ROUTE_KINDS}
            for kind, layers, c in self.copper(route):
                far = keep[kind] + c.r   # from middle line to middle line, never too little
                if (min(c.x1, c.x2) - far < x1 and max(c.x1, c.x2) + far > x0
                        and min(c.y1, c.y2) - far < y1 and max(c.y1, c.y2) + far > y0
                        and track_break(self.rules, net, layer, leg, Obstacle(other, frozenset(layers), c, kind),
                                        self.board)):
                    return True
        return False
