"""Measure creepage and clearance between the high-voltage copper of a filled board and the rest (needs pcbnew).

The command is check_board.py, the measuring class Ruler.

Creepage, along the surface: KiCad's own check can take very long with much copper. This one takes the straight distance
between the real shapes (pads, tracks, filled zones, drawings on copper; a text as the box round it), layer by layer,
for every net pair the creepage rules of the board's .kicad_dru ask anything for. The straight line is never longer
than the way along the surface, so only where it is too short and a slot, a hole without plating or a notch in the edge
lies near is the way round measured (surface.py). Copper on opposite layers is checked for the way over the board's
edge and through slots and unplated holes. Every place too close is listed, with the way between the two nets
(close_places.py). The pads of a part with a creepage rule of its own (RuleBook.own_pad_creepage) are listed as
accepted, not hidden.

Clearance, through the air: air_gaps.py, for every net pair the clearance rules or net classes ask 1 mm or more for,
and between filled zones whatever they ask: KiCad's DRC misses those that lie side by side.

A slot narrower than the pollution degree asks (surface.GROOVES; or the board's own "minimum groove width", when that is
more) doesn't lengthen a way along the surface.
Not seen: component bodies, screws and washers, silkscreen or dirt. A board that can't be judged raises BoardError: a
zone that is not filled, no creepage rule, an outline that is not closed or more than one board, or a rule that asks
more of one part than of its nets.
"""
from __future__ import annotations

import collections
import functools
import itertools
import json
import math
import shutil
import sys
import tempfile
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from creepaware._internal import (
    air_gaps,
    close_places,
    drawings,
    kicad_cli,
    notices,
    progress,
    rule_probe,
    surface,
)
from creepaware._internal import board_copper as bc
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_files import load_board
from creepaware._internal.errors import BoardError

CREEPAGE, CLEARANCE = "creepage", "clearance"   # along the surface, through the air
LEAST = 1.0          # mm, clearance under this is left to KiCad's DRC (but between zones), and so is a part's creepage
TINY = 2 * bc.ROUND  # mm, a creepage under this can't be told from nothing
MOST_NAMED = 8       # places named in one message
SAME = 0.05          # mm, how far a place may move between two versions of a board and count as the same
FILL_TIMEOUT = 1800  # s, one kicad-cli run that fills the zones
JOINTS = ("starved_thermal",)   # with the unconnected items, what KiCad says of how a pour joins its pads
MOST_FILLS = 6       # runs until the teardrops fit; two or three are usual
KINDS = ("Pad", "Track", "Via", "Zone", "Graphic")   # KiCad's A.Type: a rule may ask more of some


@dataclass(frozen=True)
class Gap:
    """The place where a net comes closer to another one than it may. x, y: KiCad's page coordinates (mm)."""

    net: str
    other: str
    layer: str
    need: float
    gap: float
    x: float
    y: float
    part: str = ""    # set: the part whose own pads these are, accepted
    rule: str = ""    # the rule (or net class) that asks the distance
    kind: str = CREEPAGE
    without_tracks: bool | None = None   # as close without tracks, vias and pours; None: not looked into
    path: tuple[tuple[float, float, str], ...] = ()   # the way from net to other: x, y and side; (): they touch


@dataclass(frozen=True)
class Method:
    """How the distances of a board are measured."""

    degree: int       # pollution degree
    groove: float     # mm, the width from which a slot counts
    thick: float      # mm, board

    def text(self) -> str:
        """Return it as a line of text."""
        return (f"pollution degree {self.degree}: a slot counts from {self.groove:g} mm; a gap is given to "
                f"{bc.SLACK:g} mm, never too large; up to {bc.ROUND:g} mm short passes")

    def data(self) -> dict[str, object]:
        """Return it for the JSON report."""
        return {"pollution_degree": self.degree, "groove_mm": self.groove, "board_mm": self.thick,
                "gap_low_by_mm": bc.SLACK, "short_passes_mm": bc.ROUND}


def method_of(board: Any, degree: int) -> Method:
    """Return how a board is measured at a pollution degree."""
    import pcbnew
    return Method(degree, surface.groove_of(board, degree),
                  pcbnew.ToMM(board.GetDesignSettings().GetBoardThickness()))


def fill(path: Path, *, joints: bool = False) -> dict[str, Any]:
    """Fill the zones of a board file in place, with kicad-cli; return what its DRC says then, creepage left out.

    joints: only look at how the pours join their pads, for a fill that isn't the last: the rest of the DRC can take a
    third of the time. judged() tells the rest.
    Not with pcbnew: in the process that made the board it filled as if the .kicad_dru weren't there (KiCad 10).
    """
    progress.say("KiCad fills the zones", stage=True)
    return _drc(path, "--refill-zones", "--save-board", only=JOINTS if joints else None)


def judged(path: Path) -> dict[str, Any]:
    """Return what KiCad's DRC says of a board file as it is filled, creepage left out: as fill() does."""
    progress.say("KiCad's DRC on the filled board", stage=True)
    return _drc(path)


def _drc(path: Path, *options: str, only: Collection[str] | None = None) -> dict[str, Any]:
    """Run KiCad's DRC without creepage on a board file, see kicad_cli.quick(); return its report."""
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "drc.json"
        try:
            run = kicad_cli.quick(path, report, FILL_TIMEOUT, *options, "--severity-all", only=only)
        except FileNotFoundError:
            raise BoardError("kicad-cli not found: fill the zones in KiCad (press B) and save") from None
        if run.returncode:
            raise BoardError(f"kicad-cli could not fill {path}: {run.stderr.strip()[:300]}")
        try:
            said: dict[str, Any] = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise BoardError(f"kicad-cli filled {path} but left no report: {e}") from None
    return said


def teardrops(board: Any) -> bool:
    """Return whether KiCad draws teardrops on a board, or has drawn some."""
    return any(z.IsTeardropArea() for z in board.Zones()) or any(
        item.GetTeardropsEnabled() for item in (*board.GetPads(), *board.GetTracks()))


def _copper(board: Any) -> list[tuple[object, ...]]:
    """Return what tells one fill of a board's zones, its teardrops among them, from another."""
    out = []
    for zone in board.Zones():
        if not zone.GetIsRuleArea():
            box = zone.GetBoundingBox()
            out.append((zone.IsTeardropArea(), zone.GetNetname(), tuple(zone.GetLayerSet().CuStack()),
                        round(zone.Outline().Area()), round(zone.CalculateFilledArea()),
                        box.GetX(), box.GetY(), box.GetWidth(), box.GetHeight()))
    return sorted(out)


def settle(path: Path) -> dict[str, Any]:
    """Fill the zones of a board file in place until another fill changes nothing; return as fill() does.

    KiCad fits its teardrops to the pours as they were before a fill. After one fill of a changed board some may be
    missing, or left over, that the next fill draws or takes away (kicad-cli 10). Without teardrops one fill is enough.
    """
    board = load_board(path)
    if not teardrops(board):
        return fill(path)
    before = _copper(board)
    for _ in range(MOST_FILLS):
        fill(path, joints=True)
        if (after := _copper(load_board(path))) == before:
            return judged(path)
        before = after
    raise BoardError(f"KiCad's teardrops and pours still change after {MOST_FILLS} fills of {path.name}: "
                     "no telling what copper the board will have")


def filled_copy(pcb: Path, folder: Path) -> tuple[Any, bc.Zones, dict[str, Any]]:
    """Return a board file's copy in folder with its zones filled anew, those with copper then, and fill()'s report.

    KiCad leaves a zone empty that has no room or joins nothing: those are named on stderr.
    """
    copy = folder / pcb.name
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        if pcb.with_suffix(ext).is_file():
            shutil.copyfile(pcb.with_suffix(ext), copy.with_suffix(ext))
    said = settle(copy)
    board = load_board(copy)
    zones = [z for z in bc.zones_of(board) if bc.filled(*z)]
    if empty := bc.unfilled([z for z in bc.zones_of(board) if not drawings.part_of(z[0])]):
        print(f"zones KiCad leaves empty: {', '.join(empty)}", file=sys.stderr)
    return board, zones, said


def needed(book: kr.RuleBook, a: str, b: str) -> float:
    """Return the creepage (mm) the rules ask between two nets: the most for any kinds of copper, on any layer."""
    a, b = bc.in_rules(a), bc.in_rules(b)
    return max(book.creepage(some(a, x), some(b, y)) for x in KINDS for y in KINDS)


def rule_behind(book: kr.RuleBook, a: str, b: str, need: float) -> str:
    """Return the name of the first rule that asks need (mm) of creepage between two nets, "" when none does alone."""
    a, b = bc.in_rules(a), bc.in_rules(b)
    asking = {id(r) for x in KINDS for y in KINDS for one, two in ((some(a, x), some(b, y)), (some(b, y), some(a, x)))
              for layer in kr.COPPER_LAYERS for r in book.matching(one, two, layer)}
    return next((r.name for r in book.rules if id(r) in asking and r.mins.get("creepage") == need), "")


def some(net: str, kind: str, ref: str = "") -> kr.Item:
    """Return any copper of a net and kind as rules see it: the hole of a pad or via is unknown."""
    return kr.Item(net, kind, ref, None, "", None) if kind in {"Pad", "Via"} else kr.Item(net, kind, ref)


def pairs(book: kr.RuleBook, nets: Iterable[str]) -> list[tuple[str, str, float]]:
    """Return every two nets that need creepage between them, with the distance."""
    known: dict[tuple[str, str, bool], float] = {}   # nets no rule can tell apart share an answer
    out = []
    for a, b in itertools.combinations(sorted(nets), 2):
        # two pieces of copper without a net look like one net to a rule: never an answer for two real nets
        key = book.alias(bc.in_rules(a)), book.alias(bc.in_rules(b)), bc.in_rules(a) == bc.in_rules(b)
        if key not in known:
            known[key] = needed(book, a, b)
        if known[key] >= TINY:
            out.append((a, b, known[key]))
    return out


def beyond_nets(book: kr.RuleBook, board: Any, *, small: bool = False) -> list[str]:
    """Return what the check would miss: "part, net / net: mm" where a rule asks more of a part than of its nets.

    small: those that ask less than LEAST, instead of the others.
    """
    pieces = part_copper(book, board)
    own_pads = {(net, ref) for net, ref, kind in pieces if kind == "Pad" and ref in book.own_pad_creepage()}
    nets = net_names(board) | {""}
    out = []
    kept: dict[str, str] = {}   # ref -> itself if a rule names it, else "": the others look alike to the rules
    seen: dict[tuple[str, ...], float] = {}   # nets no rule can tell apart share an answer, as in pairs()
    between: dict[tuple[str, str], float] = {}

    def asked(net: str, ref: str, own: str, other: str, there: str) -> float:
        """Return the most any kind of copper of other (a part there) keeps from copper of net (of ref, kind own)."""
        if there not in kept:
            kept[there] = there if book.names_part(there) else ""
        key = book.alias(net), ref, own, book.alias(other), kept[there]
        if key not in seen:
            seen[key] = max(book.creepage(some(net, own, ref), some(other, kind, there)) for kind in KINDS)
        return seen[key]

    def of_nets(net: str, other: str) -> float:
        """Return needed() of two different nets."""
        key = book.alias(net), book.alias(other)
        if key not in between:
            between[key] = needed(book, net, other)
        return between[key]
    others = [*dict.fromkeys((net, ref) for net, ref, _kind in pieces), *((n, "") for n in sorted(nets))]
    for net, ref, kind in pieces:
        for other, there in others:
            if other == net or (kind == "Pad" and there == ref and {(net, ref), (other, ref)} <= own_pads):
                continue   # own_gaps() measures between a part's own pads
            need = asked(net, ref, kind, other, there)
            if need >= TINY and (need < LEAST) == small and need > of_nets(net, other):
                out.append(f"{ref}, {net or 'no net'} / {other or 'no net'}: {need:g} mm")
    return list(dict.fromkeys(out))


def part_copper(book: kr.RuleBook, board: Any, creepage: bool = True) -> list[tuple[str, str, str]]:
    """Return (net, reference, kind) of the copper of each part a (creepage) rule names: pads, zones, what is drawn."""
    found = {(p.GetNetname(), drawings.ref_of(f), "Pad") for f in board.GetFootprints() for p in f.Pads()}
    found |= {(z.GetNetname(), drawings.part_of(z), "Zone") for z, _layer in bc.zones_of(board)
              if z.GetParentFootprint()}
    found |= {(net, ref, "Graphic") for net, _side, _shape, ref in drawings.on_copper(board) if ref}
    return sorted(piece for piece in found if book.names_part(piece[1], creepage))


def idle_rules(book: kr.RuleBook, board: Any) -> list[str]:
    """Return the names of the rules on distances that fit no copper of the board: a slip in a name, or no use for them.

    Any layer will do, and a condition that may fit counts as one that does.
    """
    alike = collections.Counter[str]()
    names = net_names(board)
    items = [some("", kind) for kind in KINDS] if "" in names else []
    for net in sorted(names - {""}):   # of nets no rule can tell apart two are enough: a net and another one
        alike[book.alias(net)] += 1
        if alike[book.alias(net)] <= 2:
            items += [some(net, kind) for kind in KINDS]
    items += [some(net, kind, ref) for net, ref, kind in part_copper(book, board, creepage=False)]
    asking = [r for r in book.rules if "creepage" in r.mins or max(r.air.values(), default=0.0) >= LEAST]
    return [rule.name for rule in asking if rule.test is not None and not any(
        rule.test(a, b, book) is not False for a, b in itertools.product(items, repeat=2))]


def notes(book: kr.RuleBook, board: Any, idle: Sequence[str]) -> list[str]:
    """Return what no distance tells of the creepage rules and this board; idle: what idle_rules() found."""
    out = []
    if idle:
        out.append(f"no copper of this board fits {', '.join(map(repr, idle))}: is a net, class or part in it "
                   "misspelt?")
    if small := beyond_nets(book, board, small=True):
        out.append(f"a creepage rule asks more of a part than of its nets: {'; '.join(small[:MOST_NAMED])}. Under "
                   f"{LEAST:g} mm that is not measured here: KiCad's DRC judges it, on pours too if they are filled")
    if cones := sorted({drawings.ref_of(f) for f in board.GetFootprints() for p in f.Pads()
                        if not bc.plated(p) and surface.widest_hole(p) > max(p.GetDrillSizeX(), p.GetDrillSizeY())}):
        out.append(f"the countersunk or stepped holes of {', '.join(cones)} are measured as straight ones: the way "
                   "through them to the other side may be shorter than said")
    if empty := bc.unfilled([(z, layer) for z, layer in bc.zones_of(board) if drawings.part_of(z)]):
        out.append(f"copper zones of parts are empty, and kicad-cli doesn't fill them: {', '.join(empty)}. If they get "
                   "copper later, no distance to it was measured")
    return out


def read_rules(pcb: Path) -> kr.RuleBook:
    """Return the rules beside a board file, telling what was unclear; stop when they are missing or unreadable."""
    pro = pcb.with_suffix(".kicad_pro")
    if not pro.is_file():
        raise BoardError(f"no project file {pro}: the net classes are in it")
    try:
        book = kr.load(pro, board=pcb)
    except ValueError as e:
        raise BoardError(str(e)) from None
    if book.rules:
        rule_probe.need_accepted(pcb.with_suffix(".kicad_dru"), pcb)
    for warning in book.warnings:
        notices.warn(warning, "rules")
    return book


def rules_of(pcb: Path) -> kr.RuleBook:
    """Return read_rules(); stop when there is no creepage rule too."""
    book = read_rules(pcb)
    if not asks(book):
        raise BoardError(f"no creepage rule in {pcb.with_suffix('.kicad_dru').name}: "
                         "nothing to measure against")
    return book


def asks(book: kr.RuleBook) -> bool:
    """Return True if any rule asks a creepage distance: without one there is nothing to measure."""
    return any(rule.mins.get("creepage", 0.0) >= TINY for rule in book.rules)


class Ruler:
    """Measures the distances of one board. What is slow to make, its copper by net and its walls, is made once."""

    def __init__(self, board: Any, book: kr.RuleBook, zones: bc.Zones | None = None,
                 degree: int = surface.DEGREE) -> None:
        """Read a board's copper; stop where a rule or a plated edge can't be judged.

        zones: see copper_of(). degree: pollution degree.
        """
        if missed := beyond_nets(book, board):
            raise BoardError("a rule asks more of a part than of its nets, not measured here: "
                             + "; ".join(missed[:MOST_NAMED]))
        if book.edge_plating:
            raise BoardError("the board's edge is plated (board setup): that copper is in no drawing, so it can't be "
                             "measured")
        self.board, self.book = board, book
        area, how = bc.cut_area(board), method_of(board, degree)
        self.copper = {net: {layer: bc.trimmed(area, shape) for layer, shape in sides.items()}
                       for net, sides in bc.copper_of(board, zones).items()}
        self.own = book.own_pad_creepage()   # per part: what it accepts between its own pads
        self.strict = stricter(book, board, self.own)
        self.thick, self.ground = how.thick, surface.Surface(bc.outline(board), how.thick, how.groove)
        self._pads = bc.pads_of(board, self.own)
        self._close = bc.close_pieces(self.copper)
        self.band = functools.cache(self._band)   # by the distance looked for
        self._edge = functools.cache(self._near_wall)
        self._rule = functools.cache(functools.partial(rule_behind, book))
        self._zones = zones

    @functools.cached_property
    def air(self) -> air_gaps.Air:
        """Return what measures through the air."""
        return air_gaps.Air(self.board, self.book, self._zones)

    def _band(self, most: float) -> Any:
        """Return the board near a wall, where a way of most (mm) to the other side may begin."""
        return self.ground.near_wall(max(most - self.thick, bc.SLACK))

    def _near_wall(self, net: str, layer: int, most: float) -> Any:
        """Return a net's copper in that band: the rest can't matter for a way to the other side."""
        return bc.common(self.band(most), self.copper[net][layer])

    def along(self, a: str, b: str, need: float, below: float, most: float) -> Iterator[Gap]:
        """Yield each place where two nets are less than below (mm) apart along the surface.

        need: what the rules ask of the nets, for the text. most: the largest below there will be: what is near a wall
        is worked out once for it.
        """
        import pcbnew
        layers = (pcbnew.F_Cu, pcbnew.B_Cu)
        for layer in layers:
            for spot in self._close(a, b, layer, below - bc.ROUND):
                yield from self._look(a, b, need, below, (self.copper[a][layer], spot, layer, layer))
        if below > self.thick:
            for near, far in (layers, layers[::-1]):
                one = self._edge(a, near, most)
                for spot in bc.spots(bc.meet(one, self._edge(b, far, most), below)):
                    yield from self._look(a, b, need, below, (one, spot, near, far))

    def _look(self, a: str, b: str, need: float, below: float, place: tuple[Any, Any, int, int]) -> Iterator[Gap]:
        """Measure one piece of b against the copper of a near it.

        place: that copper, the piece, and the layer of each; on two layers the way goes over a wall.
        """
        import pcbnew
        one, spot, near, far = place
        parts = [(ref, mine[a][near], mine[b][far]) for ref, mine in self._pads.items() if a in mine and b in mine]
        for x, y, ref in bc.split(one, spot, parts):
            places = bc.spots(bc.meet(x, y, below - bc.ROUND)) if parts else [y]
            for p in close_places.measured(self.ground, x, places, below, need, _sides(near, far)):
                fine = ref and need > p.gap >= self.own[ref] - p.slack
                yield Gap(a, b, side_name(near, far), need, p.gap, pcbnew.ToMM(p.at.x), pcbnew.ToMM(p.at.y),
                          ref if fine else "", self._rule(a, b, need), path=on_page(p.path))

    def own_gaps(self, reach: float = 1.0) -> Iterator[Gap]:
        """Yield where pads of one part come closer than the part's own, stricter rule asks, times reach."""
        import pcbnew
        pads, area = bc.pads_of(self.board, {ref for ref, *_ in self.strict}, 0.0), bc.cut_area(self.board)
        for ref, a, b, need in self.strict:
            below = need * reach
            for near, far in itertools.product((pcbnew.F_Cu, pcbnew.B_Cu), repeat=2):
                one, two = bc.trimmed(area, pads[ref][a][near]), bc.trimmed(area, pads[ref][b][far])
                if near != far:
                    one, two = bc.common(self.band(below), one), bc.common(self.band(below), two)
                places = bc.spots(bc.meet(one, two, below - bc.ROUND))
                for p in close_places.measured(self.ground, one, places, below, need, _sides(near, far)):
                    yield Gap(a, b, side_name(near, far), need, p.gap, pcbnew.ToMM(p.at.x), pcbnew.ToMM(p.at.y),
                              rule=f"own pads of {ref}", path=on_page(p.path))

    def through_air(self, least: float = LEAST, reach: Callable[[float], float] = float,
                    only: air_gaps.Only | None = None) -> list[Gap]:
        """Return where nets are closer through the air than asked (see air_gaps.Air.find)."""
        return [air_gap(p) for p in self.air.find(self.ground, least, reach, only)]


def side_name(near: int | None, far: int | None) -> str:
    """Return where a place is, by the layers of the two pieces of copper."""
    import pcbnew
    return "round the edge" if near != far or near is None else "top" if near == pcbnew.F_Cu else "bottom"


def _sides(near: int, far: int) -> tuple[int, int]:
    """Return two layers as the sides of a way."""
    return air_gaps.side(near), air_gaps.side(far)


def on_page(path: close_places.Path) -> tuple[tuple[float, float, str], ...]:
    """Return a way in KiCad's page coordinates (mm), its sides by name."""
    return tuple((x / 1e6, y / 1e6, "bottom" if side else "top") for x, y, side in path)


def air_gap(p: air_gaps.Place) -> Gap:
    """Return a place too close through the air as a gap."""
    import pcbnew
    return Gap(p.net, p.other, side_name(p.layer, p.layer), p.need, p.gap, pcbnew.ToMM(p.x), pcbnew.ToMM(p.y),
               rule=p.rule, kind=CLEARANCE, path=on_page(p.path))


def check(board: Any, book: kr.RuleBook, zones: bc.Zones | None = None, degree: int = surface.DEGREE) -> list[Gap]:
    """Return every gap smaller than the rules of book ask, along the surface and through the air, accepted ones too.

    zones: see copper_of(). degree: pollution degree.
    """
    return gaps_of(Ruler(board, book, zones, degree))


def gaps_of(ruler: Ruler) -> list[Gap]:
    """Return check() of a board whose copper is read already."""
    todo = pairs(ruler.book, ruler.copper)
    if asks(ruler.book) and not todo and not ruler.strict:   # a rule file of another board, or a net renamed
        raise BoardError("the creepage rules fit no two nets of this board: nothing was measured")
    most = max((need for _a, _b, need in todo), default=TINY)
    out: list[Gap] = []
    progress.say(f"measuring creepage: {len(todo)} net pairs", stage=True)
    for k, (a, b, need) in enumerate(todo, 1):
        progress.say(f"measuring creepage: net pair {k} of {len(todo)}, {len(out)} places too close so far")
        out += ruler.along(a, b, need, need, most)
    progress.say("measuring clearance through the air", stage=True)
    out += ruler.own_gaps()
    out += ruler.through_air()
    return _once(out + [air_gap(p) for p in ruler.air.pours(LEAST)])


def _once(gaps: list[Gap]) -> list[Gap]:
    """Return the gaps without those that read the same: round an edge, a place is found from the top and the bottom."""
    first: dict[str, Gap] = {}
    for g in gaps:
        said = line(g)
        if said not in first or g.gap < first[said].gap:
            first[said] = g
    return list(first.values())


def stricter(book: kr.RuleBook, board: Any, own: dict[str, float]) -> list[tuple[str, str, str, float]]:
    """Return (part, net, net, mm) where a part's own rule asks more between its pads than the nets' rules do.

    Between two pads without a net KiCad measures nothing, nor does this.
    """
    nets = bc.pads_of(board, own)
    return [(ref, a, b, need) for ref, need in own.items() for a, b in itertools.combinations(sorted(nets[ref]), 2)
            if (bc.in_rules(a) or bc.in_rules(b)) and need > max(TINY, needed(book, a, b))]


def class_of(book: kr.RuleBook, net: str) -> str:
    """Return the net classes a net was given, as text; "Default" when it was given none."""
    return ", ".join(c for c in book.net_classes(net) if c != "Default") or "Default"


def nets_of(board: Any) -> set[str]:
    """Return the nets that have copper on a board."""
    return net_names(board) - {""}


def net_names(board: Any) -> set[str]:
    """Return the net names of a board's copper: an empty one for copper without a net."""
    pads = [p for f in board.GetFootprints() for p in f.Pads()]
    names = {item.GetNetname() for item in (*pads, *board.GetTracks(), *(z for z, _ in bc.zones_of(board)))}
    return names | {net or "" for net, _side, _shape, _part in drawings.on_copper(board)}


def same_place(a: Gap, b: Gap) -> bool:
    """Return True if two gaps are the same one, measured on two versions of a board."""
    return ((a.net, a.other, a.layer, a.kind) == (b.net, b.other, b.layer, b.kind)
            and abs(a.gap - b.gap) <= 2 * bc.SLACK and math.dist((a.x, a.y), (b.x, b.y)) <= SAME)


def tell_apart(gaps: list[Gap], pcb: Path, book: kr.RuleBook, degree: int = surface.DEGREE) -> list[Gap]:
    """Return the gaps check() found on a board file, the faults among them with without_tracks set.

    The board is measured once more without its tracks, vias and pours. What is as close then is the doing of the parts,
    or of a drawing on copper: no other track or pour mends it.
    """
    if all(g.part for g in gaps):
        return gaps
    progress.say("once more, without tracks and pours:", stage=True)
    bare = load_board(pcb)
    for track in list(bare.GetTracks()):
        bare.Delete(track)
    try:
        old = check(bare, book, [z for z in bc.zones_of(bare) if drawings.part_of(z[0])], degree)
    except BoardError:   # the nets that need a distance have no other copper: nothing left to measure
        return gaps
    return [g if g.part else replace(g, without_tracks=any(same_place(g, o) for o in old)) for g in gaps]


def line(g: Gap) -> str:
    """Return a gap as a line of text."""
    how = "through the air" if g.kind == CLEARANCE else "along the surface"
    return (f"{'accepted, own pads of ' + g.part if g.part else 'TOO CLOSE'}: {g.net} / {g.other}, {g.layer}, "
            f"{g.gap:.2f} mm of {g.need:g} {how} at ({g.x:.1f}, {g.y:.1f})"
            + (", also without tracks and pours" if g.without_tracks else ""))


def data(g: Gap, brief: bool = False) -> dict[str, object]:
    """Return a gap for the JSON report; brief: without the way between the nets."""
    known = {} if g.without_tracks is None else {"without_tracks": g.without_tracks}
    return {"net": g.net, "other": g.other, "where": g.layer, "kind": g.kind, "needed_mm": g.need,
            "gap_mm": round(g.gap, 3),
            "x_mm": round(g.x, 3), "y_mm": round(g.y, 3), "accepted_part": g.part or None, "rule": g.rule or None,
            **known, **({} if brief else {"path": [[round(x, 3), round(y, 3), side] for x, y, side in g.path]})}
