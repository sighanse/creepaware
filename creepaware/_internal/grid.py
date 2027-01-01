"""The router's grid: which cells lie near a shape, who blocks each cell, and what a flood fill reaches.

Cells are counted row by row from the top left; a set of cells is an array or a bit mask over a whole layer. Standard
library only; lengths are in mm.
"""
from __future__ import annotations

import math
import sys
from array import array
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from creepaware._internal.geometry import Box, Capsule, Circle, Pt, Shape

MAX_CELLS = 40_000_000  # grid cells per layer: a 1.2 m square board at 0.2 mm; more is a broken file or a bad grid step
FILL_LEVELS = 8         # Fill: doubling steps per sweep, so one sweep fills straight runs of up to 255 cells
FREE = 0
MULTI = 0xFFFF          # cell blocked by more than one net, or by something with no net (edge, keep-out)
DIRS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
SQRT2 = math.sqrt(2)
_ZERO = bytes([1]) + bytes(255)            # translate(): 1 where a byte is 0
_DIGIT = b"0" + b"1" * 255                 # translate(): the binary digit of "not 0"


class Grid:
    """Cell indexing over the routing area."""

    def __init__(self, area: Box, cell: float) -> None:
        """Lay cells of `cell` mm over area (x0, y0, x1, y1); raise ValueError on a bad area or too many cells."""
        if not all(math.isfinite(v) for v in (*area, cell)) or cell <= 0 or area[2] < area[0] or area[3] < area[1]:
            raise ValueError(f"bad routing area {area} or cell {cell}")
        self.x0, self.y0 = area[0], area[1]
        self.cell = cell
        self.nx = max(1, math.ceil((area[2] - area[0]) / cell))
        self.ny = max(1, math.ceil((area[3] - area[1]) / cell))
        self.n = self.nx * self.ny
        if self.n > MAX_CELLS:   # after rounding up: a long board of no height has cells too
            raise ValueError(f"routing area {area} at {cell} mm is over {MAX_CELLS} cells")
        self.margin = cell * math.sqrt(2) / 2   # half the longest move: no point of a move is further from a centre

    def spare(self, keep: float) -> float:
        """Return how much further than keep (mm) two cell centres must stay for the move between them to keep it.

        The point of a move nearest to something is at worst halfway, half a move from both centres: with those at
        r from it, it is sqrt(r^2 - margin^2) away or more (Pythagoras). Far less than margin, unless keep is tiny.
        """
        return math.hypot(keep, self.margin) - keep

    def centre(self, idx: int) -> Pt:
        """Return the board position (mm) of a cell's centre."""
        iy, ix = divmod(idx, self.nx)
        return self.x0 + (ix + 0.5) * self.cell, self.y0 + (iy + 0.5) * self.cell

    def nearest(self, x: float, y: float) -> int:
        """Return the cell containing (or nearest to) a board position."""
        ix = min(self.nx - 1, max(0, int((x - self.x0) / self.cell)))
        iy = min(self.ny - 1, max(0, int((y - self.y0) / self.cell)))
        return iy * self.nx + ix

    def beside(self, x: float, y: float) -> list[int]:
        """Return the cell at a board position and those round it.

        Where a place is too close to some copper, so is the centre of one of these cells with spare() added: the
        place lies in the square between four of them. The nearest centre alone doesn't tell.
        """
        iy, ix = divmod(self.nearest(x, y), self.nx)
        return [ky * self.nx + kx for ky in range(max(0, iy - 1), min(self.ny, iy + 2))
                for kx in range(max(0, ix - 1), min(self.nx, ix + 2))]

    def cells_within(self, shape: Shape, reach: float) -> list[int]:
        """Return the cells whose centre is closer than reach to shape (inside counts), in order, each once.

        Worked out a row at a time: a row cuts a circle or capsule in one interval, a polygon in its inside
        intervals plus those of its edges (capsules of radius reach). A centre at exactly reach is not in.
        """
        rows: dict[int, list[tuple[int, int]]] = {}
        if isinstance(shape, Circle):
            self._capsule_rows(Capsule(shape.x, shape.y, shape.x, shape.y, shape.r), reach, rows)
        elif isinstance(shape, Capsule):
            self._capsule_rows(shape, reach, rows)
        else:
            edges = list(pairwise((*shape.pts, shape.pts[0])))
            if reach > 0:
                for (ax, ay), (bx, by) in edges:
                    self._capsule_rows(Capsule(ax, ay, bx, by, 0.0), reach, rows)
            crossed: dict[int, list[float]] = {}   # row -> where the outline crosses its middle
            for (xa, ya), (xb, yb) in edges:
                for iy in self._row_range(min(ya, yb), max(ya, yb)):
                    py = self.y0 + (iy + 0.5) * self.cell
                    if (ya > py) != (yb > py):
                        crossed.setdefault(iy, []).append(xa + (py - ya) * (xb - xa) / (yb - ya))
            for iy, at in crossed.items():
                xs = sorted(at)
                for left, right in zip(xs[0::2], xs[1::2], strict=False):   # inside between crossings 1-2, 3-4, ...
                    self._span(iy, left, right, rows)
        out: list[int] = []
        for iy in sorted(rows):
            base, done = iy * self.nx, 0
            for i0, i1 in sorted(rows[iy]):   # overlapping spans of one row merged
                if i1 > (i0 := max(i0, done)):
                    out.extend(range(base + i0, base + i1))
                    done = i1
        return out

    def _row_range(self, y0: float, y1: float) -> range:
        """Return the rows whose centres can lie between y0 and y1 (clipped to the grid)."""
        c = self.cell
        return range(max(0, math.floor((y0 - self.y0) / c - 0.5)), min(self.ny - 1, math.ceil((y1 - self.y0) / c)) + 1)

    def _span(self, iy: int, left: float, right: float, rows: dict[int, list[tuple[int, int]]]) -> None:
        """Add to rows[iy] the cells (first, end) whose centres lie strictly between left and right (mm)."""
        c = self.cell   # 1e-9 cells: rounding must not decide whether a centre on the limit is in
        i0 = max(0, math.floor((left - self.x0) / c - 0.5 + 1e-9) + 1)
        i1 = min(self.nx, math.ceil((right - self.x0) / c - 0.5 - 1e-9))
        if i1 > i0:
            rows.setdefault(iy, []).append((i0, i1))

    def _capsule_rows(self, cap: Capsule, reach: float, rows: dict[int, list[tuple[int, int]]]) -> None:
        """Add the row intervals of the points closer than reach to cap (a convex outline: one interval a row).

        sig_cover in sigsearch.c is the fast twin of this and _span: change them together.
        """
        r = cap.r + reach
        if r <= 0:
            return
        dx, dy = cap.x2 - cap.x1, cap.y2 - cap.y1
        length = math.sqrt(dx * dx + dy * dy)   # not hypot(): its last digit differs between Python and C
        sides: list[Box] = []   # the two long sides; the ends are the discs below
        if length > 0 and cap.y1 != cap.y2:
            ox, oy = (cap.y1 - cap.y2) / length * r, (cap.x2 - cap.x1) / length * r
            sides = [(cap.x1 + k * ox, cap.y1 + k * oy, cap.x2 + k * ox, cap.y2 + k * oy) for k in (1, -1)]
        for iy in self._row_range(min(cap.y1, cap.y2) - r, max(cap.y1, cap.y2) + r):
            py = self.y0 + (iy + 0.5) * self.cell
            left, right = math.inf, -math.inf
            for x, y in ((cap.x1, cap.y1), (cap.x2, cap.y2)):
                if (h2 := r * r - (py - y) * (py - y)) > 0:
                    h = math.sqrt(h2)
                    left, right = min(left, x - h), max(right, x + h)
            for ax, ay, bx, by in sides:
                if min(ay, by) <= py <= max(ay, by):
                    x = ax + (py - ay) * (bx - ax) / (by - ay)
                    left, right = min(left, x), max(right, x)
            if right > left:
                self._span(iy, left, right, rows)


def mark_cells(cells: array[int], idxs: Iterable[int], owner: int) -> None:
    """Record owner as a blocker of idxs (FREE -> owner; a second, different owner -> MULTI)."""
    for i in idxs:
        v = cells[i]
        if v == FREE:
            cells[i] = owner
        elif v != owner:
            cells[i] = MULTI


def count_cells(cells: array[int], idxs: Iterable[int], step: int) -> None:
    """Add step to the occupancy of idxs (each cell listed once per route)."""
    for i in idxs:
        cells[i] += step


def cells_equal(cells: array[int], value: int) -> int:
    """Return an int with byte i set to 1 where cells[i] == value (whole-array arithmetic, no Python loop)."""
    n = len(cells)
    diff = int.from_bytes(cells.tobytes(), "little") ^ int.from_bytes(value.to_bytes(2, sys.byteorder) * n, "little")
    raw = diff.to_bytes(2 * n, "little")
    either = int.from_bytes(raw[::2], "little") | int.from_bytes(raw[1::2], "little")
    return int.from_bytes(either.to_bytes(n, "little").translate(_ZERO), "little")


class Fill:
    """Flood fill over both layers with whole-board bit masks: what a track of one net can reach.

    A board layer is one int: cell (ix, iy) at bit iy * (nx + 1) + ix, the spare column keeping a sideways shift
    out of the next row. Each sweep runs along whole rows and columns by doubling shifts, then takes one diagonal
    step and the layer changes, so a fill needs about as many sweeps as its longest path has bends.
    """

    def __init__(self, nx: int, walk: Sequence[bytes], via: bytes, tht: Iterable[int]) -> None:
        """Take the enterable cells per layer and the via cells (byte not 0), and the cells changing layer freely."""
        self.nx, self.stride = nx, nx + 1
        self.free = [self.bits(w) for w in walk]
        v, t = self.bits(via), self.cells(tht, len(via))
        self.change = [t | (v & self.free[1]), t | (v & self.free[0])]   # from layer 0 to 1, from 1 to 0
        self.runs: list[list[tuple[int, int, int]]] = []   # per layer: (shift, cells a left shift, a right shift fills)
        for free in self.free:
            runs = []
            for unit in (1, self.stride):
                up = down = free
                for k in range(FILL_LEVELS):
                    step = unit << k
                    runs.append((step, up, down))
                    up, down = up & (up << step), down & (down >> step)
            self.runs.append(runs)

    def bits(self, cells: bytes) -> int:
        """Return one byte per cell as the bit mask of the cells that are not 0."""
        digits = cells.translate(_DIGIT)
        return int(b"0".join(digits[i:i + self.nx] for i in range(0, len(digits), self.nx))[::-1], 2)

    def cells(self, idxs: Iterable[int], n: int) -> int:
        """Return the bit mask of a few cells of an n-cell layer."""
        marks = bytearray(n // self.nx * self.stride // 8 + 1)
        for i in idxs:
            row, column = divmod(i, self.nx)
            at = row * self.stride + column   # as bits() has it: each row ends with an empty cell
            marks[at >> 3] |= 1 << (at & 7)
        return int.from_bytes(marks, "little")

    def reach(self, start: Sequence[int], goal: Sequence[int] = (0, 0)) -> list[int]:
        """Return the cells per layer reached from start (its own cells need not be free), or stop at goal."""
        x, diagonals = list(start), (self.stride - 1, self.stride + 1)
        while not any(a & b for a, b in zip(x, goal, strict=True)):
            before = tuple(x)
            for layer, free in enumerate(self.free):
                v = x[layer]
                for step, up, down in self.runs[layer]:
                    v |= (up & (v << step)) | (down & (v >> step))
                for step in diagonals:
                    v |= free & ((v << step) | (v >> step))
                x[layer] = v
            x = [x[0] | (x[1] & self.change[1]), x[1] | (x[0] & self.change[0])]
            if tuple(x) == before:
                break
        return x


def blank(n: int) -> array[int]:
    """Return n FREE cells."""
    return array("H", bytes(2 * n))


@dataclass
class Profile:
    """Blocked cells for one group of nets with the same sizes and gaps, seen from its first net rep.

    fixed[layer], vfixed: per-cell owner (FREE, a net id or MULTI) for track and via centres, from the fixed
    obstacles. occ[layer], vocc: how many routes keep track and via centres off each cell; a net's own route
    counts too (BlockedCells._alone leaves it out), so putting a route on or taking it off touches only its own cells.
    """

    rep: str
    fixed: list[array[int]]
    vfixed: array[int]
    occ: list[array[int]]
    vocc: array[int]
    pad_cells: dict[int, dict[int, list[int]]] = field(default_factory=dict)
    open: dict[int, tuple[list[int], int]] = field(default_factory=dict)   # net id -> cells free of others
    hist: list[array[float]] = field(default_factory=list)   # negotiate(): the congestion history of the cells
    vhist: array[float] = field(default_factory=lambda: array("f"))
