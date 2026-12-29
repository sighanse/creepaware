"""Answer the router's questions (board_model.Rules) from a board's own rules, as kicad_rules.py reads them."""
from __future__ import annotations

from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_model import Obstacle, drill_of

# obstacle kind -> (KiCad A.Type, A.Pad_Type, plated) of the item the rule conditions see
KINDS = {"pad": ("Pad", "SMD", False), "pad_tht": ("Pad", "Through-hole", True),
         "pad_edge": ("Pad", "Edge connector", False), "pad_npth": ("Pad", "NPTH, mechanical", False),
         "track": ("Track", "", False), "via": ("Via", "", True), "zone": ("Zone", "", False),
         "drawing": ("Graphic", "", False)}
# rule area -> what it keeps out of a route; a pour is not the rules' business (BlockedCells.pour_cells)
AREAS = {"keepout": ("track", "via"), "no_tracks": ("track",), "no_vias": ("via",), "no_pour": ()}


class BoardRules:
    """The router's Rules from a kicad_rules.RuleBook: sizes per net, and how far a mover keeps from an obstacle."""

    def __init__(self, book: kr.RuleBook, widths: dict[str, float] | None = None) -> None:
        """Wrap book; answers are cached (a board asks the same pairs many times).

        widths: track widths (mm) that replace some nets' class width (the plane nets' skeleton and pour neck).
        """
        self.book = book
        self.widths = widths or {}
        self._cache: dict[tuple[object, ...], float] = {}   # inflate() and via_keep() answers, by _key()
        self._sizes: dict[str, tuple[float, tuple[float, float]]] = {}   # net -> track width, via
        self._ref_key: dict[str, str] = {}       # ref -> _named(), so parts the rules don't tell apart share answers
        self._width: dict[str, float] = {}       # net -> width()
        self._via: dict[str, tuple[float, float]] = {}   # net -> via()

    def width(self, net: str) -> float:
        """Return net's track width (mm): an override replaces the class width, never a rule's track_width minimum."""
        if net not in self._width:
            self._width[net] = (max(self.widths[net], self.book.min_width(net)) if net in self.widths
                                else self.book.width(net))
        return self._width[net]

    def same_kind(self, ob: Obstacle) -> tuple[object, ...]:
        """Return what the answers of inflate(), air() and via_keep() for ob depend on besides the net asked for.

        Two obstacles with the same value get the same answers: a caller may ask for one of them.
        """
        return (ob.net, ob.kind, bool(ob.ref), self._named(ob.ref), drill_of(ob), ob.clearance, ob.opening)

    def _named(self, ref: str) -> str:
        """Return a part's reference if a rule names it, else "": the other parts look alike to the rules."""
        if ref not in self._ref_key:
            self._ref_key[ref] = ref if self.book.names_part(ref) else ""
        return self._ref_key[ref]

    def via(self, net: str) -> tuple[float, float]:
        """Return net's via (diameter, drill) in mm."""
        if net not in self._via:   # asked each time the router goes through a route's copper
            self._via[net] = self.book.via(net)
        return self._via[net]

    def inflate(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return how far (mm) a mover's centre ("track" or "via") of net keeps from obstacle."""
        key = self._key(net, obstacle, mover)
        if key not in self._cache:
            self._cache[key] = self._inflate(net, obstacle, mover)
        return self._cache[key]

    def air(self, net: str, obstacle: Obstacle, mover: str) -> float:
        """Return inflate() without the creepage rules: enough where a slot makes the way round long enough."""
        if obstacle.kind not in KINDS or (obstacle.net and obstacle.net == net):
            return self.inflate(net, obstacle, mover)
        key = self._key(net, obstacle, "air " + mover)
        if key not in self._cache:
            half = self.width(net) / 2 if mover == "track" else self.via(net)[0] / 2
            gap = self.book.clearance(*self._pair(net, obstacle, mover))
            self._cache[key] = max(half + max(gap, self._own_gap(obstacle)), self._from_hole(net, obstacle, mover))
        return self._cache[key]

    def creepage(self, net: str, obstacle: Obstacle) -> float:
        """Return the way (mm) along the surface the rules ask between a track of net and an obstacle's copper."""
        if obstacle.kind not in KINDS or (obstacle.net and obstacle.net == net):
            return 0.0
        key = self._key(net, obstacle, "creepage")
        if key not in self._cache:
            self._cache[key] = self.book.creepage(*self._pair(net, obstacle, "track"))
        return self._cache[key]

    def clearance(self, net: str, obstacle: Obstacle) -> float:
        """Return the way (mm) through the air the rules ask between a track of net and an obstacle's copper."""
        if obstacle.kind not in KINDS or (obstacle.net and obstacle.net == net):
            return 0.0
        key = self._key(net, obstacle, "clearance")
        if key not in self._cache:
            self._cache[key] = self.book.clearance(*self._pair(net, obstacle, "track"))
        return self._cache[key]

    def _pair(self, net: str, ob: Obstacle, mover: str) -> tuple[kr.Item, kr.Item]:
        """Return the items rule conditions see: a mover of net and the copper of ob."""
        kind, pad_type, plated = KINDS.get(ob.kind, ("Pad", "", True))
        hole = None if ob.kind in {"pad_tht", "pad_npth"} else (0.0, 0.0)   # copper doesn't tell
        return (kr.Item(net, "Track" if mover == "track" else "Via"),
                kr.Item(ob.net, kind, ob.ref, plated, pad_type, hole))

    def _key(self, net: str, ob: Obstacle, ask: str) -> tuple[object, ...]:
        """Return the cache key of a question about net and ob: all the rules can see, no more.

        A net counts as its alias (RuleBook.alias) with its own sizes, so nets the rules treat alike share entries.
        A ref is kept only when a rule names it, so the parts of a board share entries. A drill with no ref is a
        via's (drill_item), which rules may treat differently from a pad's.
        """
        kind = "via hole" if ob.kind == "hole" and not ob.ref else ob.kind
        if net not in self._sizes:
            self._sizes[net] = self.width(net), self.via(net)
        same = 2 if not ob.net else int(ob.net == net)   # no net, the same net or another: _inflate() asks
        return (self.book.alias(net), self._sizes[net], self.book.alias(ob.net), same, kind, self._named(ob.ref),
                ask, drill_of(ob), ob.clearance, ob.opening)

    def via_keep(self, net: str, obstacle: Obstacle) -> float:
        """Return how far (mm) a via centre of net keeps from a pad, a via or a drill, the net's own included.

        KiCad checks two gaps within one net too. The physical hole clearance counts both ways: from the via's hole
        to a pad or another via's ring, and from a drill to the via's own ring. Between two drills the hole-to-hole
        gap comes on top. Everything else 0: inflate() covers it.
        """
        drill = obstacle.kind in ("hole", "npth")
        if not (drill or obstacle.kind == "via" or obstacle.kind.startswith("pad")):
            return 0.0
        key = self._key(net, obstacle, "via_keep")
        if key not in self._cache:
            ring, hole = (size / 2 for size in self.via(net))
            if drill:
                me, owner = kr.Item(net, "Via"), drill_item(obstacle)
                asked = [(ring, self.book.physical_hole_gap(owner, me)), (hole, self.book.hole_hole(me, owner))]
            else:
                asked = [(hole, self.book.physical_hole_gap(*self._pair(net, obstacle, "via")))]
            self._cache[key] = max((half + gap for half, gap in asked if gap > 0), default=0.0)
        return self._cache[key]

    def least_width(self, net: str) -> float:
        """Return the thinnest track (mm) the board and its rules allow net."""
        return self.book.min_width(net)

    def reason(self, net: str, obstacle: Obstacle, mover: str) -> str:
        """Return which setting asks for the gap between a mover of net and obstacle, for explain.py."""
        named = {"edge": "board edge clearance", "keepout": "no copper allowed there",
                 "no_tracks": "no tracks allowed there", "no_vias": "no vias allowed there", "npth": "hole clearance",
                 "hole": "hole clearance", "mask": "the bare copper would touch another net's"}
        if obstacle.kind in named:
            return named[obstacle.kind]
        if obstacle.net == net:
            return "no via in a pad" if obstacle.kind.startswith("pad") else "hole clearance"
        if self._from_hole(net, obstacle, mover) >= self.inflate(net, obstacle, mover) > 0:
            return "hole clearance"
        kind, pad_type, plated = KINDS.get(obstacle.kind, ("Pad", "", True))
        me = kr.Item(net, "Track" if mover == "track" else "Via")
        other = kr.Item(obstacle.net, kind, obstacle.ref, plated, pad_type)
        if self._own_gap(obstacle) > self.book.spacing(me, other):
            return ("clearance set on the pad itself" if obstacle.clearance >= self._own_gap(obstacle)
                    else "the pad's opening in the solder mask")
        return self.book.spacing_source(me, other)

    def _inflate(self, net: str, ob: Obstacle, mover: str) -> float:
        """Return inflate()'s answer from the rules (uncached)."""
        dia, drill = self.via(net)
        half = self.width(net) / 2 if mover == "track" else dia / 2
        me = kr.Item(net, "Track" if mover == "track" else "Via")
        if ob.kind == "edge":
            return half + self.book.edge_gap(me)
        if ob.kind in AREAS:
            return half if mover in AREAS[ob.kind] else 0.0
        if ob.kind in ("hole", "npth"):   # a drill: copper keeps the hole gap, a via's hole the hole-to-hole gap
            owner = drill_item(ob)
            gap = 0.0 if ob.net and ob.net == net else self.book.hole_gap(owner, me)
            if mover == "via":
                return max(half + gap, drill / 2 + self.book.hole_hole(me, owner))
            return half + gap if gap else 0.0
        if ob.net and ob.net == net:
            return 0.0
        if ob.kind == "mask":   # bare copper of another net may not lie in the opening
            return half + self.book.mask_gap
        return max(half + max(self.book.spacing(*self._pair(net, ob, mover)), self._own_gap(ob)),
                   self._from_hole(net, ob, mover))

    def _from_hole(self, net: str, ob: Obstacle, mover: str) -> float:
        """Return how far a via's centre keeps from copper of another net for its hole's sake; 0 for a track.

        It decides where the via's ring is narrow: the hole clearance reaches further than the ring and its gap.
        """
        if mover == "track":
            return 0.0
        return self.via(net)[1] / 2 + self.book.hole_gap(*self._pair(net, ob, mover))

    def _own_gap(self, ob: Obstacle) -> float:
        """Return the gap (mm) a pad asks for itself: its own clearance, or past its opening in the solder mask.

        KiCad lets a pad's own clearance replace the net class's, a smaller one too; here it can only add.
        """
        return max(ob.clearance, ob.opening + self.book.mask_gap if ob.opening > 0 else 0.0)


def drill_item(ob: Obstacle) -> kr.Item:
    """Return the item rule conditions see for a drill obstacle: a pad, plated ("hole") or not ("npth"), or a via.

    A drill with no footprint reference is a via's: only pads belong to a part.
    """
    if ob.kind == "hole" and not ob.ref:
        return kr.Item(ob.net, "Via")
    size = drill_of(ob)
    return kr.Item(ob.net, "Pad", ob.ref, ob.kind == "hole",
                   "NPTH, mechanical" if ob.kind == "npth" else "Through-hole", (size, size))
