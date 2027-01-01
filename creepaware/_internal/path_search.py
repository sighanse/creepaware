"""The path search in Python: A* over the cells of both layers.

8 moves (octilinear), a turn cost, a cost per layer, a via cost, and the octile distance to the target pad's box as the
estimate. Changing layer inside a through-hole pad of the net is free.
"""
from __future__ import annotations

import heapq
import math

from creepaware._internal.blocked_cells import BlockedCells
from creepaware._internal.board_model import LAYERS
from creepaware._internal.grid import DIRS, SQRT2, Fill
from creepaware._internal.router_settings import cost_tables


class Search:
    """One A* search for a net from a set of source cells to one target pad (see sigroute.Router.search).

    sigsearch.c is its fast twin and must find the same path: change the two together (test_sigsearch.py).
    """

    def __init__(self, blocked: BlockedCells, net: str, goal: dict[int, list[int]], soft: bool,
                 pres: float | None = None) -> None:
        """Set up the search state for net towards the cells goal ({layer: cells}).

        soft: other routes cost soft_cost instead of blocking (rip-up probe); pres: negotiation, other routes cost
        pres per net and cell plus the profile's congestion history (implies soft for passability).
        """
        self.g = blocked.grid
        self.prof = blocked.profile(net)
        self.nid = blocked.net_id[net]
        self.pres = pres
        self.walk, self.vwalk = blocked.passable(net, soft or pres is not None)   # 0 blocked, 1 free, 2 at a price
        self.goal = {layer * self.g.n + c for layer, cells in goal.items() for c in cells}
        cols = [c % self.g.nx for cells in goal.values() for c in cells]
        rows = [c // self.g.nx for cells in goal.values() for c in cells]
        self.box = (min(cols), max(cols), min(rows), max(rows))
        self.tht = blocked.change_cells(net, soft or pres is not None)
        self.dear = blocked.dear(net)
        self.use, self.limit = blocked.settings, blocked.limit
        costs = cost_tables(self.use)
        self.step, self.hcell = costs.step, costs.hcell
        self.steps = [dy * self.g.nx + dx for dx, dy in DIRS]
        self.turn = [[costs.turn[(d - c) % 8] for d in range(8)] for c in range(8)]
        self.best: dict[int, float] = {}
        self.parent: dict[int, int] = {}
        self.heap: list[tuple[float, float, int, int]] = []   # (f, g, state, direction of the move in)

    def h(self, idx: int) -> float:
        """Return the octile distance (mm, cheapest layer) from a cell to the target box: never too high."""
        iy, ix = divmod(idx, self.g.nx)
        x0, x1, y0, y1 = self.box
        dx, dy = max(x0 - ix, 0, ix - x1), max(y0 - iy, 0, iy - y1)
        return (min(dx, dy) * SQRT2 + abs(dx - dy)) * self.hcell

    def push(self, state: int, g: float, came: int, prev: int) -> None:
        """Record a cheaper way to state."""
        if g < self.best.get(state, math.inf):
            self.best[state] = g
            self.parent[state] = prev
            heapq.heappush(self.heap, (g + self.h(state % self.g.n), g, state, came))

    def near(self, idx: int) -> list[tuple[int, int]]:
        """Return (direction, cell) of the neighbours of idx on the board."""
        nx, ny = self.g.nx, self.g.ny
        iy, ix = divmod(idx, nx)
        if 0 < ix < nx - 1 and 0 < iy < ny - 1:
            return [(d, idx + s) for d, s in enumerate(self.steps)]
        return [(d, idx + dy * nx + dx) for d, (dx, dy) in enumerate(DIRS) if 0 <= ix + dx < nx and 0 <= iy + dy < ny]

    def expand(self, state: int, g: float, came: int) -> None:
        """Push the 8 moves on the layer and the layer change from state.

        The hot loop of the router: h and push are written out here for the 8 moves with local names (same
        arithmetic, so the same paths); the rarer layer change still calls push.
        """
        n, nx = self.g.n, self.g.nx
        layer, idx = divmod(state, n)
        walk, best, parent, heap, step = self.walk[layer], self.best, self.parent, self.heap, self.step[layer]
        turn = self.turn[came] if came >= 0 else None
        x0, x1, y0, y1 = self.box
        hcell, base, soft_cost, dear = self.hcell, layer * n, self.use.soft_cost, self.dear
        for d, j in self.near(idx):
            w = walk[j]
            if not w:
                continue
            gj = g + step[d]
            if dear:
                gj += dear[j]
            if w == 2:
                gj += soft_cost
            if turn is not None:
                gj += turn[d]
            sj = base + j
            if gj < best.get(sj, math.inf):
                best[sj] = gj
                parent[sj] = state
                jy, jx = divmod(j, nx)
                hx = x0 - jx if jx < x0 else jx - x1 if jx > x1 else 0
                hy = y0 - jy if jy < y0 else jy - y1 if jy > y1 else 0
                octile = hx * SQRT2 + hy - hx if hx < hy else hy * SQRT2 + hx - hy
                heapq.heappush(heap, (gj + octile * hcell, gj, sj, d))
        other = (1 - layer) * n + idx
        if idx in self.tht:   # inside a through-hole pad of the net: change layer for free
            self.push(other, g, -1, state)
            return
        v, w = self.vwalk[idx], self.walk[1 - layer][idx]
        if v and w:
            self.push(other, g + self.use.via_cost + soft_cost * (v + w - 2), -1, state)

    def expand_negotiated(self, state: int, g: float, came: int) -> None:
        """Expand like expand(), with other routes priced by occupancy (pres) and history instead of blocking."""
        n = self.g.n
        layer, idx = divmod(state, n)
        prof, pres = self.prof, self.pres or 0.0
        walk, occ, hist, step = self.walk[layer], prof.occ[layer], prof.hist[layer], self.step[layer]
        turn = self.turn[came] if came >= 0 else None
        best, base, dear = self.best, layer * n, self.dear
        for d, j in self.near(idx):
            if not walk[j]:
                continue
            gj = g + step[d]
            if dear:
                gj += dear[j]
            gj = gj + hist[j] + pres * occ[j]
            if turn is not None:
                gj += turn[d]
            if gj < best.get(base + j, math.inf):
                self.push(base + j, gj, d, state)
        other = (1 - layer) * n + idx
        if idx in self.tht:
            self.push(other, g, -1, state)
            return
        if self.vwalk[idx] and self.walk[1 - layer][idx]:
            cost = self.use.via_cost + prof.vhist[idx] + pres * (prof.vocc[idx] + prof.occ[1 - layer][idx])
            self.push(other, g + cost, -1, state)

    def sealed(self, start: set[int], goal: set[int]) -> bool:
        """Return True if no path the search may take leads from the states start to the states goal.

        Exact, by a flood fill of the whole board (Fill). An unreachable pad otherwise costs a full max_expand
        search for nothing, and the rip-up retries ask again and again. start may lie on cells the search could
        not step onto (its own net's tree in negotiation), as in the search itself.
        """
        if start & goal:   # the two ends already share a state: joined, nothing to search
            return False
        n = self.g.n
        fill = Fill(self.g.nx, self.walk, self.vwalk, self.tht)
        a, b = ([fill.cells((s - layer * n for s in states if s // n == layer), n) for layer in LAYERS]
                for states in (start, goal))
        return not any(x & y for x, y in zip(fill.reach(a, b), b, strict=True))

    def run(self, sources: dict[int, set[int]]) -> list[tuple[int, int]] | None:
        """Return the cheapest path [(layer, cell), ...] from a source cell into the goal, or None."""
        starts = {layer * self.g.n + c for layer, cells in sources.items() for c in cells}
        if self.sealed(starts, self.goal):
            return None
        for layer, cells in sources.items():
            for c in cells:
                self.push(layer * self.g.n + c, 0.0, -1, -1)
        expanded, limit = 0, self.limit
        while self.heap and expanded < limit:
            _f, g, state, came = heapq.heappop(self.heap)
            if g > self.best[state]:
                continue
            if state in self.goal:
                path = []
                while state >= 0:
                    path.append(divmod(state, self.g.n))
                    state = self.parent[state]
                return path[::-1]
            expanded += 1
            if self.pres is None:
                self.expand(state, g, came)
            else:
                self.expand_negotiated(state, g, came)
        return None
