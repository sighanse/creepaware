"""What is on a KiCad board: parts, pads, tracks, vias, zones, drawings, outline (needs pcbnew).

A board is KiCad's own object, which the rest of the package only passes on. What is on it is given as the items below,
made anew at each call. Coordinates and lengths are whole nanometres, y goes down, and angles turn anticlockwise.
"""
from __future__ import annotations

import functools
import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any, TypeVar

from creepaware._internal.areas import FINE, Area, Bounds, rectangle, side_by_side
from creepaware._internal.kicad.convert import given, taken
from creepaware._internal.kicad.module import pcbnew

TOP, BOTTOM = LAYERS = (0, 2)     # KiCad's numbers of the outer copper layers
MASKS = (1, 3)                    # and of the solder mask on them
NAMELESS = "(no reference)"
OVERBAR = 0.4   # of a text's height, how far a bar over it may lie past KiCad's outline of the text
Place = tuple[int, int]
Joined = TypeVar("Joined", bound="Item")   # what joined_groups() sorts

SMD, THROUGH, EDGE, UNPLATED = "SMD", "Through-hole", "Edge connector", "NPTH, mechanical"   # as KiCad's rules say it


def side(layer: int) -> int:
    """Return an outer layer as a side: 0 top, 1 bottom."""
    return int(layer != TOP)


def _place(at: Any) -> Place:
    return at.x, at.y


# ---------------------------------------------------------------- items

class Item:
    """Anything on a board. raw: KiCad's own object, for this folder only."""

    def __init__(self, raw: Any) -> None:
        """Take KiCad's object."""
        self.raw = raw

    @property
    def id(self) -> str:
        """Return the id that tells it from all others, as in the file and in KiCad's reports."""
        return str(self.raw.m_Uuid.AsString())

    @property
    def net(self) -> str:
        """Return its net, "" for none."""
        return str(self.raw.GetNetname()) if hasattr(self.raw, "GetNetname") else ""

    @property
    def ref(self) -> str:
        """Return the reference of the part it belongs to, "" for one of the board's own."""
        part = self.raw.GetParentFootprint()
        return Part(part).ref if part else ""

    @property
    def at(self) -> Place:
        """Return where it is."""
        return _place(self.raw.GetPosition())

    @property
    def layers(self) -> list[int]:
        """Return the copper layers it is on, inner ones too."""
        return list(self.raw.GetLayerSet().CuStack())

    def on(self, layer: int) -> bool:
        """Return True if it is on a layer, of copper or solder mask."""
        return bool(self.raw.IsOnLayer(layer))

    def copper(self, layer: int, grow: int = 0, error: int = FINE, inside: bool = False) -> Area:
        """Return its copper on a layer, larger by grow; round shapes drawn outside the true ones, or inside."""
        out = pcbnew.SHAPE_POLY_SET()
        self.raw.TransformShapeToPolygon(out, layer, grow, error,
                                         pcbnew.ERROR_INSIDE if inside else pcbnew.ERROR_OUTSIDE)
        return taken(out)

    def touches(self, area: Area, layer: int, within: int = 0) -> bool:
        """Return True if an area comes upon its true shape on a layer, or nearer to it than within."""
        return bool(given(area).Collide(self.raw.GetEffectiveShape(layer), within))


class Drilled(Item):
    """A pad or a via."""

    def _drill(self) -> int:
        raise NotImplementedError

    @property
    def widest_hole(self) -> int:
        """Return the width of its hole, any countersink, counterbore or backdrill included."""
        raw = self.raw
        plain = (pcbnew.PAD_DRILL_POST_MACHINING_MODE_UNKNOWN, pcbnew.PAD_DRILL_POST_MACHINING_MODE_NOT_POST_MACHINED)
        return max(self._drill(), raw.GetTopBackdrillSize() or 0, raw.GetBottomBackdrillSize() or 0,
                   *(size for mode, size in ((raw.GetFrontPostMachiningMode(), raw.GetFrontPostMachiningSize()),
                                             (raw.GetBackPostMachiningMode(), raw.GetBackPostMachiningSize()))
                     if mode not in plain))


class Pad(Drilled):
    """A pad of a part; an unplated hole is one too."""

    @property
    def number(self) -> str:
        """Return its number, "" for none."""
        return str(self.raw.GetNumber())

    @property
    def part(self) -> Part:
        """Return the part it belongs to."""
        return Part(self.raw.GetParentFootprint())

    @property
    def kind(self) -> str:
        """Return SMD, THROUGH, EDGE or UNPLATED."""
        return {pcbnew.PAD_ATTRIB_PTH: THROUGH, pcbnew.PAD_ATTRIB_CONN: EDGE,
                pcbnew.PAD_ATTRIB_NPTH: UNPLATED}.get(self.raw.GetAttribute(), SMD)

    @property
    def drill(self) -> Place:
        """Return the width and height of its hole as drawn, 0 for none."""
        return self.raw.GetDrillSizeX(), self.raw.GetDrillSizeY()

    def _drill(self) -> int:
        return max(self.drill)

    @property
    def has_hole(self) -> bool:
        """Return True if it has a hole."""
        return bool(self.raw.HasHole())

    @property
    def plated(self) -> bool:
        """Return True if it has a plated hole: its wall is copper on both sides, also past the pad."""
        return self.kind == THROUGH and self.has_hole

    @property
    def bare_hole(self) -> bool:
        """Return True for an unplated hole without copper round it, which KiCad keeps as a pad."""
        return bool(self.kind == UNPLATED and self.raw.GetSizeX() <= self.raw.GetDrillSizeX()
                    and self.raw.GetSizeY() <= self.raw.GetDrillSizeY())

    def hole(self, grow: int = 0, error: int = FINE, inside: bool = False) -> Area:
        """Return its hole, larger by grow."""
        out = pcbnew.SHAPE_POLY_SET()
        self.raw.TransformHoleToPolygon(out, grow, error, pcbnew.ERROR_INSIDE if inside else pcbnew.ERROR_OUTSIDE)
        return taken(out)

    def form(self, layer: int) -> str:
        """Return how its copper is drawn: circle, oval, rect, rounded (or chamfered), or other."""
        if any(_place(self.raw.GetOffset(layer))):   # not round its middle
            return "other"
        return {pcbnew.PAD_SHAPE_CIRCLE: "circle", pcbnew.PAD_SHAPE_OVAL: "oval", pcbnew.PAD_SHAPE_RECT: "rect",
                pcbnew.PAD_SHAPE_ROUNDRECT: "rounded",
                pcbnew.PAD_SHAPE_CHAMFERED_RECT: "rounded"}.get(self.raw.GetShape(layer), "other")

    def rounded(self, layer: int) -> bool:
        """Return True for a rectangle with its corners cut or round, wherever it lies."""
        return self.raw.GetShape(layer) in (pcbnew.PAD_SHAPE_ROUNDRECT, pcbnew.PAD_SHAPE_CHAMFERED_RECT)

    def extent(self, layer: int) -> Place:
        """Return its width and height before it is turned."""
        return _place(self.raw.GetSize(layer))

    def true_outline(self, layer: int) -> Area:
        """Return KiCad's own outline of its copper, never smaller than that."""
        return taken(pcbnew.SHAPE_POLY_SET(self.raw.GetEffectivePolygon(layer, pcbnew.ERROR_OUTSIDE)))

    def middle(self, layer: int) -> Place:
        """Return the middle of its copper, which may lie beside its hole."""
        return _place(self.raw.ShapePos(layer))

    @property
    def degrees(self) -> float:
        """Return how far it is turned."""
        return float(self.raw.GetOrientationDegrees())

    @property
    def radians(self) -> float:
        """Return how far it is turned."""
        return float(self.raw.GetOrientation().AsRadians())

    @property
    def clearance(self) -> int:
        """Return the clearance set for it, else for its part, else 0."""
        own = self.raw.GetLocalClearance()
        if own is None:
            own = self.raw.GetParentFootprint().GetLocalClearance()
        return int(own or 0)

    def mask_margin(self, sides: Collection[int]) -> int:
        """Return how far its opening in the solder mask reaches past it on one of these sides (0, 1), at least 0."""
        return max([0, *(self.raw.GetSolderMaskExpansion(mask) for k, mask in enumerate(MASKS)
                         if k in sides and self.on(mask))])

    def near(self, box: Bounds) -> bool:
        """Return True if the box round it meets another one."""
        own = self.raw.GetBoundingBox()
        return bool(own.GetLeft() <= box[2] and box[0] <= own.GetRight()
                    and own.GetTop() <= box[3] and box[1] <= own.GetBottom())

    # thermal spokes

    @property
    def spoke_degrees(self) -> float:
        """Return the angle of its thermal spokes."""
        return float(self.raw.GetThermalSpokeAngleDegrees())

    def spoke_radians(self, layer: int, degrees: float) -> float:
        """Return which way its first spoke points on the board at an angle set for its spokes.

        KiCad counts that angle the other way round for every shape that isn't round; test_thermal_spokes.py has it
        draw them all.
        """
        shape, (wide, high) = self.raw.GetShape(layer), self.extent(layer)
        circle = shape == pcbnew.PAD_SHAPE_CIRCLE or (shape == pcbnew.PAD_SHAPE_OVAL and wide == high)
        way = 1 if circle else -1
        return float(self.radians + way * math.radians(degrees))

    def turn_spokes(self, degrees: float) -> None:
        """Set the angle of its thermal spokes."""
        self.raw.SetThermalSpokeAngleDegrees(degrees)

    @property
    def thermal_gap(self) -> int | None:
        """Return the gap of a thermal relief set for it alone, None when there is none."""
        gap: int | None = self.raw.GetLocalThermalGapOverride()
        return gap

    @property
    def spoke_width(self) -> int | None:
        """Return the width of thermal spokes set for it alone, None when there is none."""
        width: int | None = self.raw.GetLocalThermalSpokeWidthOverride()
        return width


class Track(Item):
    """A piece of track."""

    @property
    def width(self) -> int:
        """Return how wide it is."""
        return int(self.raw.GetWidth())

    @property
    def start(self) -> Place:
        """Return one end."""
        return _place(self.raw.GetStart())

    @property
    def end(self) -> Place:
        """Return the other end."""
        return _place(self.raw.GetEnd())


class Arc(Track):
    """A round piece of track."""

    @property
    def mid(self) -> Place:
        """Return the place between its ends that gives it its bulge."""
        return _place(self.raw.GetMid())

    @property
    def radius(self) -> float:
        """Return its radius."""
        return float(self.raw.GetRadius())

    def bend(self, mid: tuple[float, float]) -> None:
        """Set the place (mm) that gives it its bulge."""
        self.raw.SetMid(pcbnew.VECTOR2I_MM(*mid))


class Via(Drilled):
    """A via."""

    @property
    def drill(self) -> int:
        """Return the width of its hole as drawn."""
        return int(self.raw.GetDrillValue())

    def _drill(self) -> int:
        return self.drill

    def width(self, layer: int) -> int:
        """Return its width on a layer: it may have one of its own on each."""
        return int(self.raw.GetWidth(layer))


class Zone(Item):
    """A zone of copper, or a rule area."""

    def __init__(self, raw: Any) -> None:
        """Take KiCad's object."""
        super().__init__(raw)
        self._fills: dict[int, Area] = {}

    @property
    def name(self) -> str:
        """Return its name, "" for none."""
        return str(self.raw.GetZoneName())

    @property
    def rule_area(self) -> bool:
        """Return True if it is no copper but tells what may not be there."""
        return bool(self.raw.GetIsRuleArea())

    @property
    def teardrop(self) -> bool:
        """Return True if it is a teardrop, which KiCad keeps as a small zone."""
        return bool(self.raw.IsTeardropArea())

    @property
    def forbids(self) -> dict[str, bool]:
        """Return what a rule area keeps out."""
        return {"no_tracks": self.raw.GetDoNotAllowTracks(), "no_vias": self.raw.GetDoNotAllowVias(),
                "no_pour": self.raw.GetDoNotAllowZoneFills()}

    @functools.cached_property
    def outline(self) -> Area:
        """Return it as drawn, before it is filled."""
        return taken(pcbnew.SHAPE_POLY_SET(self.raw.Outline()))

    def filled(self, layer: int) -> bool:
        """Return True if it has copper on a layer: KiCad says "has fills" of an emptied zone too."""
        return bool(self.raw.HasFilledPolysForLayer(layer) and self.raw.GetFilledPolysList(layer).OutlineCount())

    def fill(self, layer: int) -> Area:
        """Return its copper on a layer as it was last filled; nothing when it never was."""
        if layer not in self._fills:
            self._fills[layer] = (taken(pcbnew.SHAPE_POLY_SET(self.raw.GetFilledPolysList(layer))) if self.filled(layer)
                                  else Area())
        return self._fills[layer]

    @property
    def filled_size(self) -> int:
        """Return how large all its copper is (nm2)."""
        area: float = self.raw.CalculateFilledArea()
        return round(area)

    @property
    def box(self) -> Bounds:
        """Return the box round it."""
        box = self.raw.GetBoundingBox()
        return box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom()

    @property
    def priority(self) -> int:
        """Return its priority over other zones."""
        return int(self.raw.GetAssignedPriority())

    @property
    def thermal_gap(self) -> int:
        """Return the gap it keeps from a pad it joins with spokes."""
        return int(self.raw.GetThermalReliefGap())

    @property
    def spoke_width(self) -> int:
        """Return the width of its thermal spokes."""
        return int(self.raw.GetThermalReliefSpokeWidth())

    @property
    def least_width(self) -> int:
        """Return the width below which it has no copper."""
        return int(self.raw.GetMinThickness())


class Drawn(Item):
    """A text, line or other shape drawn on any layer."""

    @property
    def visible(self) -> bool:
        """Return False for a text that isn't shown."""
        return not hasattr(self.raw, "IsVisible") or bool(self.raw.IsVisible())

    def covered(self, layer: int) -> Area:
        """Return an area that covers it on a layer.

        A text counts as KiCad's box round it, a little more than its strokes; one in a text box with the box, as it may
        be longer; one of a dimension with its lines. KiCad's Python doesn't give the cells of a table, so a text longer
        than its cell isn't seen.
        """
        out = self.copper(layer).merged()
        if not out:   # a dimension or a table: KiCad gives no outline, so the box round it
            box = self.raw.GetBoundingBox()
            out = rectangle(box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom())
        if isinstance(self.raw, (pcbnew.PCB_TEXTBOX, pcbnew.PCB_DIMENSION_BASE)):
            text = pcbnew.SHAPE_POLY_SET()
            self.raw.TransformTextToPolySet(text, 0, FINE, pcbnew.ERROR_OUTSIDE)
            out = side_by_side((out, taken(text)))
        if isinstance(self.raw, pcbnew.EDA_TEXT) and (more := self._past_outline()):
            out = out.grown(more, sharp=True)
        return out.merged()   # an empty text has no box: nothing is left

    def _past_outline(self) -> int:
        """Return how far a text may be plotted past KiCad's outline of it.

        That outline leaves out a bar over the text, and part of the strokes when their width is left to KiCad.
        """
        text = self.raw
        bar = int(OVERBAR * text.GetTextHeight()) if "~{" in text.GetShownText(True) else 0
        return int(bar + (0 if text.GetTextThickness() else text.GetEffectiveTextPenWidth()))

    @property
    def is_arc(self) -> bool:
        """Return True if it is an arc."""
        return isinstance(self.raw, pcbnew.PCB_SHAPE) and self.raw.GetShape() == pcbnew.SHAPE_T_ARC

    @property
    def start(self) -> Place:
        """Return one end of a line or an arc."""
        return _place(self.raw.GetStart())

    @property
    def end(self) -> Place:
        """Return the other end."""
        return _place(self.raw.GetEnd())

    @property
    def mid(self) -> Place:
        """Return the place that gives an arc its bulge."""
        return _place(self.raw.GetArcMid())

    def bend(self, mid: tuple[float, float]) -> None:
        """Set the place (mm) that gives an arc its bulge."""
        self.raw.SetArcGeometry(self.raw.GetStart(), pcbnew.VECTOR2I_MM(*mid), self.raw.GetEnd())


class Part:
    """A part (footprint)."""

    def __init__(self, raw: Any) -> None:
        """Take KiCad's object."""
        self.raw = raw

    @property
    def id(self) -> str:
        """Return the id that tells it from all others."""
        return str(self.raw.m_Uuid.AsString())

    @property
    def name(self) -> str:
        """Return its reference as in the file, "" for none."""
        return str(self.raw.GetReference())

    @property
    def ref(self) -> str:
        """Return its reference; never "", which would say to a rule: of no part."""
        return self.name or NAMELESS

    @property
    def at(self) -> Place:
        """Return where it is."""
        return _place(self.raw.GetPosition())

    @property
    def mask_bridges(self) -> bool:
        """Return True if KiCad lets its openings in the solder mask reach over several nets."""
        return bool(self.raw.AllowSolderMaskBridges())

    @property
    def pads(self) -> list[Pad]:
        """Return its pads."""
        return [Pad(pad) for pad in self.raw.Pads()]

    @property
    def zones(self) -> list[Zone]:
        """Return the zones that belong to it."""
        return [Zone(zone) for zone in self.raw.Zones()]

    @property
    def drawn(self) -> list[Drawn]:
        """Return the shapes and texts drawn in it, its fields included."""
        return [Drawn(item) for item in (*self.raw.GraphicalItems(), *self.raw.GetFields())]


# ---------------------------------------------------------------- the board

def version() -> str:
    """Return KiCad's version as major.minor."""
    return str(pcbnew.GetMajorMinorVersion())


def build() -> str:
    """Return KiCad's version in full."""
    return str(pcbnew.GetBuildVersion())


def load(path: str) -> Any:
    """Return a board file as a board, None for one KiCad doesn't take for a board.

    Raise OSError or RuntimeError when it can't read it.
    """
    return pcbnew.LoadBoard(path)


def save(board: Any, path: str) -> bool:
    """Write a board to a file; return False when KiCad could not: it raises nothing."""
    return bool(board.Save(path))


def net_names(board: Any) -> list[str]:
    """Return the names of a board's nets, "" for no net among them."""
    return [str(name) for name in board.GetNetsByName()]


def parts(board: Any) -> list[Part]:
    """Return every part."""
    return [Part(part) for part in board.GetFootprints()]


def pads(board: Any) -> list[Pad]:
    """Return the pads of every part."""
    return [pad for part in parts(board) for pad in part.pads]


def tracks(board: Any) -> list[Track | Via]:
    """Return every piece of track and every via."""
    return [Via(item) if isinstance(item, pcbnew.PCB_VIA) else Arc(item) if isinstance(item, pcbnew.PCB_ARC)
            else Track(item) for item in board.GetTracks()]


def zones(board: Any) -> list[Zone]:
    """Return every zone and rule area, then those that belong to a part."""
    return [*own_zones(board), *(zone for part in parts(board) for zone in part.zones)]


def own_zones(board: Any) -> list[Zone]:
    """Return the zones and rule areas that belong to no part."""
    return [Zone(zone) for zone in board.Zones()]


def drawings(board: Any) -> list[Drawn]:
    """Return what is drawn on the board itself, not in a part."""
    return [Drawn(item) for item in board.GetDrawings()]


def has_teardrops(board: Any) -> bool:
    """Return whether KiCad draws teardrops on a board, or has drawn some."""
    return any(zone.teardrop for zone in own_zones(board)) or any(
        item.GetTeardropsEnabled() for item in (*board.GetPads(), *board.GetTracks()))


def area_of(board: Any, holes: bool) -> tuple[Area, bool]:
    """Return a board's area without its cut-outs, and if its outline is closed. holes: unplated ones are out too."""
    out = pcbnew.SHAPE_POLY_SET()
    closed = board.GetBoardPolygonOutlines(out, False, None, False, holes)
    return taken(out), bool(closed)


def edges_box(board: Any) -> Bounds:
    """Return the box round a board's outline."""
    box = board.GetBoardEdgesBoundingBox()
    return box.GetX(), box.GetY(), box.GetX() + box.GetWidth(), box.GetY() + box.GetHeight()


def thickness(board: Any) -> int:
    """Return how thick a board is."""
    return int(board.GetDesignSettings().GetBoardThickness())


def least_groove(board: Any) -> int:
    """Return the width a slot must have to count, as set for the board."""
    return int(board.GetDesignSettings().m_MinGrooveWidth)


def layer_name(board: Any, layer: int) -> str:
    """Return what a board calls a layer."""
    return str(board.GetLayerName(layer))


def inner_layers(board: Any) -> list[str]:
    """Return the names of a board's inner copper layers."""
    return [layer_name(board, x) for x in board.GetEnabledLayers().CuStack() if x not in LAYERS]


def joined_groups(board: Any, by_net: Mapping[str, Sequence[Joined]]) -> dict[str, list[list[Joined]]]:
    """Return the items given per net in groups that copper joins, as KiCad sees it with the zones as filled."""
    board.BuildConnectivity()
    joined, out = board.GetConnectivity(), {}
    for net, things in by_net.items():
        groups, left = [], {thing.id: thing for thing in things}
        while left:
            first = next(iter(left))
            near = {first, *(item.m_Uuid.AsString() for item in joined.GetConnectedItems(left[first].raw))}
            groups.append([thing for key, thing in left.items() if key in near])
            left = {key: thing for key, thing in left.items() if key not in near}
        out[net] = groups
    return out


def delete(board: Any, things: Iterable[Item]) -> None:
    """Take items off a board."""
    for thing in things:
        board.Delete(thing.raw)
