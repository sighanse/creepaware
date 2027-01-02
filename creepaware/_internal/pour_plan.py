"""Plan a pour on the router's grid: which cells become copper, and where its stitching vias stand. No KiCad in here.

The router says where copper of the net may stand (BlockedCells.pour_cells: clearance, creepage, edge and rule areas).
plan() drops what lies outside the board and pieces that reach no pad, track or via of the net, and joins the two sides
with vias: one in about every square of the pitch, and one more for a piece they miss.
"""
from __future__ import annotations

import math
from array import array
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from creepaware._internal.board_model import LAID, LAYERS, Obstacle, via_keep
from creepaware._internal.geometry import Circle, Polygon
from creepaware._internal.grid import Grid
from creepaware._internal.sigroute import Router

PAD_GAP = 0.5      # mm from a stitching via's ring to a pad of its own net: past the gap its thermal spokes cross
MIN_PIECE = 1.0    # mm2, a smaller piece of copper is left out

Run = tuple[int, int, int]   # first column, last column + 1, row


@dataclass(frozen=True)
class Plan:
    """A pour on the grid."""

    cells: list[bytes]    # per layer, 1 where copper stands
    vias: list[int]       # cells of the stitching vias
    missed: list[int]     # the net's pads (index) with no copper of the pour on them


@dataclass(frozen=True)
class Within:
    """The cells a pour has to stay in, besides the board."""

    copper: Sequence[bytes]    # per layer, 1 where a neck of it lies inside
    via: bytes                 # 1 where a stitching via lies inside on both sides


class Places:
    """Cells on a grid, to ask whether one is too near to another: squares as wide as the longest distance asked."""

    def __init__(self, nx: int, most: float) -> None:
        """Start empty. most: the longest distance (in cells) near() will be asked."""
        self.nx, self.side = nx, max(1, math.ceil(most))
        self.boxes: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)

    def add(self, cell: int) -> None:
        """Take a cell in."""
        j, i = divmod(cell, self.nx)
        self.boxes[i // self.side, j // self.side].append((i, j))

    def near(self, cell: int, apart: float) -> bool:
        """Return whether a cell taken in is closer than apart (in cells) to this one."""
        j, i = divmod(cell, self.nx)
        a, b = i // self.side, j // self.side
        return any(math.hypot(i - x, j - y) < apart for m in (a - 1, a, a + 1) for n in (b - 1, b, b + 1)
                   for x, y in self.boxes.get((m, n), ()))


class Joined:
    """Numbered things in groups that grow together."""

    def __init__(self, count: int) -> None:
        """Start with every thing alone."""
        self.up = list(range(count))

    def root(self, k: int) -> int:
        """Return the thing that stands for k's group."""
        while self.up[k] != k:
            self.up[k] = self.up[self.up[k]]
            k = self.up[k]
        return k

    def join(self, a: int, b: int) -> None:
        """Make the groups of a and b one."""
        self.up[self.root(a)] = self.root(b)


def runs(cells: bytes, nx: int) -> list[Run]:
    """Return the cells that are 1 as horizontal runs, row by row."""
    out: list[Run] = []
    for j in range(len(cells) // nx):
        row = cells[j * nx:(j + 1) * nx]
        i = row.find(1)
        while i >= 0:
            end = row.find(0, i)
            end = nx if end < 0 else end
            out.append((i, end, j))
            i = row.find(1, end)
    return out


def label(cells: bytes, nx: int) -> tuple[array[int], list[int]]:
    """Return the piece number of every cell that is 1 (-1 elsewhere) and the cell count per piece (diagonals join)."""
    found = runs(cells, nx)
    same = Joined(len(found))
    rows: dict[int, list[int]] = defaultdict(list)
    for k, (_first, _end, j) in enumerate(found):
        rows[j].append(k)
    for j, row in rows.items():
        above, m = rows.get(j - 1, []), 0
        for k in row:
            first, end, _j = found[k]
            while m < len(above) and found[above[m]][1] < first:
                m += 1
            n = m   # the last run that touches this one may touch the next one too
            while n < len(above) and found[above[n]][0] <= end:
                same.join(k, above[n])
                n += 1
    number: dict[int, int] = {}
    size: list[int] = []
    out = array("i", [-1]) * len(cells)
    for k, (first, end, j) in enumerate(found):
        n = number.setdefault(same.root(k), len(number))
        if n == len(size):
            size.append(0)
        size[n] += end - first
        out[j * nx + first:j * nx + end] = array("i", [n]) * (end - first)
    return out, size


def whole(cells: bytes, nx: int, radius: float) -> bytes:
    """Return the cells round which every cell that a disc of radius (in cells) touches is 1 too."""
    k = math.ceil(radius + 0.5)
    wide = nx + k   # an empty margin after each row: a shift sideways never reaches the next one
    padded = b"".join(cells[c:c + nx] + bytes(k) for c in range(0, len(cells), nx))
    all_free = out = int.from_bytes(padded, "little")
    for dj in range(-k, k + 1):
        for di in range(-k, k + 1):
            if math.hypot(max(abs(di) - 0.5, 0.0), max(abs(dj) - 0.5, 0.0)) < radius:
                off = 8 * (dj * wide + di)
                out &= all_free >> off if off >= 0 else all_free << -off
    found = out.to_bytes(len(padded), "little")
    return b"".join(found[c:c + nx] for c in range(0, len(found), wide))


def stitches(cells: bytes, nx: int, step: int) -> list[int]:
    """Return one cell that is 1 per square of step x step cells: the one nearest its middle."""
    best: dict[tuple[int, int], tuple[float, int]] = {}
    middle = (step - 1) / 2
    c = cells.find(1)
    while c >= 0:
        j, i = divmod(c, nx)
        off = (i % step - middle) ** 2 + (j % step - middle) ** 2
        key = j // step, i // step
        if key not in best or (off, c) < best[key]:
            best[key] = off, c
        c = cells.find(1, c + 1)
    return sorted(c for _off, c in best.values())


def both(*masks: bytes) -> bytes:
    """Return the cells that are 1 in every mask."""
    out = int.from_bytes(masks[0], "little")
    for mask in masks[1:]:
        out &= int.from_bytes(mask, "little")
    return out.to_bytes(len(masks[0]), "little")


def without(cells: bytes, gone: Iterable[int]) -> bytes:
    """Return cells with those of gone set to 0."""
    out = bytearray(cells)
    for c in gone:
        out[c] = 0
    return bytes(out)


def on_board(grid: Grid, rings: Sequence[Polygon]) -> bytes:
    """Return the cells whose centre is on the board; rings: its outline, then its cut-outs."""
    out = bytearray(grid.n)
    for c in grid.cells_within(rings[0], 0.0):
        out[c] = 1
    return without(bytes(out), (c for ring in rings[1:] for c in grid.cells_within(ring, 0.0)))


def tie(copper: Sequence[bytes], via: bytes, neat: bytes, nx: int, spacing: tuple[float, float],
        old: Iterable[int]) -> list[int]:
    """Return the cells of the stitching vias, in order.

    copper: per layer, 1 where the pour stands. via: 1 where a via may stand. neat: 1 where its ring lies wholly in the
    pour; the others serve only pieces that no neat one joins. spacing: the pitch and the least distance between two
    vias, in cells. old: the cells of the net's vias on the board, which count as stitches.
    """
    pitch, least = spacing
    maps = [label(c, nx)[0] for c in copper]
    room = both(via, *copper)
    chosen = Places(nx, max(pitch, least))
    seen: set[tuple[int, int]] = set()
    out: list[int] = []

    def ends(c: int) -> set[tuple[int, int]]:
        return {(layer, pieces[c]) for layer, pieces in enumerate(maps)}

    for c in old:
        chosen.add(c)
        seen |= ends(c)

    def take(c: int, apart: float) -> None:
        if not chosen.near(c, max(apart, least)):
            chosen.add(c)
            seen.update(ends(c))
            out.append(c)

    for c in stitches(both(room, neat), nx, max(1, round(pitch))):
        take(c, pitch / 2)
    for cells in (both(room, neat), room):
        c = cells.find(1)
        while c >= 0:
            if not ends(c) <= seen:
                take(c, 0.0)
            c = cells.find(1, c + 1)
    return sorted(out)


def anchored(copper: Sequence[bytes], nx: int, small: float, vias: Iterable[int],
             anchors: Iterable[Sequence[Iterable[int]]]) -> tuple[list[bytes], list[int]]:
    """Return copper without the pieces under `small` cells and those that vias tie to no anchor, and the vias kept.

    An anchor is the cells per layer of one pad, track or via of the net.
    """
    maps, sizes = zip(*(label(c, nx) for c in copper), strict=True)
    start = [0, len(sizes[0])]
    size = [*sizes[0], *sizes[1]]
    same = Joined(len(size))

    def piece(layer: int, c: int) -> int | None:
        n = maps[layer][c]
        return None if n < 0 or size[start[layer] + n] < small else start[layer] + n

    vias = list(vias)
    for c in vias:
        top, bottom = (piece(layer, c) for layer in LAYERS)
        if top is not None and bottom is not None:
            same.join(top, bottom)
    held = []
    for anchor in anchors:
        hit = [n for layer, cells in zip(LAYERS, anchor, strict=True) for c in cells
               if (n := piece(layer, c)) is not None]
        for n in hit[1:]:
            same.join(n, hit[0])
        held += hit[:1]
    alive = {same.root(n) for n in held}
    stays = [size[n] >= small and same.root(n) in alive for n in range(len(size))]
    kept = [bytes(1 if n >= 0 and stays[first + n] else 0 for n in pieces)
            for pieces, first in zip(maps, start, strict=True)]
    return kept, [c for c in vias if all(k[c] for k in kept)]


def _anchors(router: Router, net: str, laid: Iterable[Obstacle]) -> Iterator[list[Iterable[int]]]:
    """Yield the cells per layer of every pad of net and of each of its tracks and vias (laid)."""
    for i in router.pads_of.get(net, []):
        cells = router.pad_cells(i, net)
        yield [cells.get(layer, ()) for layer in LAYERS]
    for ob in laid:
        inside = router.grid.cells_within(ob.shape, 0.0)
        yield [inside if layer in ob.layers else () for layer in LAYERS]


def via_spacing(router: Router, net: str) -> float:
    """Return how far apart (mm) the middles of two vias of net must stand: by the rules, with the rings apart."""
    ring, hole = (size / 2 for size in router.rules.via(net))
    keeps = [size + via_keep(router.rules, net, Obstacle(net, frozenset(LAYERS), Circle(0.0, 0.0, size), kind))
             for size, kind in ((ring, "via"), (hole, "hole"))]
    return max(2 * ring, *keeps)


def plan(router: Router, net: str, rings: Sequence[Polygon], pitch: float, within: Within | None = None) -> Plan:
    """Return a pour of net round everything on the router's board, joined by a via about every pitch (mm).

    rings: the board's outline, then its cut-outs. within: where the pour has to stay, if not everywhere. Its narrowest
    neck is as wide as the net's tracks.
    """
    grid, nx, rules = router.grid, router.grid.nx, router.rules
    own = [ob for ob in router.board.obstacles if ob.net == net]
    copper, via = router.plane_cells(net)
    inside = on_board(grid, rings)
    copper = [both(c, inside) for c in copper]
    ring = rules.via(net)[0] / 2
    near_pads = (c for ob in own if ob.kind.startswith("pad") for c in grid.cells_within(ob.shape, ring + PAD_GAP))
    via = both(without(via, near_pads), inside)
    if within is not None:
        copper, via = [both(c, w) for c, w in zip(copper, within.copper, strict=True)], both(via, within.via)
    neat = both(*(whole(c, nx, (ring - grown(router, net)) / grid.cell) for c in copper))
    laid = [ob for ob in own if ob.kind in LAID]
    old = [grid.nearest(ob.shape.x, ob.shape.y) for ob in laid if ob.kind == "via" and isinstance(ob.shape, Circle)]
    vias = tie(copper, via, neat, nx, (pitch / grid.cell, via_spacing(router, net) / grid.cell), old)
    kept, vias = anchored(copper, nx, MIN_PIECE / grid.cell ** 2, vias, _anchors(router, net, laid))
    missed = [i for i in router.pads_of.get(net, [])
              if not any(kept[layer][c] for layer, cells in router.pad_cells(i, net).items() for c in cells)]
    return Plan(kept, vias, missed)


def grown(router: Router, net: str) -> float:
    """Return how far (mm) copper may reach past the squares of its cells.

    A cell is free when a track of net may have its middle there. A square that reaches this much further still lies
    inside the round end of that track, corners included.
    """
    return max(0.0, router.rules.width(net) / 2 / math.sqrt(2) - router.grid.cell / 2)
