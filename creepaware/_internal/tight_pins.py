"""Give the pins the grid can't reach a short straight track to a free cell (a stub).

Between the pins of an IC a track may fit by less than the grid's rounding, which then sees the pin walled in. The stub
is checked on exact distances; the search then starts and ends at its far end instead of on the pad.
"""
from __future__ import annotations

import math
from collections.abc import Iterable

from creepaware._internal import progress
from creepaware._internal.blocked_cells import BlockedCells
from creepaware._internal.board_model import Pad
from creepaware._internal.exact_check import track_break
from creepaware._internal.geometry import Capsule, Circle, bbox
from creepaware._internal.grid import FREE


def escape(blocked: BlockedCells, nets: Iterable[str]) -> None:
    """Give every SMD pad of nets that is walled in on the grid a stub to a free cell, where one fits."""
    nets = list(nets)
    total = blocked.profiles_for(nets)
    for net in nets:
        progress.say(f"preparing: set of distances {min(len(blocked.profiles) + 1, total)} of {total}")
        blocked.profile(net)   # all of them first: a stub is then marked in each
    for net in nets:
        for i in [] if blocked.whole(net) else blocked.pads_of.get(net, []):
            pad = blocked.board.pads[i]
            if i in blocked.stubs or len(pad.layers) != 1:
                continue
            if any(_roomy(blocked, net, on, cells) for on, cells in blocked.ends(i, net).items()):
                continue
            (layer,) = pad.layers
            cell = _stub(blocked, layer, pad)
            if cell is not None:
                blocked.add_stub(i, layer, cell)
                blocked.log(f"{net}: stub out of the tight pad {pad.ref} at ({pad.x:.1f}, {pad.y:.1f})")


def _roomy(blocked: BlockedCells, net: str, layer: int, cells: Iterable[int]) -> bool:
    """Return whether a track of net gets from cells to Settings.roomy cells of its layer, or to a free via spot."""
    prof, mine, nx = blocked.profile(net), (FREE, blocked.net_id[net]), blocked.grid.nx
    fixed, seen, roomy = prof.fixed[layer], set(cells), blocked.settings.roomy
    todo = list(seen)
    while todo:
        c = todo.pop()
        if len(seen) >= roomy or (prof.vfixed[c] in mine and prof.fixed[1 - layer][c] in mine):
            return True
        for d in (c - 1 if c % nx else -1, c + 1 if (c + 1) % nx else -1, c - nx, c + nx):
            if 0 <= d < blocked.grid.n and d not in seen and fixed[d] in mine:
                seen.add(d)
                todo.append(d)
    return False


def _stub(blocked: BlockedCells, layer: int, pad: Pad) -> int | None:
    """Return the best cell a straight track from the middle of pad may end in, or None."""
    grid, rules, net, board = blocked.grid, blocked.rules, pad.net, blocked.board
    fixed, half, far = blocked.profile(net).fixed[layer], rules.width(net) / 2, blocked.settings.escape_mm
    left, top, right, bottom = bbox(Circle(pad.x, pad.y, far))
    near = []   # the obstacles that can matter, once
    for ob in board.obstacles:
        keep = rules.inflate(net, ob, "track")
        x0, y0, x1, y1 = bbox(ob.shape)
        if x0 - keep < right and x1 + keep > left and y0 - keep < bottom and y1 + keep > top:
            near.append(ob)

    def cost(cell: int) -> tuple[float, int]:   # short, and straight out rather than at a slant
        x, y = grid.centre(cell)
        dx, dy = abs(x - pad.x), abs(y - pad.y)
        return math.hypot(dx, dy) + 2 * min(dx, dy), cell

    free = [c for c in grid.cells_within(Circle(pad.x, pad.y, 0.0), far) if fixed[c] in (FREE, blocked.net_id[net])]
    for cell in sorted(free, key=cost):
        line = Capsule(pad.x, pad.y, *grid.centre(cell), half)
        if (not any(track_break(rules, net, layer, line, ob, board) for ob in near)
                and _roomy(blocked, net, layer, [cell])):
            return cell
    return None
