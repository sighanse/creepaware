"""Which cells of the grid are too close to a piece of copper, the way round slots and over the edge counted.

Pure geometry: nets and rules are blocked_cells.py's business. Every question is answered by the C code where it can
be had (CloseCells.fast) and by the Python here otherwise, with the same cells.
"""
from __future__ import annotations

import math
from array import array
from collections.abc import Iterable, Sequence
from dataclasses import replace
from itertools import pairwise

from creepaware._internal import sigsearch
from creepaware._internal.board_model import Apart, Keep, Obstacle
from creepaware._internal.geometry import Capsule, Circle, Edge, Polygon, Shape, bbox, core
from creepaware._internal.grid import Grid
from creepaware._internal.slots import BLOCK, MOST_SIDES, Slots, Ways
from creepaware._internal.walls import Face, Walls

MOST_MEASURED = 2000   # pieces of copper beside a slot whose cells are remembered; rip-up lays many of them again
LONG_FACE = 1.0        # mm, behind a straight piece of wall this long the cells are left out one by one (other_side)


class CloseCells:
    """The cells whose centre is closer than some distance to a shape, on one board's grid."""

    def __init__(self, grid: Grid, slots: Slots, walls: Walls | None, fast: sigsearch.Searcher | None) -> None:
        """Answer for grid, with the board's slots and walls; fast: the C code, None for Python's own loops."""
        self.grid, self.slots, self.walls, self.fast = grid, slots, walls, fast
        # obstacle (id) -> itself, so the id stays its own, and distances kept -> its cells
        self._fixed: dict[int, tuple[Obstacle, dict[Keep, array[int]]]] = {}
        self._measured: dict[tuple[Shape, Keep], array[int]] = {}   # see past_slots
        self._inside: dict[int, tuple[Polygon, array[int]]] = {}   # polygon (id) -> itself, so the id stays its own
        self._behind: dict[tuple[Shape, Apart, float], array[int]] = {}   # see other_side

    def within(self, shape: Shape, reach: float) -> array[int]:
        """Return Grid.cells_within(shape, reach); the C code may list a cell twice."""
        if self.fast is None:
            return array("I", self.grid.cells_within(shape, reach))
        match shape:
            case Circle(x, y, r):
                return self.fast.cover(array("d", (x, y, x, y, r + reach)))
            case Capsule(x1, y1, x2, y2, r):
                return self.fast.cover(array("d", (x1, y1, x2, y2, r + reach)))
            case Polygon(pts):   # its edges as capsules, and its inside
                edges = array("d", (v for a, b in pairwise((*pts, pts[0])) for v in (*a, *b, reach)))
                if id(shape) not in self._inside:
                    self._inside[id(shape)] = shape, array("I", self.grid.cells_within(shape, 0.0))
                return self.fast.cover(edges) + self._inside[id(shape)][1]

    def to_obstacle(self, ob: Obstacle, keep: Keep) -> array[int]:
        """Return the cells whose centre is closer than keep to a fixed obstacle of the board.

        They are kept, by the obstacle's id: the profiles ask the same few distances of each one again and again.
        """
        known = self._fixed.setdefault(id(ob), (ob, {}))[1]
        if keep not in known:
            cells = self.past_slots(ob.shape, keep)
            known[keep] = self.within(ob.shape, keep[0]) if cells is None else cells
        return known[keep]

    def with_margin(self, keep: Keep) -> Keep:
        """Return the distances for cell centres: a move between two free ones must keep keep; 0 stays 0."""
        reach, least = keep
        if reach <= 0:
            return 0.0, 0.0
        return round(reach + self.grid.spare(reach), 6), round(least + self.grid.spare(least), 6)

    def other_side(self, shape: Shape, need: Apart, half: float) -> array[int]:
        """Return the cells where a track with this half width is too close to shape on the other side of the board.

        That is where the way over the board's edge or through a cut-out is shorter than need (Walls.behind), along
        the surface or through the air. Behind a long straight wall, such as a slot's, only the cells on the board's
        side of it count.
        """
        walls, margin = self.walls, self.grid.margin
        if walls is None:
            return array("I")
        if (cells := self._behind.get((shape, need, half))) is None:
            found: set[int] = set()
            rest: list[Capsule] = []   # with the distance to keep as their half width
            along, air = need
            for keep, behind in (along, walls.behind(shape, along)), (air, walls.behind(shape, air, along)):
                for face, pieces in behind:
                    caps = [replace(p.line, r=math.hypot(keep - p.behind + half, margin)) for p in pieces]
                    if face.long < LONG_FACE:
                        rest += caps
                    else:
                        found.update(self._before(face, -half - margin, self._in_any(caps)))
            found.update(self._in_any(rest))
            if len(self._behind) >= MOST_MEASURED:
                self._behind.clear()
            cells = self._behind[shape, need, half] = array("I", sorted(found))
        return cells

    def _before(self, face: Face, least: float, cells: Iterable[int]) -> list[int]:
        """Return the cells whose centre is more than least (mm) on the board's side of a face.

        That is Face.side() of Grid.centre(), written out: it is asked of millions of cells.
        """
        x0, y0, cell, nx = self.grid.x0, self.grid.y0, self.grid.cell, self.grid.nx
        x, y, ux, uy = face.x, face.y, face.ux, face.uy
        return [c for c in cells
                if ux * (y0 + (c // nx + 0.5) * cell - y) - uy * (x0 + (c % nx + 0.5) * cell - x) > least]

    def _in_any(self, caps: Sequence[Capsule]) -> Iterable[int]:
        """Return the cells whose centre lies in one of some capsules, each once."""
        if self.fast:
            return self.fast.cover(array("d", (v for c in caps for v in (c.x1, c.y1, c.x2, c.y2, c.r))))
        return {i for c in caps for i in self.grid.cells_within(c, 0.0)}

    def past_slots(self, shape: Shape, keep: Keep) -> array[int] | None:
        """Return the cells whose centre is closer than keep to shape, a slot's way round counted; None: no slot near.

        Cells behind a slot are left out when the way round it is long enough and the air gap is kept. Grid.spare()
        holds for straight lines only, so there half a move is added to the distance kept instead. "There" is every
        cell a slot may hide and its neighbours: a move from any other cell ends where the straight line counts. A
        shape with very many sides (a filled zone) isn't measured that way: its cells all stay blocked.
        """
        reach, least = keep
        slots = self.slots
        if least >= reach or not slots.near(bbox(shape), reach):
            return None
        sides, r = core(shape)
        if len(sides) > MOST_SIDES:
            return None
        margin = self.grid.margin   # the plain gap again, then half a move:
        reach = math.sqrt(max(reach * reach - margin * margin, 0.0)) + margin
        if (cells := self._measured.get((shape, keep))) is None:
            ways = slots.start(sides, reach + r + BLOCK)
            step = self.grid.cell * 1.001   # a neighbour, whatever the rounding
            shadows = [(x0 - step, y0 - step, x1 + step, y1 + step) for x0, y0, x1, y1 in ways.shadows()]
            if self.fast:
                near = self.within(shape, least), self.within(shape, keep[0]), self.within(shape, reach)
                cells = self.fast.beside(ways, shadows, reach + r, near)
            else:
                cells = self._beside(shape, ways, shadows, reach, keep)
            if len(self._measured) >= MOST_MEASURED:
                self._measured.clear()
            self._measured[shape, keep] = cells
        return cells

    def _beside(self, shape: Shape, ways: Ways, shadows: Sequence[Edge], reach: float, keep: Keep) -> array[int]:
        """Return the cells for past_slots; twin of sig_beside in sigsearch.c."""
        blocked, straight = (set(self.grid.cells_within(shape, far)) for far in keep[::-1])
        cells, ask = array("I"), {}
        for c in self.grid.cells_within(shape, reach):
            x, y = self.grid.centre(c)
            if c in blocked:
                cells.append(c)
            elif any(x0 < x < x1 and y0 < y < y1 for x0, y0, x1, y1 in shadows):
                ask[c] = x, y
            elif c in straight:
                cells.append(c)
        within = ways.within([*ask.values()], reach + core(shape)[1])
        cells.extend(c for c, near in zip(ask, within, strict=True) if near)
        return cells
