"""Say why the router left a pad open: what stands in the way, where, how much room there is and how much is needed.

For each open pad the finished board is asked again, from the strictest question to the loosest:

  cause            meaning
  free_now         there is a way on the finished board; the net was tried while other tracks still stood in it
  search_limit     there is a way, but the search gave up before it found it
  other_tracks     only the tracks of other nets are in the way ("nets_in_way"), nothing that is fixed
  grid_too_coarse  the way is wide enough by the rules, but not for the grid's safety margin
  too_narrow       fixed things (pads, holes, edges ...) leave less room than the rules ask: "spots" has the figures
  crossing         the way would have to cross fixed copper, a hole or an edge: it is shut on both layers

For the last three a search that may break the gaps at a price finds the way that breaks them least; its tight places
are the spots. They show the best way, not the only one. Positions are KiCad's page coordinates in mm.
"""
from __future__ import annotations

import math
from array import array
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import groupby, pairwise

from creepaware._internal import progress
from creepaware._internal.board_model import LAYERS, Buckets, Obstacle, Pad, Rules, air, is_own, via_keep
from creepaware._internal.exact_check import EPS, long_way, track_break
from creepaware._internal.geometry import Capsule, Circle, Polygon, Shape, capsule_gap, distance, seg_point
from creepaware._internal.grid import FREE, Profile, blank
from creepaware._internal.necks import Necked
from creepaware._internal.path_search import Search
from creepaware._internal.sigroute import Router

MOST = 40                 # pads explained in one run; each costs a few searches of the whole board
SIDES = ("top", "bottom")
PRICES = ((1.0, 30.0), (0.5, 100.0), (0.0, 3000.0))   # share of the gap kept, price per mm of way closer than that
CROSS_PRICE = 1.0         # per cell, for another net's track on that way: far less than anything fixed
SAMPLES = 60              # cells looked at along one tight stretch
GRID_SHARE = 1.5          # a gap must be wider than needed by this many grid steps to be found for sure
FINEST = 0.05             # mm, no finer grid is suggested (route_runs.AUTO_CELLS ends here)
STUB = "the router's own short track out of pad"
OTHER_SIDE = " on the other side, round the edge or through a cut-out"


@dataclass(frozen=True)
class Spot:
    """One tight place on the best way: for a track or a via, between one or two things.

    room: mm between the two, or from the one to the track's or via's centre line; need: what the rules ask there.
    """

    mover: str
    layer: int
    x: float
    y: float
    between: tuple[str, ...]
    room: float
    need: float
    size: float                  # mm, the track's width or the via's diameter
    gaps: tuple[float, ...]      # mm, to each of between
    rules: tuple[str, ...]       # where each gap comes from

    @property
    def short(self) -> float:
        """Return how much room (mm) is missing; 0 or less where the rules are met."""
        return self.need - self.room

    def text(self) -> str:
        """Return the spot as a sentence with its sum."""
        side = SIDES[self.layer] if self.mover == "track" else "both sides"
        where = f"at ({self.x:.2f}, {self.y:.2f}) {side}"
        why = (f"both gaps: {self.rules[0]}" if len(self.rules) == 2 and len(set(self.rules)) == 1 else
               "; ".join(f"{g:g} mm to {b}: {r}" for g, b, r in zip(self.gaps, self.between, self.rules, strict=True)))
        if len(self.between) == 2:
            total = " + ".join(f"{v:g}" for v in (self.gaps[0], self.size, self.gaps[1]))
            return (f"{where}, {_named(self.between)} are {self.room:.3f} mm apart; a "
                    f"{self.size:g} mm {self.mover} between them needs {total} = {self.need:.3f} mm ({why})")
        return (f"{where}, the middle of a {self.size:g} mm {self.mover} would be {max(self.room, 0):.3f} mm from "
                f"{self.between[0]} and must stay {self.need:.3f} mm away ({why})")

    def data(self) -> dict[str, object]:
        """Return the spot for the JSON report."""
        return {"for": self.mover, "side": SIDES[self.layer] if self.mover == "track" else "both",
                "x_mm": round(self.x, 3), "y_mm": round(self.y, 3), "between": list(self.between),
                "room_mm": round(self.room, 3), "needed_mm": round(self.need, 3), "missing_mm": round(self.short, 3),
                "size_mm": self.size, "gaps_mm": [round(g, 3) for g in self.gaps], "rules": list(self.rules)}


@dataclass(frozen=True)
class InWay:
    """Another net whose track stands in the way, and where the way first meets it."""

    net: str
    side: str
    x: float
    y: float

    def text(self) -> str:
        """Return the net and the place."""
        return f"{self.net} at ({self.x:.2f}, {self.y:.2f}) {self.side}"

    def data(self) -> dict[str, object]:
        """Return the net and the place for the JSON report."""
        return {"net": self.net, "side": self.side, "x_mm": round(self.x, 3), "y_mm": round(self.y, 3)}


@dataclass(frozen=True)
class Reason:
    """Why some pads of a net are open (see the module docstring for the causes)."""

    net: str
    pads: tuple[str, ...]
    cause: str
    nets_in_way: tuple[InWay, ...] = ()
    spots: tuple[Spot, ...] = ()
    advice: tuple[str, ...] = field(default=())

    def text(self) -> str:
        """Return the reason as a few sentences."""
        many = "s" if len(self.pads) > 1 else ""
        nets = ", ".join(n.text() for n in self.nets_in_way)
        what = {
            "free_now": "there is a way now, but other tracks stood in it when this net was tried",
            "search_limit": "there is a way, but the search gave up before it found it",
            "other_tracks": f"only tracks of other nets are in the way: {nets or 'see the board'}",
            "grid_too_coarse": "the gap is wide enough by the rules, but too tight for this grid",
            "too_narrow": "fixed parts of the board leave too little room",
            "crossing": "the way is shut on both sides: a track would have to cross something fixed",
        }[self.cause]
        lines = [f"{self.net}: pad{many} {', '.join(self.pads)} not reached ({self.cause}): {what}"]
        lines += ["  " + s.text() for s in self.spots]
        if self.nets_in_way and self.cause != "other_tracks":
            lines.append(f"  tracks in that way too: {nets}")
        return "\n".join([*lines, *("  try: " + a for a in self.advice)])

    @property
    def fixed(self) -> bool:
        """Return True if no other order of the nets can reach these pads on this grid: no track is to blame."""
        return (self.cause in {"grid_too_coarse", "too_narrow", "crossing"}
                and not any(b.startswith(STUB) for s in self.spots for b in s.between))

    def data(self) -> dict[str, object]:
        """Return the reason for the JSON report."""
        return {"pads": list(self.pads), "cause": self.cause, "nets_in_way": [n.data() for n in self.nets_in_way],
                "spots": [s.data() for s in self.spots], "advice": list(self.advice), "text": self.text()}


def pad_name(pad: Pad) -> str:
    """Return a pad as "R1.2" (reference, pad number)."""
    return f"{pad.ref}.{pad.name}"


def name(router: Router, ob: Obstacle) -> str:
    """Return what an obstacle is, in words: "pad U1.3 (net GND)", "the board edge"."""
    net, pads = f" (net {ob.net})" if ob.net else "", router.board.pads
    if 0 <= ob.pad < len(pads):
        return f"pad {pad_name(pads[ob.pad])}{net or ' (no net)'}"
    if ob.kind == "track" and isinstance(ob.shape, Capsule):   # tight_pins.escape() ends a stub at its pad's centre
        for i in router.stubs:
            if pads[i].net == ob.net and (pads[i].x, pads[i].y) == (ob.shape.x2, ob.shape.y2):
                return f"{STUB} {pad_name(pads[i])}{net}"
    part = f" of {ob.ref}" if ob.ref else ""
    return {"edge": "the board edge", "keepout": "a no-go area", "no_tracks": "an area without tracks",
            "no_vias": "an area without vias", "mask": "an opening in the solder mask",
            "zone": "a copper area", "drawing": "a drawing on copper", "hole": f"the hole{part or ' of a via'}",
            "npth": f"the unplated hole{part}"}.get(ob.kind, f"a {ob.kind}{part}") + net


def _why(rules: object, net: str, ob: Obstacle, mover: str) -> str:
    """Return where a gap comes from, if the rules can tell (BoardRules.reason)."""
    while isinstance(rules, Necked):
        rules = rules.rules
    ask = getattr(rules, "reason", None)
    return str(ask(net, ob, mover)) if ask else "the rules"


# ------------------------------------------------------------------------------------------------- the best way


def _prices(router: Router, net: str, mover: str) -> list[array[float]]:
    """Return per layer what each cell costs a mover's centre: more the closer it is to something fixed.

    Kept for the net asked last, whose open pads come one after the other: they need the same prices, and those of
    every net could fill the memory. Callers must not change the arrays.
    """
    if router.prices[0] != net:
        router.prices = net, {}
    made = router.prices[1]
    if mover not in made:
        made[mover] = _price_cells(router, net, mover)
    return made[mover]


def _price_cells(router: Router, net: str, mover: str) -> list[array[float]]:
    """Return _prices() worked out anew."""
    grid = router.grid
    out = [array("f", bytes(4 * grid.n)) for _ in LAYERS]
    half = (router.rules.width(net) if mover == "track" else router.rules.via(net)[0]) / 2
    for ob in router.board.obstacles:
        keep = _keep(router.rules, net, ob, mover)
        if keep <= 0:
            continue
        past = router.close.past_slots(ob.shape, router.close.with_margin((keep, _least(router, net, ob, mover))))
        near = set(past) if past is not None else None   # beside a slot: without the cells it makes far enough
        more = grid.spare(keep) if near is None else grid.margin   # as the router keeps
        for share, price in PRICES:
            reach = min(keep, half) + share * max(keep - half, 0.0) + (more if share == 1 else 0.0)
            cells = router.close.within(ob.shape, reach)
            there = cells if near is None else array("I", near.intersection(cells))
            cost = price * grid.cell
            for layer in ob.layers:
                row = out[layer]
                if router.fast:
                    router.fast.raise_(row, there, cost)
                else:
                    _raise(row, there, cost)
    if mover == "track":
        for ob in (o for o in router.board.obstacles if len(o.layers) == 1 and o.net != net):
            if need := router.through(net, ob):
                (layer,) = ob.layers
                _raise(out[1 - layer], router.close.other_side(ob.shape, need, half), PRICES[0][1] * grid.cell)
    return out


def _raise(prices: array[float], cells: Iterable[int], price: float) -> None:
    """Raise prices to price at cells where it is lower; twin of sig_raise in sigsearch.c."""
    for c in cells:
        prices[c] = max(prices[c], price)


def _keep(rules: Rules, net: str, ob: Obstacle, mover: str) -> float:
    """Return how far (mm) a mover's centre of net stays from ob, its own net's pads and drills included for a via."""
    if is_own(net, ob):
        return via_keep(rules, net, ob) if mover == "via" else 0.0
    keep = rules.inflate(net, ob, mover)
    return max(keep, via_keep(rules, net, ob)) if mover == "via" else keep


def _least(router: Router, net: str, ob: Obstacle, mover: str) -> float:
    """Return the part of _keep() that a slot can't make up for: the gap through the air and between holes."""
    keep = _keep(router.rules, net, ob, mover)
    if not router.board.slots or is_own(net, ob):
        return keep
    drills = via_keep(router.rules, net, ob) if mover == "via" else 0.0
    return min(keep, max(air(router.rules, net, ob, mover), drills))


@contextmanager
def _loose(router: Router, net: str) -> Iterator[None]:
    """Let net pass everything fixed, at a price, with its own route off the board; put all back afterwards."""
    real, key = router.profile(net), router.profile_of[net]
    n, own, routes = router.grid.n, router.routes.get(net), dict(router.routes)
    if own:
        router.take_off(net)
    vias = _prices(router, net, "via")
    loose = Profile(net, [blank(n) for _ in LAYERS], blank(n), real.occ, real.vocc)
    loose.hist = _prices(router, net, "track")
    loose.vhist = array("f", map(max, *vias))
    new = ("explain", net)
    router.profiles[new], router.profile_of[net] = loose, new
    try:
        yield
    finally:
        router.profile_of[net] = key
        del router.profiles[new]
        if own:
            router.commit(own)
            router.routes = routes   # in the order they were made


# -------------------------------------------------------------------------------------------------- tight spots


def _named(between: tuple[str, ...]) -> str:
    """Return the names of what a tight place lies between; two of one name are two pads or two pieces of one."""
    if len(between) == 2 and between[0] == between[1]:
        return f"{between[0]} and another part of that name"
    return " and ".join(between)


def _sides_near(shape: Polygon, x: float, y: float, reach: float) -> list[Capsule]:
    """Return the sides of a polygon closer than reach (mm) to a point, as lines without width."""
    return [Capsule(*p, *q, 0.0) for p, q in pairwise((*shape.pts, shape.pts[0]))
            if seg_point(x, y, *p, *q) < reach]


def _apart(a: Shape, b: Shape, x: float, y: float, reach: float) -> float:
    """Return the gap (mm) between two shapes, 0 where they touch; inf if they are wider apart near (x, y).

    Between two polygons, such as pours that run along each other over half the board, only the sides closer than
    reach (mm) to that place count.
    """
    match a:
        case Circle(x, y, r):
            return max(distance(b, x, y) - r, 0.0)
        case Capsule():
            return max(capsule_gap(a, b), 0.0)
        case Polygon(pts):
            if isinstance(b, Polygon):
                if distance(a, *b.pts[0]) <= 0 or distance(b, *pts[0]) <= 0:
                    return 0.0
                sides = _sides_near(b, x, y, reach)
                return min((max(capsule_gap(p, q), 0.0) for p in _sides_near(a, x, y, reach) for q in sides),
                           default=math.inf)
            return max(min(capsule_gap(Capsule(*p, *q, 0.0), b) for p, q in pairwise((*pts, pts[0]))), 0.0)


def _away(shape: Shape, x: float, y: float) -> tuple[float, float]:
    """Return the direction in which the distance from shape grows fastest at a point."""
    e = 1e-3
    return (distance(shape, x + e, y) - distance(shape, x - e, y),
            distance(shape, x, y + e) - distance(shape, x, y - e))


def _spot(router: Router, near: Buckets, net: str, mover: str, cells: Sequence[tuple[int, int]]) -> Spot | None:
    """Return the tightest place of a stretch [(layer, cell), ...], None if nothing fixed is close by."""
    rules, grid = router.rules, router.grid
    size = rules.width(net) if mover == "track" else rules.via(net)[0]
    reach = 2 * max((_keep(rules, net, ob, mover) for ob in near.obs), default=0.0) + grid.margin
    found: list[tuple[float, int, float, float, list[tuple[float, float, Obstacle]]]] = []

    def far(ob: Obstacle, layer: int) -> bool:
        return mover == "track" and layer not in ob.layers

    for layer, idx in cells[::max(1, len(cells) // SAMPLES)]:
        x, y = grid.centre(idx)
        close = []
        for ob in near.around((x, y, x, y), reach):
            if far(ob, layer):
                if short := track_break(rules, net, layer, Capsule(x, y, x, y, size / 2), ob, router.board):
                    close.append((short[0] - short[1], short[1] + size / 2, ob))
                continue
            keep, d = _keep(rules, net, ob, mover), distance(ob.shape, x, y)
            if (d < keep and router.board.slots and d >= _least(router, net, ob, mover)
                    and long_way(router.board.slots, Circle(x, y, 0.0), ob.shape, keep)):
                continue   # a slot between them makes the way long enough
            if keep > 0 and d < 2 * keep + grid.margin:
                close.append((d - keep, keep, ob))
        if close:
            close.sort(key=lambda c: c[0])
            found.append((close[0][0], layer, x, y, close))
    if not found:
        return None
    _, layer, x, y, close = min(found, key=lambda f: f[:4])
    first, keep, ob = close[0]

    def spot(sides: Iterable[tuple[float, Obstacle]], room: float) -> Spot:
        sides = list(sides)
        between = tuple(name(router, o) + (OTHER_SIDE if far(o, layer) else "") for _, o in sides)
        return Spot(mover, layer, x, y, between, room, sum(k for k, _ in sides),
                    size, tuple(round(max(k - size / 2, 0.0), 4) for k, _ in sides),
                    tuple(_why(rules, net, o, mover) for _, o in sides))

    ax, ay = _away(ob.shape, x, y)
    pairs = []
    for _, k, other in () if far(ob, layer) else [c for c in close[1:] if not far(c[2], layer)]:
        bx, by = _away(other.shape, x, y)
        if ax * bx + ay * by < 0:   # on the other side of the track
            left = _apart(ob.shape, other.shape, x, y, keep + k + grid.cell) - keep - k
            if left < GRID_SHARE * grid.cell:   # else there is room between them, only not here, as at a pad's end
                pairs.append((left, k, other))
    # crossing the thing itself is no gap between two
    if pairs and first + keep > 0:
        left, k, other = min(pairs, key=lambda p: p[0])
        return spot([(keep, ob), (k, other)], left + keep + k)
    return spot([(keep, ob)], first + keep)


def _spots(router: Router, near: Buckets, net: str, path: Sequence[tuple[int, int]]) -> list[Spot]:
    """Return the tight places of path: one per stretch the fixed things block, and one per blocked via."""
    prof, ok = router.profile(net), (FREE, router.net_id[net])
    out = []
    for blocked, run in groupby(path, key=lambda s: (s[0], prof.fixed[s[0]][s[1]] not in ok)):
        if blocked[1]:
            out.append(_spot(router, near, net, "track", list(run)))
    tht = router.tht_cells(net)
    out += [_spot(router, near, net, "via", [(la, a)]) for (la, a), (lb, b) in pairwise(path)
            if la != lb and a not in tht and prof.vfixed[a] not in ok]
    seen: dict[tuple[object, ...], Spot] = {}
    for s in out:
        if s:
            seen.setdefault((s.mover, s.layer, s.between), s)
    return sorted(seen.values(), key=lambda s: -s.short)


# ------------------------------------------------------------------------------------------------------ advice


def _advice(router: Router, net: str, cause: str, spots: Sequence[Spot]) -> tuple[str, ...]:
    """Return what may help, the cheapest first."""
    if cause == "free_now":
        return ("route again with --tries or --negotiate",)
    if cause == "search_limit":
        return ("a coarser grid (--cell)",)
    if cause == "other_tracks":
        return ("--negotiate or --auto, --tries, or more room between the parts there",)
    if cause == "grid_too_coarse":
        slack = min((-s.short for s in spots), default=0.0)
        step = math.floor(slack / GRID_SHARE * 1000) / 1000
        if step < FINEST:
            return (f"a little more room there: {slack:.3f} mm to spare is too little for any usual grid",)
        return (f"--cell {step:g} or finer, or --auto",)
    out = []
    tracks = [s for s in spots if s.short > EPS]
    if cause == "too_narrow" and tracks and all(s.mover == "track" and len(s.between) == 2 for s in tracks):
        fits = math.floor(min(s.room - sum(s.gaps) for s in tracks) * 100) / 100
        rules = router.rules.rules if isinstance(router.rules, Necked) else router.rules
        least = getattr(rules, "least_width", lambda _net: 0.0)(net)
        if fits > 0 and fits >= least:
            out.append(f"--neck '{net}={fits:g}' with a fine grid, if the current allows a track that thin")
        elif fits > 0:
            out.append(f"only a {fits:g} mm track would fit, under the {least:g} mm minimum of the board or a rule")
    if any(b.startswith(STUB) for s in spots for b in s.between):
        out.append("a finer grid (--auto) or --tries: the router's own short track is in the way, and may move")
    elif spots:
        parts = _named(spots[0].between)
        owners = [b.split()[1].rpartition(".")[0] if b.startswith("pad ") else "" for b in spots[0].between]
        if cause == "too_narrow" and len(owners) == 2 and owners[0] and owners[0] == owners[1]:
            out.append(f"both are pads of {owners[0]}, so moving parts doesn't help: another package, or a rule of "
                       "its own for that part if its maker allows the distance")
            return tuple(out)
        out.append(f"move {parts} apart by {spots[0].short:.2f} mm or more" if len(spots[0].between) == 2 and
                   cause == "too_narrow" else f"make room at {parts}")
    return tuple(out)


# ----------------------------------------------------------------------------------------------------- the reasons


def _explain(router: Router, near: Buckets, net: str, pad: int) -> Reason:
    """Return why pad of net is open on the finished board."""
    route, pads = router.routes[net], router.board.pads
    who = (pad_name(pads[pad]),)
    joined = route.joined or {next(i for i in router.pads_of[net] if i != pad)}

    def tree() -> dict[int, set[int]]:
        cells: dict[int, set[int]] = {}
        for i in joined:
            for layer, cs in router.ends(i, net).items():
                cells.setdefault(layer, set()).update(cs)
        for layer, idx in route.path:
            cells.setdefault(layer, set()).add(idx)
        return {layer: cs for layer, cs in cells.items() if cs}

    start, goal = tree(), router.ends(pad, net)
    if start and goal:
        for soft in (False, True):
            path = router.search(net, start, pad, soft)
            if path is None and not _sealed(router, net, start, goal, soft):
                return Reason(net, who, "search_limit", advice=_advice(router, net, "search_limit", ()))
            if path is not None:
                cause = "other_tracks" if soft else "free_now"
                return Reason(net, who, cause, _in_way(router, net, path) if soft else (),
                              advice=_advice(router, net, cause, ()))
    with _loose(router, net):
        path = router.search(net, tree(), pad, pres=CROSS_PRICE)
    if path is None:   # not even at a price: the search limit, as nothing is shut in this search
        return Reason(net, who, "search_limit", advice=_advice(router, net, "search_limit", ()))
    spots = _spots(router, near, net, path)
    if not any(s.short > EPS for s in spots):
        cause = "grid_too_coarse"
    elif any(len(s.between) == 1 and s.room <= s.size / 2 for s in spots):
        cause = "crossing"
    else:
        cause = "too_narrow"
    least = -GRID_SHARE * router.grid.cell if cause == "grid_too_coarse" else EPS   # the places that matter
    spots = [s for s in spots if s.short > least] or spots[:1]
    return Reason(net, who, cause, _in_way(router, net, path), tuple(spots),
                  _advice(router, net, cause, spots))


def _in_way(router: Router, net: str, path: Sequence[tuple[int, int]]) -> tuple[InWay, ...]:
    """Return the nets whose tracks or vias path comes too close to, in the order it meets them."""
    prof, tht, found = router.profile(net), router.tht_cells(net), []
    vias = {k for k, ((la, a), (lb, _)) in enumerate(pairwise(path)) if la != lb and a not in tht}
    for other, route in router.routes.items():
        if other == net:
            continue
        layers, vcells = router.route_cells(prof, route)
        on, off = [set(cells) for cells in layers], set(vcells)
        for k, (layer, c) in enumerate(path):
            if c in on[layer] or (k in vias and c in off):
                side = SIDES[layer] if c in on[layer] else "both sides"
                found.append((k, InWay(other, side, *router.grid.centre(c))))
                break
    return tuple(way for _, way in sorted(found, key=lambda f: (f[0], f[1].net)))


def _sealed(router: Router, net: str, start: dict[int, set[int]], goal: dict[int, list[int]], soft: bool) -> bool:
    """Return whether no way at all leads from start to goal (else a failed search ran into its limit)."""
    look = Search(router, net, goal, soft)
    return look.sealed({layer * router.grid.n + c for layer, cs in start.items() for c in cs}, look.goal)


def _same(a: Reason, b: Reason) -> bool:
    """Return whether two reasons name the same cause and tight places, or the same nets where there are none."""
    def key(r: Reason) -> tuple[object, ...]:
        return r.cause, [s.between for s in r.spots] or {n.net for n in r.nets_in_way}
    return key(a) == key(b)


def explain(router: Router, still_open: dict[str, list[int]], most: int = MOST) -> tuple[list[Reason], int]:
    """Return why the pads still_open {net: indices of Board.pads} are open, and how many were left out (over most).

    router: as run() or negotiate() left it; its routes are the same afterwards. Pads of a net with the same reason
    share one entry.
    """
    out: list[Reason] = []
    todo = [(net, i) for net, pads in sorted(still_open.items()) for i in pads]
    near = Buckets(router.board.obstacles, router.board.area)
    for n, (net, i) in enumerate(todo[:most], 1):
        progress.say(f"looking into why pads stay open: {n} of {len(todo[:most])}")
        new = _explain(router, near, net, i)
        for k, old in enumerate(out):
            if old.net == net and _same(old, new):
                known = {n.net for n in old.nets_in_way}
                nets = (*old.nets_in_way, *(n for n in new.nets_in_way if n.net not in known))
                out[k] = Reason(net, old.pads + new.pads, old.cause, nets, old.spots, old.advice)
                break
        else:
            out.append(new)
    return out, len(todo) - len(todo[:most])
