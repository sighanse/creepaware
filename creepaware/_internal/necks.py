"""Route a net thinner than its own width where that is what it takes, and widen it again wherever it fits."""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from itertools import groupby, pairwise

from creepaware._internal.board_model import Buckets, Obstacle, Rules, air, creepage, via_keep
from creepaware._internal.exact_check import route_copper, track_break
from creepaware._internal.geometry import Capsule, bbox
from creepaware._internal.sigroute import Router


class Necked:
    """Rules in which some nets are routed with a thinner track than their own (see widen())."""

    def __init__(self, rules: Rules, necks: Mapping[str, float]) -> None:
        """Wrap rules; necks: net -> track width (mm), never wider than the net's own."""
        self.rules = rules
        self.necks = {net: min(w, rules.width(net)) for net, w in necks.items()}

    def width(self, net: str) -> float:
        """Return the thin width of a net in necks, else the net's own."""
        return self.necks.get(net) or self.rules.width(net)

    def via(self, net: str) -> tuple[float, float]:
        """Return (diameter, drill) of net's vias in mm: vias don't shrink."""
        return self.rules.via(net)

    def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return the wrapped rules' answer, less what the thin track is slimmer on one side: the gap stays."""
        return self._slimmer(net, mover, self.rules.inflate(net, obstacle, mover))

    def air(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return the wrapped rules' answer, less what the thin track is slimmer on one side (as inflate())."""
        return self._slimmer(net, mover, air(self.rules, net, obstacle, mover))

    def _slimmer(self, net: str, mover: str, keep: float) -> float:
        """Return a distance to a mover's centre less what net's thin track is slimmer on one side."""
        if mover == "track" and net in self.necks and keep > 0:
            keep -= (self.rules.width(net) - self.necks[net]) / 2
        return keep

    def via_keep(self, net: str, obstacle: Obstacle) -> float:
        """Return the wrapped rules' answer (see Rules)."""
        return via_keep(self.rules, net, obstacle)

    def creepage(self, net: str, obstacle: Obstacle) -> float:
        """Return the wrapped rules' answer (see Rules)."""
        return creepage(self.rules, net, obstacle)

    @property
    def same_kind(self) -> Callable[[Obstacle], object] | None:
        """Return what tells obstacles apart for the wrapped rules (see Rules), None where they don't say."""
        return getattr(self.rules, "same_kind", None)


def widen(router: Router, rules: Rules, nets: Iterable[str]) -> dict[str, float]:
    """Give the tracks of nets their full width (rules) wherever it fits; return {net: mm that stay thin}.

    For a router that ran with Necked rules. Each track is cut into pieces about as long as the full width; those too
    close to something keep the thin width, the others get the full one and are joined up again.
    """
    thin: dict[str, float] = {}
    for net in nets:
        route, full = router.routes[net], rules.width(net) / 2
        router.take_off(net)
        near = Buckets([*router.board.obstacles, *(ob for r in router.routes.values()
                                                    for ob in route_copper(r, rules))], router.board.area)
        reach = max((rules.inflate(net, ob, "track") for ob in near.obs), default=0.0)
        tracks: list[tuple[int, Capsule]] = []
        thin[net] = 0.0
        for layer, cap in route.tracks:
            long = math.hypot(cap.x2 - cap.x1, cap.y2 - cap.y1)
            n = max(1, math.ceil(long / (2 * full)))
            at = [(cap.x1 + (cap.x2 - cap.x1) * k / n, cap.y1 + (cap.y2 - cap.y1) * k / n) for k in range(n + 1)]
            fits = [not any(track_break(rules, net, layer, piece, ob, router.board)
                            for ob in near.around(bbox(piece), reach))
                    for piece in (Capsule(*a, *b, full) for a, b in pairwise(at))]
            for wide, pieces in groupby(range(n), key=fits.__getitem__):
                ks = list(pieces)
                tracks.append((layer, Capsule(*at[ks[0]], *at[ks[-1] + 1], full if wide else cap.r)))
                thin[net] += 0.0 if wide else long * len(ks) / n
        router.commit(replace(route, tracks=tracks, cells={}))
    return thin
