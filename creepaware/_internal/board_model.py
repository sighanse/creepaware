"""The board as the router sees it: obstacles, pads, the rules it asks, and the routes it makes.

Nothing here knows KiCad: board_reader.py fills a Board from a KiCad file, router_rules.py answers as Rules. Standard
library only; lengths are in mm.
"""
from __future__ import annotations

import math
from array import array
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol, TypeAlias

from creepaware._internal.geometry import Box, Capsule, Circle, Shape, bbox, distance, ends_of
from creepaware._internal.slots import Slots
from creepaware._internal.walls import Walls

LAYERS = (0, 1)         # 0 top (F.Cu), 1 bottom (B.Cu)
LAID = ("track", "via")   # kinds of copper already on the board that can join pads (Island)
ROUTE_KINDS = ("track", "via", "hole")   # the copper a route is made of (BlockedCells.copper)
NOBODYS = frozenset({"edge", "keepout", "no_tracks", "no_vias", "no_pour"})   # obstacles that aren't copper or a hole
# Stand-in owner for a net's own obstacles when its profile is built: a name no board net has, so the rules give
# the gap another net would need. A net passes its own cells anyway (they carry its id), and two nets share a
# profile only when every inflation matches, so a poor guess costs sharing, never correctness.
TWIN = "\x00twin"
BUCKET = 5.0            # mm, bucket size of the final check's obstacle index (exact_check.check)


@dataclass(frozen=True, slots=True)
class Obstacle:
    """Copper or a no-go area on some layers.

    kind: "pad" (surface-mount), "pad_tht", "pad_edge" (an edge connector's), "pad_npth" (not plated), "track", "via",
    "hole" (a drill: kept from by the hole gap), "npth" (an unplated one), "edge" (a board edge or slot outline),
    "zone", "drawing" (on copper), "mask" (an opening in the solder mask, where copper lies bare), or a rule area:
    "keepout" (no copper at all), "no_tracks", "no_vias" or "no_pour" (just that). net "" means no net. pad: the pad's
    index in Board.pads, for pads. clearance: the gap (mm) set on the pad itself, for other nets. opening: how far
    (mm) its opening in the solder mask reaches past the copper, which lies bare there.
    """

    net: str
    layers: frozenset[int]
    shape: Shape
    kind: str = "pad"
    ref: str = ""
    pad: int = -1
    clearance: float = 0.0
    opening: float = 0.0


@dataclass(frozen=True, slots=True)
class Pad:
    """A pad a route may start or end in: its net, layers, copper shape, centre and whether it is through-hole.

    inside: its copper where shape is a simpler one round it (rounded corners); what ends there touches it for sure.
    """

    net: str
    layers: frozenset[int]
    shape: Shape
    x: float
    y: float
    ref: str = ""
    tht: bool = False
    name: str = ""      # pad number in its footprint ("15"), for reports
    inside: Shape | None = None

    def holds(self, x: float, y: float) -> bool:
        """Return whether a point lies on the pad's copper."""
        return distance(self.inside or self.shape, x, y) <= 0


Apart = tuple[float, float]     # mm between copper on the two sides of the board: on the surface, and through the air


class Rules(Protocol):
    """What the router needs to know about sizes and gaps; router_rules.py implements it from kicad_rules.

    inflate(net, obstacle, mover): how far (mm) the centre of a mover ("track" or "via") of net must stay from
    obstacle's shape: half the mover's size plus the gap the pair needs. 0 or less: no restriction (same net).
    It may depend on the obstacle's net, kind, ref and drill, never on where its shape lies or how long it is.
    Optional, outside the protocol: via_keep(net, obstacle), how far (mm) a via centre of net keeps from obstacle
    even when it is the net's own (no via in an SMD pad, the gaps between two holes and from a hole to a ring);
    without it none is kept.
    air(net, obstacle, mover), inflate() without creepage: enough where the way round a slot is long enough for
    inflate(); without it a slot is no help. same_kind(obstacle), a value two obstacles share only when all of these
    give the same answer for both, whatever the net: one of them is then asked instead of hundreds.
    creepage(net, obstacle): the way (mm) along the surface a track of net keeps from obstacle's copper, asked for
    copper on the other side of the board (Board.walls); without it the two sides don't matter to each other.
    clearance(net, obstacle): the same through the air; without it only the way along the surface counts.
    """

    def width(self, net: str) -> float:
        """Return the track width (mm) of net."""
        ...

    def via(self, net: str) -> tuple[float, float]:
        """Return (diameter, drill) of net's vias in mm."""
        ...

    def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return the distance (mm) a mover's centre must keep from obstacle (see the class docstring)."""
        ...


def via_keep(rules: Rules, net: str, obstacle: Obstacle) -> float:
    """Return rules.via_keep(net, obstacle) (see Rules), 0 for rules without it."""
    keep = getattr(rules, "via_keep", None)
    return float(keep(net, obstacle)) if keep is not None else 0.0


def air(rules: Rules, net: str, obstacle: Obstacle, mover: str) -> float:
    """Return rules.air(net, obstacle, mover) (see Rules), inflate() for rules without it."""
    keep = getattr(rules, "air", None)
    return float(keep(net, obstacle, mover)) if keep is not None else rules.inflate(net, obstacle, mover)


def creepage(rules: Rules, net: str, obstacle: Obstacle) -> float:
    """Return rules.creepage(net, obstacle) (see Rules), 0 for rules without it."""
    ask = getattr(rules, "creepage", None)
    return float(ask(net, obstacle)) if ask is not None else 0.0


def apart(rules: Rules, net: str, obstacle: Obstacle) -> Apart:
    """Return what a track of net keeps from an obstacle's copper on the other side of the board."""
    ask = getattr(rules, "clearance", None)
    return creepage(rules, net, obstacle), float(ask(net, obstacle)) if ask is not None else 0.0


def drill_of(ob: Obstacle) -> float:
    """Return the diameter (mm, 4 decimals) of a drill obstacle (rules may depend on it), 0 for others."""
    return round(2 * ob.shape.r, 4) if ob.kind in ("hole", "npth") and isinstance(ob.shape, Circle) else 0.0


def one_of_each(obstacles: Iterable[Obstacle]) -> list[Obstacle]:
    """Return one obstacle of each kind that rules can tell apart (see Rules.inflate)."""
    return list({(ob.net, ob.kind, ob.ref, drill_of(ob), ob.clearance, ob.opening): ob for ob in obstacles}.values())


def is_own(net: str, ob: Obstacle) -> bool:
    """Return True if ob is copper or a hole of net itself; an edge or a no-go area is nobody's."""
    return ob.net == net and ob.kind not in NOBODYS


def foreign(net: str, ob: Obstacle) -> Obstacle:
    """Return ob as another net's (TWIN) where it is net's own copper."""
    return replace(ob, net=TWIN) if is_own(net, ob) else ob


@dataclass
class Board:
    """The routing area (x0, y0, x1, y1 in mm), the fixed obstacles and the pads.

    slots: what a way along the surface must go round; walls: where it may go on to the other side of the board
    (None: that isn't looked at). rim: the sides of the board's outline, without those of its cut-outs.
    """

    area: Box
    obstacles: list[Obstacle]
    pads: list[Pad]
    slots: Slots = field(default_factory=Slots)
    walls: Walls | None = None
    rim: Sequence[Shape] = ()


Keep = tuple[float, float]      # how far a centre keeps off (mm): along the surface, and through the air


# per ROUTE_KINDS: how far track and via centres keep off, and what tracks on the other side of the board keep
Gaps = tuple[tuple[Keep, Keep, Apart | None], ...]


# Cells, each once: track centres per layer, via centres. As text: Python 3.11 can't run array[int]
Covered: TypeAlias = "tuple[list[array[int]], array[int]]"


@dataclass
class Route:
    """The copper of one net: tracks (layer, Capsule) and vias (Circle of the via's copper).

    joined: indices of Board.pads the route connects; open: pads of the net it could not reach.
    """

    net: str
    tracks: list[tuple[int, Capsule]] = field(default_factory=list)
    vias: list[Circle] = field(default_factory=list)
    joined: set[int] = field(default_factory=set)
    open: list[int] = field(default_factory=list)
    # cells the copper blocks, by the distances kept and half the tracks' width: a route put back isn't measured again
    cells: dict[tuple[Gaps, float], Covered] = field(default_factory=dict, repr=False, compare=False)
    path: list[tuple[int, int]] = field(default_factory=list, repr=False)   # (layer, cell) of every search path


class Buckets:
    """Obstacles filed by the square buckets their bounding boxes touch, for near-neighbour queries.

    Bucket numbers are clamped to the area's: a shape far off the board (a stray zone, a bad coordinate) is
    filed in the edge buckets instead of millions of empty ones. Clamping keeps the order of intervals, so two
    ranges that overlap still share a bucket and no obstacle within reach is missed.
    """

    def __init__(self, obstacles: Sequence[Obstacle], area: Box,
                 size: float = BUCKET) -> None:
        """File obstacles; raise ValueError for one whose coordinates aren't finite."""
        self.size = size
        self.lo = (math.floor(area[0] / size), math.floor(area[1] / size))
        self.hi = (math.floor(area[2] / size), math.floor(area[3] / size))
        self.obs = list(obstacles)
        self.boxes = [bbox(ob.shape) for ob in self.obs]
        self.buckets: dict[tuple[int, int], list[int]] = {}
        for k, box in enumerate(self.boxes):
            if not all(math.isfinite(v) for v in box):
                raise ValueError(f"{self.obs[k].kind} {self.obs[k].ref or self.obs[k].net}: coordinates not finite")
            for key in self._keys(box, 0.0):
                self.buckets.setdefault(key, []).append(k)

    def _keys(self, box: Box, grow: float) -> Iterator[tuple[int, int]]:
        """Yield the (clamped) buckets a box grown by grow touches."""
        x0, y0, x1, y1 = box

        def span(a: float, b: float, axis: int) -> range:
            lo, hi = self.lo[axis], self.hi[axis]
            first = min(max(math.floor((a - grow) / self.size), lo), hi)
            return range(first, min(max(math.floor((b + grow) / self.size), lo), hi) + 1)

        for bx in span(x0, x1, 0):
            for by in span(y0, y1, 1):
                yield bx, by

    def around(self, box: Box, reach: float) -> list[Obstacle]:
        """Return each obstacle whose bounding box comes within reach of box, once, in input order."""
        x0, y0, x1, y1 = box
        hits: set[int] = set()
        for key in self._keys(box, reach):
            hits.update(self.buckets.get(key, ()))
        out = []
        for k in sorted(hits):
            a0, b0, a1, b1 = self.boxes[k]
            if a0 - reach <= x1 and x0 <= a1 + reach and b0 - reach <= y1 and y0 <= b1 + reach:
                out.append(self.obs[k])
        return out


@dataclass(frozen=True, slots=True)
class Island:
    """Tracks and vias already on the board that hang together, and the pads (indices of Board.pads) they lead to."""

    pads: tuple[int, ...]
    laid: tuple[Obstacle, ...]


def islands(board: Board) -> list[Island]:
    """Return the drawn copper of every net, by what hangs together; a loose piece leads to no pad.

    As in KiCad two things are joined where the end of a track or the middle of a via or pad lies in the other. Tracks
    that only cross or overlap don't count, nor do pours: tracks laid later may cut them.
    """
    laid = [ob for ob in board.obstacles if ob.kind in LAID and ob.net]
    if not laid:
        return []
    nets = {ob.net for ob in laid}
    pads = [i for i, p in enumerate(board.pads) if p.net in nets]
    things = [*(Obstacle(p.net, p.layers, p.inside or p.shape, "pad", pad=i) for i in pads for p in [board.pads[i]]),
              *laid]
    ends = [[(board.pads[ob.pad].x, board.pads[ob.pad].y)] if ob.kind == "pad" else ends_of(ob.shape) for ob in things]
    number = {id(ob): k for k, ob in enumerate(things)}
    root = list(range(len(things)))

    def top(k: int) -> int:
        while root[k] != k:
            root[k] = root[root[k]]
            k = root[k]
        return k

    near = Buckets(things, board.area)
    for k in range(len(pads), len(things)):   # a pad joins another pad only over a track or via
        ob = things[k]
        for other in near.around(bbox(ob.shape), 0.0):
            m = number[id(other)]
            if (other.net == ob.net and other.layers & ob.layers and top(m) != top(k)
                    and (any(distance(other.shape, *p) <= 0 for p in ends[k])
                         or any(distance(ob.shape, *p) <= 0 for p in ends[m]))):
                root[max(top(m), top(k))] = min(top(m), top(k))
    groups: dict[int, list[Obstacle]] = {}
    for k, ob in enumerate(things):
        groups.setdefault(top(k), []).append(ob)
    return [Island(tuple(ob.pad for ob in group if ob.kind == "pad"), tuple(ob for ob in group if ob.kind != "pad"))
            for group in groups.values() if group[-1].kind != "pad"]   # the pads come first
