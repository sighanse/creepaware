"""Route a board once, check the run, and find out what stays open and why."""
from __future__ import annotations

import math
import operator
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

from creepaware._internal import explain
from creepaware._internal.board_model import Board, Route, Rules
from creepaware._internal.exact_check import Break, check
from creepaware._internal.necks import Necked, widen
from creepaware._internal.net_choice import Wanted
from creepaware._internal.router_rules import BoardRules
from creepaware._internal.router_settings import DEFAULTS, Settings
from creepaware._internal.sigroute import Router
from creepaware._internal.tidy import Tidy

PLANE_LIST = 8   # islands plane_report names; the rest are counted


@dataclass
class Attempt:
    """One run of the router: what it made, and the length (mm) of thin track per net of --neck that needed it."""

    router: Router
    planes: tuple[str, ...]   # the board's plane nets
    thin: dict[str, float] = field(default_factory=dict)

    @property
    def part(self) -> dict[str, int]:
        """Return {net: open pads} of the nets that are not complete."""
        return {n: len(r.open) for n, r in self.router.routes.items() if r.open}

    @property
    def left(self) -> dict[str, int]:
        """Return part without the plane nets whose pour joins every pad."""
        part = self.part
        planes = {n: self.router.plane_islands(n) for n in self.planes if n in part}
        return {n: part[n] for n in unfinished(part, planes)}


def attempt(model: Board, rules: BoardRules, want: Wanted, settings: Settings, rounds: int,
            log: Callable[[str], None] | None = None) -> Attempt:
    """Route the nets wanted once; where a net of want.necks stays open, once more with those nets thin.

    The better result is kept and, unless settings.tidy is off, tidied. Thin tracks then get their full width back
    wherever it fits (necks.widen).
    """
    def run(use: Rules) -> Attempt:
        router = Router(model, use, settings, log=log)
        if rounds:
            router.negotiate(want.nets, rounds)
        else:
            router.run(want.nets)
        return Attempt(router, want.planes)

    def neat(made: Attempt) -> Attempt:
        """Tidy a run, without what would leave more pads open or cut the pour of a plane into more pieces."""
        def harm() -> tuple[int, int]:
            return sum(made.part.values()), sum(len(made.router.plane_islands(net)) for net in want.planes)

        if settings.tidy:
            before = harm()
            Tidy(made.router, want.nets).run(lambda: all(map(operator.le, harm(), before)))
        return made

    first = run(rules)
    if tight := {n: w for n, w in want.necks.items() if n in first.part}:
        second = run(Necked(rules, tight))
        if sum(second.part.values()) < sum(first.part.values()):
            second.thin = widen(neat(second).router, rules, tight)
            return second
    return neat(first)


def unfinished(part: dict[str, int], planes: dict[str, list[list[int]]]) -> list[str]:
    """Return the nets of part (net: open pads) that stay open: a plane net is whole when its pour joins every pad."""
    return sorted(net for net in part if len(planes.get(net, [[], []])) > 1)


@dataclass
class Routed:
    """What is wanted of a finished run: its copper and all that is reported of it. Small, so a process can send it."""

    cell: float
    routes: dict[str, Route]
    part: dict[str, int]          # net -> open pads
    problems: list[Break]      # of the exact check
    planes: dict[str, list[list[int]]]   # plane net -> the pads its pour would join, per island
    plane_lines: list[str]
    shortfalls: list[str]
    why: list[explain.Reason]
    left_out: int                 # open pads not looked into
    thin: dict[str, float]
    profiles: int
    order: int = 0                # --order it was made with: the pad numbers above are those of that order

    @property
    def left(self) -> int:
        """Return how many pads stay open, without those a pour joins."""
        return sum(self.part[n] for n in unfinished(self.part, self.planes))

    @property
    def cost(self) -> float:
        """Return what its routes cost, to compare it with another run."""
        return cost(self.routes.values(), self.thin)

    @property
    def hopeless(self) -> int:
        """Return how many of those no other order of the nets can reach."""
        return sum(len(r.pads) for r in self.why if r.fixed)


def track_length(route: Route) -> float:
    """Return the length (mm) of a route's tracks."""
    return sum(math.hypot(c.x2 - c.x1, c.y2 - c.y1) for _layer, c in route.tracks)


def cost(routes: Iterable[Route], thin: Mapping[str, float]) -> float:
    """Return about what the router counts for these routes, to compare runs on one grid that join as much.

    That is length (mm), vias and bends, a bend as one more piece of track. Track left thin (--neck) counts twice more.
    """
    found = list(routes)
    pieces, vias = sum(len(r.tracks) for r in found), sum(len(r.vias) for r in found)
    return round(sum(map(track_length, found)) + DEFAULTS.via_cost * vias + DEFAULTS.turn_cost * pieces
                 + 2 * sum(thin.values()), 3)


def shortfalls(made: Attempt, rules: BoardRules, necks: dict[str, float]) -> list[str]:
    """Return the lines on what a run left thinner than its own width, and on what it left open."""
    out = []
    for net, mm in sorted(made.thin.items()):
        long = track_length(made.router.routes[net])
        out.append(f"  neck: {net} is {necks[net]:g} mm instead of {rules.width(net):g} for {mm:.1f} of {long:.0f} mm"
                   if mm else f"  neck: {net} has its own {rules.width(net):g} mm everywhere after all")
    if made.part:
        out.append("  open: " + ", ".join(f"{n} ({k})" for n, k in sorted(made.part.items())))
    return out


def plane_report(router: Router, net: str, groups: list[list[int]]) -> str:
    """Return one line on how far a pour of net (every free cell, stitched) would join its pads.

    groups: router.plane_islands(net), the pads (indices) of each island, the largest first.
    """
    pads = router.board.pads
    rest = [" ".join(pads[i].ref for i in grp) for grp in groups[1:PLANE_LIST + 1]]
    more = f"; and {len(groups) - 1 - PLANE_LIST} more" if len(groups) - 1 > PLANE_LIST else ""
    return (f"plane {net}: a pour with a {router.rules.width(net):g} mm neck and stitching vias would join "
            f"{len(groups[0])} of {sum(map(len, groups))} pads in its largest island, {len(groups) - 1} other "
            "island(s)" + (": " + "; ".join(rest) + more if rest else ""))


def open_pads(route: Route, islands: list[list[int]]) -> list[int]:
    """Return the pads of a route to explain: the open ones, less those a plane's pour (islands) joins to the rest."""
    poured = {i for island in islands if route.joined & set(island) for i in island}
    return [i for i in route.open if i not in poured]


def finish(made: Attempt, model: Board, rules: BoardRules, want: Wanted) -> Routed:
    """Check a run on the board model and find out why pads stay open."""
    router, routes, part = made.router, made.router.routes, made.part
    problems = check(model, routes.values(), rules)
    planes = {net: router.plane_islands(net) for net in want.planes}
    lines = [plane_report(router, net, groups) for net, groups in planes.items()]
    why, left_out = explain.explain(router, {n: open_pads(routes[n], planes.get(n, []))
                                             for n in unfinished(part, planes)})
    return Routed(router.settings.cell, {n: replace(r, cells={}, path=[]) for n, r in routes.items()}, part, problems,
                  planes, lines, shortfalls(made, rules, want.necks), why, left_out, made.thin, len(router.profiles))
