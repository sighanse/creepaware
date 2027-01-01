"""Choose the nets to route, and those that may be routed thinner than their own width."""
from __future__ import annotations

import collections
import difflib
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from creepaware._internal import kicad_rules as kr
from creepaware._internal import notices
from creepaware._internal.board_model import Board
from creepaware._internal.errors import BoardError
from creepaware._internal.router_rules import BoardRules

PLANE_NETS = ("GND",)   # --plane-nets: nets left to a plane (not routed as tracks) unless --nets or --planes asks
GROUNDS = frozenset({"0V", "AGND", "DGND", "GND", "GNDA", "GNDD", "GROUND", "PGND", "VSS"})   # usual names
PLANE_TRACK = 0.5       # mm, --planes: width of the plane nets' skeleton tracks
NO_CONNECT = "unconnected-("   # how KiCad's names for pins that its schematic leaves open start
WIDE = 1.0              # mm, a net whose own tracks are this wide has them for its current, or so --neck takes it


@dataclass(frozen=True)
class Wanted:
    """What to route: the nets, the plane nets of the board (routed or not), and {net: mm} that may be thinner."""

    nets: list[str]
    planes: tuple[str, ...] = ()
    necks: dict[str, float] = field(default_factory=dict)


def find_planes(names: Iterable[str], patterns: Iterable[str]) -> tuple[str, ...]:
    """Return the nets on the board (names) that patterns (KiCad wildcards) call plane nets, sorted.

    One that matches none is told on stderr: the ground it was meant for would be routed as a signal. The default is
    left out of that, a board need not have a GND.
    """
    names, patterns = sorted(names), tuple(patterns)
    for pat in patterns if patterns != PLANE_NETS else ():
        if not any(kr.wildcard_match(n, pat) for n in names):
            notices.warn(f"plane net {pat!r} matches no net on the board")
    return tuple(n for n in names if any(kr.wildcard_match(n, p) for p in patterns))


def hint_ground(nets: list[str], planes: tuple[str, ...], patterns: Iterable[str]) -> None:
    """Say when nets to route look like a ground while the default names find none on the board."""
    if planes or tuple(patterns) != PLANE_NETS:   # found, or chosen by the user
        return
    if likely := [n for n in nets if n.rpartition("/")[2].upper() in GROUNDS]:   # /sheet/GND: the name's last part
        print(f"note: {', '.join(likely)} routed as signals; for a ground with a pour: --plane-nets {likely[0]}")


def default_nets(model: Board, poured: set[str], planes: Iterable[str]) -> list[str]:
    """Return the nets to route by default: every net with 2+ pads that no pour or plane carries."""
    count = collections.Counter(p.net for p in model.pads if p.net)
    return sorted(n for n, c in count.items() if c > 1 and n not in poured and n not in planes
                  and not n.startswith(NO_CONNECT))


def tell_no_connects(model: Board, nets: Collection[str]) -> None:
    """Say which nets with two pads or more are left out for a name that KiCad gives to open pins."""
    count = collections.Counter(p.net for p in model.pads)
    if left := sorted(n for n, c in count.items() if c > 1 and n.startswith(NO_CONNECT) and n not in nets):
        print(f"not routed, pins the schematic leaves open: {', '.join(left)} (--nets routes them)")


def find(name: str, nets: Collection[str]) -> str:
    """Return the net called name, its sheet's path left out or not; stop when there is none or more than one."""
    if name in nets:
        return name
    ends = [n for n in nets if n.rsplit("/", 1)[-1] == name]
    if len(ends) == 1:
        return ends[0]
    near = ends or difflib.get_close_matches(name, nets, 5, 0.5)
    raise BoardError(f"no net {name!r} on the board" + (f"; did you mean {', '.join(near)}?" if near else ""))


def matching(names: Iterable[str], patterns: Collection[str]) -> list[str]:
    """Return the names that match one of the patterns (KiCad's wildcards)."""
    return [n for n in names if any(kr.wildcard_match(n, p) for p in patterns)]


def select_nets(names: list[str], every: list[str], include: list[str] | None, exclude: list[str],
                planes: Iterable[str]) -> list[str]:
    """Return the nets to route: include's patterns (else every) and planes, less exclude's.

    A pattern that matches no net on the board is reported (a typo would otherwise route nothing quietly).
    """
    nets = matching(names, include) if include else list(every)
    nets += [n for n in planes if n not in nets]
    out = {*matching(nets, exclude)}
    nets = [n for n in nets if n not in out]
    for pat in [*(include or []), *exclude]:
        if not any(kr.wildcard_match(n, pat) for n in names):
            notices.warn(f"net pattern {pat!r} matches no net on the board")
    return nets


def tell_unknown(names: Collection[str], poured: Iterable[str], full_width: Iterable[str],
                 classes: Iterable[str]) -> None:
    """Warn of a net named with --poured, or a net or class with --full-width, that the board (names) hasn't got."""
    if lost := [net for net in poured if net not in names]:   # by its whole name, no wildcards
        notices.warn(f"--poured names no net on the board: {', '.join(lost)}")
    there = [*names, *classes]
    if lost := [p for p in full_width if not any(kr.wildcard_match(n, p) for n in there)]:
        notices.warn(f"--full-width matches no net or net class: {', '.join(lost)}")


def left_to_pour(planes: Iterable[str], nets: list[str]) -> list[str]:
    """Return the plane nets of the board that are not among the nets routed, and say so."""
    left = [n for n in planes if n not in nets]
    if left:
        print(f"not routed, left to its pour: {', '.join(left)} (--planes routes it as well; a pour on one side "
              "doesn't reach the surface-mount pads on the other)")
    return left


def own_pours(zoned: Mapping[str, bool], named: Collection[str]) -> list[str]:
    """Return the nets to leave to the board's own zones, and say so: those whose zones join every pad.

    zoned: own_pours.zone_nets(); named: nets the user or the ground plane's options have decided on already.
    """
    whole = [n for n, joined in zoned.items() if joined and n not in named]
    if whole:
        print(f"not routed, the board has zones that join them: {', '.join(whole)} (--ignore-zones routes them)")
    if part := [n for n, joined in zoned.items() if not joined and n not in named]:
        print(f"note: the zones of {', '.join(part)} don't take in every pad, so tracks are routed too "
              f"(--poured {part[0]} leaves it to its zones)")
    return whole


def tell_unpoured(model: Board, poured: Iterable[str], zoned: Collection[str]) -> None:
    """Say which nets are left to a pour (poured) though no zone (zoned: the nets that have one) joins their pads."""
    count = collections.Counter(p.net for p in model.pads)
    if bare := sorted(n for n in set(poured) if count[n] > 1 and n not in zoned):
        print(f"note: no zone of {', '.join(bare)} yet, on this board or that of --reserve: nothing joins the pads")


def neck_widths(asked: list[tuple[str, float]], nets: list[str], rules: BoardRules) -> dict[str, float]:
    """Return {net: mm} for the nets that may be routed thinner; stop at a width the board or a rule forbids.

    asked: (net or KiCad wildcard, mm), the first that matches a net counts. A pattern that matches no net to route,
    or asks for no less than a net's own width, is reported.
    """
    out: dict[str, float] = {}
    for pattern, width in asked:
        hit = [n for n in nets if kr.wildcard_match(n, pattern)]
        if not hit:
            notices.warn(f"--neck {pattern!r} matches no net to route")
        for net in hit:
            if width < rules.book.min_width(net):
                raise SystemExit(f"--neck {net}={width:g}: the board or a rule requires "
                                 f"{rules.book.min_width(net):g} mm")
            if width >= rules.width(net):
                notices.warn(f"--neck {net}={width:g} is no thinner than its own {rules.width(net):g} mm")
            else:
                out.setdefault(net, width)
    return out


def carries_current(net: str, rules: BoardRules, named: Iterable[str], poured: Iterable[str]) -> str:
    """Return why a thin piece of net may run hot, or "" when nothing says so.

    named: nets or net classes (wildcards) said to carry current; poured: the nets of the power pours.
    """
    for pattern in named:
        if any(kr.wildcard_match(name, pattern) for name in (net, *rules.book.net_classes(net))):
            return f"{pattern!r} is named as carrying current"
    if net in poured:
        return "it is one of the nets power pours carry"
    if rules.book.width(net) >= WIDE:
        return f"its own width is {rules.book.width(net):g} mm, as a rule for its current"
    return ""
