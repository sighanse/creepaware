"""Compare what the router reads from a board with KiCad's own outlines: each kind of pad, and all copper of a board."""
from __future__ import annotations

import itertools
import math
import random
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")   # comes with KiCad; without it this module is skipped
from creepaware._internal import board_copper, board_files, board_reader, drawings  # noqa: E402 (after the skip)
from creepaware._internal.board_model import Obstacle  # noqa: E402
from creepaware._internal.errors import BoardError  # noqa: E402
from creepaware._internal.geometry import Capsule, Circle, Polygon, Pt  # noqa: E402
from creepaware._internal.kicad import board as kb  # noqa: E402
from creepaware._internal.kicad.convert import given  # noqa: E402
from creepaware._internal.walls import STEP  # noqa: E402
from creepaware.tests import random_boards  # noqa: E402

FINE = 1000   # nm, how far KiCad's outline may be off the curve
SHAPES = {name: getattr(pcbnew, f"PAD_SHAPE_{name}") for name in
          ("CIRCLE", "OVAL", "RECT", "ROUNDRECT", "CHAMFERED_RECT", "TRAPEZOID")}
FILLED_UP = {"ROUNDRECT", "CHAMFERED_RECT"}   # taken with their corners


def as_kicad(shape: Circle | Capsule | Polygon) -> Any:
    """Return one of the router's shapes as a KiCad polygon."""
    out = pcbnew.SHAPE_POLY_SET()
    if isinstance(shape, Polygon):
        out.NewOutline()
        for x, y in shape.pts:
            out.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
        return out
    ends = (shape.x, shape.y) * 2 if isinstance(shape, Circle) else (shape.x1, shape.y1, shape.x2, shape.y2)
    line = pcbnew.PCB_SHAPE(None, pcbnew.SHAPE_T_SEGMENT)
    line.SetStart(pcbnew.VECTOR2I_MM(*ends[:2]))
    line.SetEnd(pcbnew.VECTOR2I_MM(*ends[2:]))
    line.SetWidth(pcbnew.FromMM(2 * shape.r))
    line.TransformShapeToPolygon(out, pcbnew.F_Cu, 0, FINE, pcbnew.ERROR_INSIDE)
    return out


def left_over(a: Any, b: Any) -> float:
    """Return how much of a (mm²) lies outside b."""
    rest = pcbnew.SHAPE_POLY_SET(a)
    rest.BooleanSubtract(b)
    return float(rest.Area()) / 1e12


@pytest.mark.parametrize(("name", "size", "turn", "offset"), list(itertools.product(
    SHAPES, ((3.0, 1.0), (1.0, 3.0), (2.0, 2.0)), (0, 90, 30, -115), ((0.0, 0.0), (0.7, 0.0), (0.0, -0.4)))))
def test_a_pad_is_where_kicad_has_it(name: str, size: tuple[float, float], turn: float,
                                     offset: tuple[float, float]) -> None:
    """None of its copper may lie outside; beside the corners filled up there may be no more than KiCad has."""
    board = pcbnew.BOARD()
    part = pcbnew.FOOTPRINT(board)
    pad = pcbnew.PAD(part)
    pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
    pad.SetLayerSet(pad.SMDMask())
    pad.SetShape(pcbnew.F_Cu, SHAPES[name])
    pad.SetSize(pcbnew.F_Cu, pcbnew.VECTOR2I_MM(size[0], size[0] if name == "CIRCLE" else size[1]))
    if name == "TRAPEZOID":
        pad.SetDelta(pcbnew.F_Cu, pcbnew.VECTOR2I_MM(0.0, 0.5))
    if name == "CHAMFERED_RECT":
        pad.SetChamferRectRatio(pcbnew.F_Cu, 0.3)
        pad.SetChamferPositions(pcbnew.F_Cu, 1)   # the top left corner
    pad.SetOffset(pcbnew.F_Cu, pcbnew.VECTOR2I_MM(*offset))
    pad.SetPosition(pcbnew.VECTOR2I_MM(20.0, 30.0))
    pad.SetOrientationDegrees(turn)
    truth = pcbnew.SHAPE_POLY_SET()
    pad.TransformShapeToPolygon(truth, pcbnew.F_Cu, 0, FINE, pcbnew.ERROR_INSIDE)
    taken = as_kicad(board_reader.pad_shape(kb.Pad(pad), pcbnew.F_Cu))
    assert left_over(truth, taken) < 0.01
    corners = 0.12 * min(size) ** 2 if name in FILLED_UP else 0.0
    assert left_over(taken, truth) < 0.03 + corners


def scatter(board: Any, rng: random.Random) -> None:
    """Add tracks, arcs and vias of the board's nets anywhere on it."""
    box, nets = board.GetBoardEdgesBoundingBox(), [p.GetNet() for p in board.GetPads() if p.GetNetname()]

    def place() -> Any:
        return pcbnew.VECTOR2I(box.GetX() + int(rng.random() * box.GetWidth()),
                               box.GetY() + int(rng.random() * box.GetHeight()))

    for kind in (pcbnew.PCB_TRACK, pcbnew.PCB_ARC, pcbnew.PCB_VIA) * 6:
        item = kind(board)
        item.SetNet(rng.choice(nets))
        item.SetPosition(place())
        item.SetWidth(pcbnew.FromMM(rng.uniform(0.2, 2.0)))
        if kind is pcbnew.PCB_VIA:
            item.SetDrill(pcbnew.FromMM(0.15))
        else:
            item.SetLayer(rng.choice((pcbnew.F_Cu, pcbnew.B_Cu)))
            item.SetEnd(place())
        if kind is pcbnew.PCB_ARC:
            item.SetMid(place())   # anywhere on the arc, as other programs write it
        board.Add(item)
        if kind is pcbnew.PCB_ARC:
            try:
                board_files.centre_arcs(board)
            except BoardError:   # more than half a circle beside that point
                board.Delete(item)


def seen(board: Any) -> dict[tuple[str, int], Any]:
    """Return the copper of each net and side (0 top) as the router reads it, as KiCad polygons."""
    out: dict[tuple[str, int], Any] = {}
    for ob in board_reader.read_board(board).obstacles:
        if ob.net and ob.kind != "hole":
            for side in ob.layers:
                out.setdefault((ob.net, side), pcbnew.SHAPE_POLY_SET()).BooleanAdd(as_kicad(ob.shape))
    return out


@pytest.mark.parametrize("seed", range(8))
def test_all_copper_of_a_board_is_read_where_kicad_has_it(seed: int, tmp_path: Path) -> None:
    """What the router doesn't see it would lay a track on: per net and side nothing is missing, and little is added."""
    random_boards.make(tmp_path / "x.kicad_pcb", seed)
    board = pcbnew.LoadBoard(str(tmp_path / "x.kicad_pcb"))
    scatter(board, random.Random(seed))  # noqa: S311 (test boards)
    truth = {(net, 0 if layer == pcbnew.F_Cu else 1): given(shape)
             for net, both in board_copper.copper_of(board, []).items() if not net.startswith(board_copper.NO_NET)
             for layer, shape in both.items() if shape}
    taken = seen(board)
    assert taken.keys() == truth.keys()
    for key, shape in truth.items():
        area = float(shape.Area()) / 1e12
        assert left_over(shape, taken[key]) < 0.02 + 0.002 * area, key
        assert left_over(taken[key], shape) < 0.2 + 0.1 * area, key


def test_the_edge_and_holes_are_read_where_they_are(tmp_path: Path) -> None:
    """The edge has no width, and a hole is as wide as its widest part."""
    random_boards.make(tmp_path / "x.kicad_pcb", 6)   # with screw holes
    board = pcbnew.LoadBoard(str(tmp_path / "x.kicad_pcb"))
    found = board_reader.read_board(board).obstacles
    rim = pcbnew.SHAPE_POLY_SET()
    board.GetBoardPolygonOutlines(rim, False)
    around = [rim.Outline(i) for i in range(rim.OutlineCount())]
    around += [rim.Hole(i, k) for i in range(rim.OutlineCount()) for k in range(rim.HoleCount(i))]
    edges = [ob.shape for ob in found if ob.kind == "edge"]
    assert all(isinstance(e, Capsule) and e.r == 0 for e in edges)
    assert math.isclose(sum(math.dist((e.x1, e.y1), (e.x2, e.y2)) for e in edges if isinstance(e, Capsule)),
                        sum(c.Length() for c in around) / 1e6, rel_tol=1e-3)
    holes = sorted((p.GetPosition().x / 1e6, p.GetPosition().y / 1e6, max(p.GetDrillSizeX(), p.GetDrillSizeY()) / 2e6)
                   for p in board.GetPads() if p.HasHole())
    assert holes
    assert sorted((ob.shape.x, ob.shape.y, ob.shape.r) for ob in found
                  if ob.kind in {"hole", "npth"} and isinstance(ob.shape, Circle)) == holes


def arc_track(folder: Path, sweep: float, share: float) -> Path:
    """Write a board with one arc track round (30, 30), its middle point at that share of the sweep; return its path."""
    board = pcbnew.BOARD()
    arc = pcbnew.PCB_ARC(board)
    for put, turn in ((arc.SetStart, 0.0), (arc.SetMid, sweep * share), (arc.SetEnd, sweep)):
        put(pcbnew.VECTOR2I_MM(30 + 10 * math.cos(math.radians(turn)), 30 + 10 * math.sin(math.radians(turn))))
    arc.SetWidth(pcbnew.FromMM(0.5))
    arc.SetLayer(pcbnew.F_Cu)
    board.Add(arc)
    edge = pcbnew.PCB_SHAPE(board, pcbnew.SHAPE_T_RECT)
    edge.SetLayer(pcbnew.Edge_Cuts)
    edge.SetStart(pcbnew.VECTOR2I_MM(10, 10))
    edge.SetEnd(pcbnew.VECTOR2I_MM(50, 50))
    board.Add(edge)
    path = folder / "arc.kicad_pcb"
    board.Save(str(path))
    return path


@pytest.mark.parametrize(("sweep", "share"), [(90, 0.5), (90, 0.2), (-180, 0.1), (270, 0.4), (340, 0.5)])
def test_an_arc_is_measured_where_it_is(sweep: float, share: float, tmp_path: Path) -> None:
    """KiCad's polygon of an arc is only right when the point on it is its middle."""
    board = board_files.load_board(arc_track(tmp_path, sweep, share))
    (both,) = board_copper.copper_of(board, []).values()
    for part in (0.1, 0.5, 0.9):
        turn = math.radians(sweep * part)
        assert given(both[pcbnew.F_Cu]).Contains(pcbnew.VECTOR2I_MM(30 + 10 * math.cos(turn), 30 + 10 * math.sin(turn)))


@pytest.mark.parametrize(("sweep", "share"), [(270, 0.2), (340, 0.9)])
def test_an_arc_the_gerber_files_would_change_is_refused(sweep: float, share: float, tmp_path: Path) -> None:
    """KiCad 10 plots the short way round there, while its DRC checks the long one."""
    with pytest.raises(BoardError, match="draw it again"):
        board_files.load_board(arc_track(tmp_path, sweep, share))


@pytest.mark.parametrize(("sweep", "share"), [(90, 0.5), (90, 0.2), (180, 0.4), (270, 0.4)])
def test_a_drawn_arc_is_measured_where_it_is(sweep: float, share: float, tmp_path: Path) -> None:
    """The same for copper drawings: what counts is the arc KiCad plots."""
    turns = [math.radians(sweep * part) for part in (0, share, 1, 0.5)]
    x, y = ([30 + 10 * of(turn) for turn in turns] for of in (math.cos, math.sin))
    path = tmp_path / "arc.kicad_pcb"
    path.write_text(f"""(kicad_pcb (version 20260206) (generator "x") (general (thickness 1.6)) (paper "A4")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
 (gr_arc (start {x[0]:.6f} {y[0]:.6f}) (mid {x[1]:.6f} {y[1]:.6f}) (end {x[2]:.6f} {y[2]:.6f})
  (stroke (width 0.2) (type default)) (layer "F.Cu")))""", encoding="utf-8")
    ((_net, side, shape, _part),) = drawings.on_copper(board_files.load_board(path))
    assert side == 0
    assert given(shape).Contains(pcbnew.VECTOR2I_MM(x[3], y[3]))


def board_of(folder: Path, things: str, edge: str = "(end 40 40)") -> Any:
    """Return a board of 40 mm with these things on it, as KiCad reads it from a file."""
    path = folder / "one.kicad_pcb"
    path.write_text(f"""(kicad_pcb (version 20260206) (generator "x") (general (thickness 1.6)) (paper "A4")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (1 "F.Mask" user) (3 "B.Mask" user) (25 "Edge.Cuts" user))
 (gr_rect (start 0 0) {edge} (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts"))
 {things})""", encoding="utf-8")
    return board_files.load_board(path)


def of_kind(found: list[Obstacle], kind: str) -> list[Obstacle]:
    """Return the obstacles of one kind."""
    return [ob for ob in found if ob.kind == kind]


def corners(ob: Obstacle) -> set[Pt]:
    """Return the corners of an obstacle that is a polygon."""
    assert isinstance(ob.shape, Polygon)
    return {(round(x, 3), round(y, 3)) for x, y in ob.shape.pts}


SQUARE = "(polygon (pts (xy 10 10) (xy 20 10) (xy 20 20) (xy 10 20)))"
AREA = f"""(zone (layers "B.Cu") (hatch edge 0.5) (keepout (tracks {{}}) (vias {{}}) (pads allowed) (copperpour {{}})
 (footprints allowed)) (fill (thermal_gap 0.5) (thermal_bridge_width 0.5)) {SQUARE})"""


@pytest.mark.parametrize(("forbidden", "kinds"), [
    ("", []), ("t", ["no_tracks"]), ("v", ["no_vias"]), ("p", ["no_pour"]), ("tv", ["no_tracks", "no_vias"]),
    ("tvp", ["keepout"])])
def test_a_rule_area_keeps_off_what_it_forbids(forbidden: str, kinds: list[str], tmp_path: Path) -> None:
    """Tracks, vias or pours, each by itself and on the area's own layers; with none of them it is no obstacle."""
    text = AREA.format(*("not_allowed" if what in forbidden else "allowed" for what in "tvp"))
    found = [ob for ob in board_reader.read_board(board_of(tmp_path, text)).obstacles if ob.kind != "edge"]
    assert [(ob.kind, ob.net, sorted(ob.layers), corners(ob)) for ob in found] == [
        (kind, "", [1], {(10, 10), (20, 10), (20, 20), (10, 20)}) for kind in kinds]


def test_a_filled_zone_is_copper_and_a_planned_one_is_reserved(tmp_path: Path) -> None:
    """What is filled counts where it is filled; what is planned (--reserve) as it is drawn."""
    zone = f"""(zone (net "A") (layer "F.Cu") (hatch edge 0.5) (connect_pads (clearance 0.2)) (min_thickness 0.25)
 (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5)) {SQUARE}
 (filled_polygon (layer "F.Cu") (pts (xy 11 11) (xy 19 11) (xy 19 19))))"""
    board = board_of(tmp_path, zone + AREA.format(*["not_allowed"] * 3))
    (fill,) = of_kind(board_reader.read_board(board).obstacles, "zone")
    assert (fill.net, sorted(fill.layers), corners(fill)) == ("A", [0], {(11, 11), (19, 11), (19, 19)})
    (plan,) = board_reader.reserved(board)   # the rule area is no pour
    assert (plan.net, sorted(plan.layers), corners(plan)) == ("A", [0], {(10, 10), (20, 10), (20, 20), (10, 20)})


def test_a_via_has_its_hole_and_a_drawing_its_outline(tmp_path: Path) -> None:
    """The hole counts by itself: rules may ask more of it than of the copper round it."""
    found = board_reader.read_board(board_of(tmp_path, """
 (via (at 5 6) (size 1.2) (drill 0.5) (layers "F.Cu" "B.Cu") (net "A"))
 (gr_rect (start 10 10) (end 20 20) (stroke (width 0) (type default)) (fill yes) (layer "B.Cu"))""")).obstacles
    assert [(ob.net, sorted(ob.layers), ob.shape) for kind in ("via", "hole") for ob in of_kind(found, kind)] == [
        ("A", [0, 1], Circle(5, 6, 0.6)), ("A", [0, 1], Circle(5, 6, 0.25))]
    (drawn,) = of_kind(found, "drawing")
    assert (drawn.net, sorted(drawn.layers)) == ("", [1])


@pytest.mark.parametrize(("part", "pad", "gap", "mask"), [
    ("", "", 0, 0), ("(clearance 0.7)", "", 0.7, 0), ("(clearance 0.7)", "(clearance 0.4)", 0.4, 0),
    ("", "(solder_mask_margin 0.3)", 0, 0.3), ("", "(solder_mask_margin -0.3)", 0, 0)])
def test_a_pads_own_clearance_and_mask_opening(part: str, pad: str, gap: float, mask: float, tmp_path: Path) -> None:
    """The pad's own goes before its part's; a mask that covers the pad's rim opens nothing past it."""
    found = board_reader.read_board(board_of(tmp_path, f"""(footprint "a:b" (layer "F.Cu") (at 20 20)
 (property "Reference" "U1" (at 0 0) (layer "F.SilkS") (hide yes)) {part} (attr smd)
 (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Mask") (net "A") {pad}))""")).obstacles
    (seen_pad,) = of_kind(found, "pad")
    assert seen_pad.ref == "U1"
    assert seen_pad.clearance == pytest.approx(gap)
    assert seen_pad.opening == pytest.approx(mask)


def test_holes_of_pads(tmp_path: Path) -> None:
    """A plated wall past its pad is copper; an unplated hole has none, and its ring is taken as corners round it."""
    found = board_reader.read_board(board_of(tmp_path, """(footprint "a:b" (layer "F.Cu") (at 20 20)
 (property "Reference" "J1" (at 0 0) (layer "F.SilkS") (hide yes))
 (pad "1" thru_hole rect (at 0 0) (size 2 2) (drill 1 (offset 3 0)) (layers "*.Cu") (net "A"))
 (pad "2" thru_hole circle (at 10 0) (size 2 2) (drill 1) (layers "*.Cu") (net "B"))
 (pad "" np_thru_hole circle (at -10 0) (size 6 6) (drill 3) (layers "*.Cu")))""")).obstacles
    assert [(ob.net, ob.shape) for ob in of_kind(found, "hole")] == [("A", Circle(20, 20, 0.5)),
                                                                     ("B", Circle(30, 20, 0.5))]
    walls = [ob for ob in of_kind(found, "pad_tht") if ob.net == "A" and min(x for x, _ in corners(ob)) < 21]
    assert sorted(side for ob in walls for side in ob.layers) == [0, 1]
    assert len([ob for ob in of_kind(found, "pad_tht") if ob.net == "B"]) == 1   # its wall is under its copper
    assert [ob.shape for ob in of_kind(found, "npth")] == [Circle(10, 20, 1.5)]
    (ring,) = of_kind(found, "pad_npth")
    assert all(3 <= math.dist(p, (10, 20)) < 3.03 for p in corners(ring))


def test_a_pad_in_two_pieces_is_covered_by_one_outline(tmp_path: Path) -> None:
    """The hull round both: a track between them would touch neither, but could not be told from one that does."""
    (found,) = of_kind(board_reader.read_board(board_of(tmp_path, """(footprint "a:b" (layer "F.Cu") (at 20 20)
 (property "Reference" "U1" (at 0 0) (layer "F.SilkS") (hide yes)) (attr smd)
 (pad "1" smd custom (at 0 0) (size 1 1) (layers "F.Cu") (net "A") (options (clearance outline) (anchor rect))
  (primitives (gr_poly (pts (xy 4 -1) (xy 6 -1) (xy 6 1) (xy 4 1)) (width 0) (fill yes)))))""")).obstacles, "pad")
    assert float(as_kicad(found.shape).Area()) / 1e12 == pytest.approx(10.75, rel=0.01)   # with the room between them


def test_every_piece_of_copper_round_an_unplated_hole_counts(tmp_path: Path) -> None:
    """A pad drawn by hand may have copper away from its hole: that is copper too."""
    (found,) = of_kind(board_reader.read_board(board_of(tmp_path, """(footprint "a:b" (layer "F.Cu") (at 20 20)
 (property "Reference" "H1" (at 0 0) (layer "F.SilkS") (hide yes))
 (pad "" np_thru_hole custom (at 0 0) (size 3 3) (drill 2) (layers "F.Cu") (options (clearance outline) (anchor circle))
  (primitives (gr_poly (pts (xy 4 -1) (xy 6 -1) (xy 6 1) (xy 4 1)) (width 0) (fill yes)))))""")).obstacles, "pad_npth")
    xs = [x for x, _y in corners(found)]
    assert min(xs) <= 18.5
    assert max(xs) >= 26


def test_a_via_counts_as_wide_as_its_widest_side(tmp_path: Path) -> None:
    """KiCad can give a via a size of its own on each side."""
    for front, back in ((0.8, 2.0), (2.0, 0.8)):
        found = board_reader.read_board(board_of(tmp_path, f"""(via (at 5 6) (size {front}) (drill 0.5)
 (layers "F.Cu" "B.Cu") (padstack (mode front_inner_back) (layer "Inner" (size {back})) (layer "B.Cu" (size {back})))
 (net "A"))""")).obstacles
        assert [ob.shape for ob in of_kind(found, "via")] == [Circle(5, 6, 1.0)]


def test_a_mask_opening_counts_on_the_side_it_is_on(tmp_path: Path) -> None:
    """A pad open on both sides has it on both; one covered on the bottom only where its copper is bare."""
    for masks, wide in (('"*.Mask"', 0.3), ('"F.Mask"', 0.3), ('"B.Mask"', 0.3), ("", 0.0)):
        found = board_reader.read_board(board_of(tmp_path, f"""(footprint "a:b" (layer "F.Cu") (at 20 20)
 (property "Reference" "U1" (at 0 0) (layer "F.SilkS") (hide yes))
 (pad "1" thru_hole circle (at 0 0) (size 2 2) (drill 1) (layers "*.Cu" {masks}) (net "A")
  (solder_mask_margin 0.3)))""")).obstacles
        assert [ob.opening for ob in of_kind(found, "pad_tht")] == [pytest.approx(wide)]


def test_the_way_to_the_other_side_goes_over_the_edge_and_through_unplated_holes(tmp_path: Path) -> None:
    """Copper 0.5 mm from either has 0.5 mm of board, its thickness and 0.5 mm of board again to go."""
    walls = board_reader.read_board(board_of(tmp_path, """(footprint "a:b" (layer "F.Cu") (at 20 20)
 (property "Reference" "H1" (at 0 0) (layer "F.SilkS") (hide yes))
 (pad "" np_thru_hole circle (at 0 0) (size 2 2) (drill 2) (layers "*.Mask")))""")).walls
    assert walls is not None
    for x, way in ((1.0, 2.6), (18.0, 2.6), (10.0, math.inf)):   # by the edge, by the hole, far from both
        found = walls.way(Circle(x, 20, 0.5), Circle(x, 20, 0.5), 3)
        assert way - STEP <= found <= way + 0.001   # too short is the careful side


def test_an_open_edge_is_told(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Without a closed outline no distance to the edge is kept: that must not pass in silence."""
    board = board_of(tmp_path, '(gr_line (start 50 50) (end 60 50) (stroke (width 0.1) (type default)) '
                               '(layer "Edge.Cuts"))')
    board_reader.read_board(board)
    assert "open or missing" in capsys.readouterr().err
    board_reader.read_board(board_of(tmp_path, ""))
    assert capsys.readouterr().err == ""
