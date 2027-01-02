"""The command `pour` on the demo board: distances, vias, spokes, options and what it refuses."""
from __future__ import annotations

import contextlib
import io
import itertools
import json
import math
import random
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import (  # noqa: E402 (after the skip)
    board_files,
    check_board,
    demo_board,
    final_checks,
    gap_check,
    marked_copy,
    picture,
    pour_board,
)
from creepaware._internal.areas import polygon  # noqa: E402
from creepaware._internal.geometry import Capsule, Circle, Outline, Polygon, distance, nm  # noqa: E402
from creepaware._internal.kicad.convert import given  # noqa: E402
from creepaware._internal.pour_board import main  # noqa: E402
from creepaware._internal.pour_shape import ROUND, widened, within  # noqa: E402
from creepaware._internal.route_signals import main as route  # noqa: E402
from creepaware._internal.router_settings import Settings  # noqa: E402
from creepaware._internal.sigroute import Router  # noqa: E402
from creepaware.tests import test_sigroute as flat  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the pour")


@pytest.fixture(scope="module")
def routed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return the demo board, routed, with a ground zone that comes too close once KiCad fills it."""
    folder = tmp_path_factory.mktemp("pour")
    assert demo_board.main(["--out", str(folder / "demo.kicad_pcb"), "--close"]) == 0
    route([str(folder / "demo.kicad_pcb"), "--out", str(folder / "routed.kicad_pcb"), "--no-drc"])
    return folder / "routed.kicad_pcb"


@pytest.fixture(scope="module")
def poured(routed: Path) -> tuple[Path, dict[str, Any], str]:
    """Return the board poured with --replace, the report and what the command said, for tests that only read them."""
    out, before = routed.with_name("poured.kicad_pcb"), routed.read_bytes()
    with contextlib.redirect_stdout(io.StringIO()) as said:
        code, report = run(routed, out, "--replace")
    assert code == 0
    assert routed.read_bytes() == before
    return out, report, said.getvalue()


def run(board: Path, out: Path, *more: str) -> tuple[int, dict[str, Any]]:
    """Pour on board into out; return the exit code and the report."""
    report = out.with_suffix(".json")
    code = main([str(board), "--out", str(out), "--json", str(report), *more])
    return code, json.loads(report.read_text(encoding="utf-8"))


def test_the_pour_keeps_what_kicads_own_fill_does_not(poured: tuple[Path, dict[str, Any], str],
                                                      tmp_path: Path) -> None:
    """With --replace nothing is too close, by the check and by KiCad; without it the old zone still is (next test)."""
    out, report, said = poured
    assert report["ok"]
    assert report["zones_taken_off"] == 2
    assert report["stitching_vias"] > 50
    few = [f"{f['pad']} {f['side']}: {f['spokes']} of 4" for f in report["few_spokes"]]
    assert f"fewer than 4 whole thermal spokes: {len(few)}\n" in said
    assert all(line in said for line in few)
    assert check_board.main([str(out)]) == 0
    found = final_checks.violations(final_checks.drc(out, tmp_path / "drc.json"))
    assert "creepage" not in {kind for kind, _at in found}



def test_problems_are_marked_in_a_copy(routed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Beside the old zone the pour fails: --mark shows each place of the report, on a copy that measures the same."""
    out, marked = tmp_path / "both.kicad_pcb", tmp_path / "marked.kicad_pcb"
    code, report = run(routed, out, "--mark", str(marked))
    assert code == 1
    assert report["failed"] == ["safety_distances"]
    drawn = [d for d in pcbnew.LoadBoard(str(marked)).GetDrawings() if d.GetLayerName() == marked_copy.LAYER]
    at = {(round(d.GetCenter().x / 1e6, 2), round(d.GetCenter().y / 1e6, 2)) for d in drawn
          if d.GetClass() == "PCB_SHAPE" and d.GetShape() == pcbnew.SHAPE_T_CIRCLE}
    close = report["distances"]["too_close"]
    assert close
    assert all(any(math.dist((g["x_mm"], g["y_mm"]), p) <= picture.SAME + 0.01 for p in at) for g in close)
    assert any("pour of routed.kicad_pcb" in d.GetText() and "FAILED: safety_distances" in d.GetText()
               for d in drawn if d.GetClass() == "PCB_TEXT")
    capsys.readouterr()
    told = []
    for board in (out, marked):
        assert check_board.main([str(board)]) == 1
        told.append([x for x in capsys.readouterr().out.splitlines() if x.startswith("TOO CLOSE")])
    assert told[0] == told[1] != []


def test_vias_that_are_there_count(poured: tuple[Path, dict[str, Any], str], tmp_path: Path) -> None:
    """Pouring again on a poured board adds next to no vias."""
    one, first, _said = poured
    code, second = run(one, tmp_path / "two.kicad_pcb", "--replace")
    assert code == 0
    assert second["stitching_vias"] < first["stitching_vias"] / 10


def test_pitch_sets_the_vias(routed: Path, poured: tuple[Path, dict[str, Any], str], tmp_path: Path) -> None:
    """Twice the usual distance gives far fewer vias."""
    _code, wide = run(routed, tmp_path / "wide.kicad_pcb", "--replace", "--pitch", str(2 * pour_board.PITCH))
    assert wide["stitching_vias"] < poured[1]["stitching_vias"] / 2


def outside(before: Path, after: Path) -> float:
    """Return how much copper (mm2) of after's ground zones and new vias lies outside before's ground zones.

    Worked out from the two files alone. A line of 2 um round the old outlines is left to rounding.
    """
    old, new = pcbnew.LoadBoard(str(before)), pcbnew.LoadBoard(str(after))
    there, out = {tuple(via.GetPosition()) for via in old.GetTracks() if via.GetClass() == "PCB_VIA"}, 0.0
    for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
        drawn, copper = pcbnew.SHAPE_POLY_SET(), pcbnew.SHAPE_POLY_SET()
        for zone in old.Zones():
            if zone.GetNetname() == "GND" and not zone.GetIsRuleArea() and zone.IsOnLayer(layer):
                drawn.BooleanAdd(zone.Outline())
        drawn.Inflate(2000, pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, 100)
        for zone in new.Zones():
            if zone.GetNetname() == "GND" and not zone.IsTeardropArea() and zone.HasFilledPolysForLayer(layer):
                copper.BooleanAdd(zone.GetFilledPolysList(layer))
        for via in new.GetTracks():
            if via.GetClass() == "PCB_VIA" and tuple(via.GetPosition()) not in there:
                via.TransformShapeToPolygon(copper, layer, 0, 1000, pcbnew.ERROR_INSIDE)
        copper.BooleanSubtract(drawn)
        out += copper.Area() / 1e12
    return out


def test_the_outline_is_kept(routed: Path, poured: tuple[Path, dict[str, Any], str], tmp_path: Path) -> None:
    """With --keep-outline no copper leaves the zones that were drawn; with --replace some does."""
    code, report = run(routed, tmp_path / "kept.kicad_pcb", "--keep-outline")
    assert code == 0
    assert (report["zones_taken_off"], report["zones"]) == (2, 2)
    assert report["stitching_vias"] > 50
    assert outside(routed, tmp_path / "kept.kicad_pcb") == 0
    assert outside(routed, poured[0]) > 100


def test_an_outline_with_a_hole_on_one_side(routed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The hole stays free, the other side gets no copper and so no vias, and a pad left out is named."""
    board = pcbnew.LoadBoard(str(routed))
    for zone in list(board.Zones()):
        if zone.IsOnLayer(pcbnew.B_Cu):
            board.Delete(zone)
    zone = board.Zones()[0]
    box, mm = zone.GetBoundingBox(), pcbnew.FromMM
    at = next(p for f in board.Footprints() if f.GetReference() == "J3" for p in f.Pads() if p.GetNetname() == "GND"
              ).GetPosition()
    assert box.Contains(at)
    hole = zone.Outline().NewHole()
    for dx, dy in ((-3, -3), (3, -3), (3, 3), (-3, 3)):
        zone.Outline().Append(at.x + mm(dx), at.y + mm(dy), 0, hole)
    holed = tmp_path / "holed.kicad_pcb"
    board.Save(str(holed))
    board_files.copy_rules(routed, holed)
    code, report = run(holed, tmp_path / "kept.kicad_pcb", "--keep-outline")
    assert code == 1
    assert report["stitching_vias"] == 0
    assert any("J3" in place["at"] for place in report["not_joined"])
    assert "a pad outside the outlines" in capsys.readouterr().out
    assert outside(holed, tmp_path / "kept.kicad_pcb") == 0


def test_the_cells_inside_an_outline() -> None:
    """Half a neck of copper, or the whole ring of a via, fits between a cell's middle and the outline; no less."""
    router = Router(flat.board([flat.pad("GND", 4, 4)]), flat.FlatRules(), Settings(cell=0.2))
    edge = flat.square(9.03, 8.07, 5)
    drawn = polygon((nm(x), nm(y)) for x, y in edge.pts)
    cells = within([drawn, drawn], router, "GND")
    for c in range(router.grid.n):
        x, y = router.grid.centre(c)
        deep = min(x - 4.03, 14.03 - x, y - 3.07, 13.07 - y)
        for inside, most in ((cells.copper[0], router.rules.width("GND") / 2),
                             (cells.copper[1], router.rules.width("GND") / 2),
                             (cells.via, router.rules.via("GND")[0] / 2)):
            assert inside[c] == (deep >= most) or abs(deep - most) < 0.001


def test_a_curved_outline(routed: Path, tmp_path: Path) -> None:
    """A side drawn as a curve is kept like a straight one, and no two zones of the pour overlap."""
    def curved(polygon: re.Match[str]) -> str:
        """Return the outline of a zone with its left side as a curve."""
        points = [(float(x), float(y)) for x, y in re.findall(r"\(xy (\S+) ([^\s)]+)\)", polygon[0])]
        left, top = map(min, zip(*points, strict=True))
        right, bottom = map(max, zip(*points, strict=True))
        return (f"(polygon (pts (xy {right} {top}) (xy {right} {bottom}) (xy {left + 12} {bottom}) (arc "
                f"(start {left + 12} {bottom}) (mid {left + 4} {(top + bottom) / 2}) (end {left + 12} {top}))))")

    drawn = tmp_path / "curved.kicad_pcb"
    whole = re.compile(r"\(polygon\s*\(pts.*?\)\s*\)\s*\)", re.DOTALL)
    text, count = whole.subn(curved, routed.read_text(encoding="utf-8"))
    drawn.write_text(text, encoding="utf-8")
    board_files.copy_rules(routed, drawn)
    assert count == sum(zone.Outline().ArcCount() for zone in pcbnew.LoadBoard(str(drawn)).Zones()) == 2
    code, report = run(drawn, tmp_path / "kept.kicad_pcb", "--keep-outline")
    assert code == 0
    assert report["not_joined"] == []
    assert outside(drawn, tmp_path / "kept.kicad_pcb") == 0


def test_no_outline_to_keep(routed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Without a zone of the net there is nothing to keep to: the command stops rather than pour everywhere."""
    with pytest.raises(SystemExit) as stop:
        run(routed, tmp_path / "none.kicad_pcb", "--net", "DRIVE", "--keep-outline")
    assert stop.value.code == 2
    assert "no zone of DRIVE" in capsys.readouterr().err
    assert not (tmp_path / "none.kicad_pcb").exists()


def test_a_board_without_creepage_rules(routed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Its verdict would say nothing of the distances: the command stops before it pours, and says how to go on."""
    bare = tmp_path / "bare.kicad_pcb"
    shutil.copyfile(routed, bare)
    shutil.copyfile(routed.with_suffix(".kicad_pro"), bare.with_suffix(".kicad_pro"))   # the net classes, no rules
    with pytest.raises(SystemExit) as stop:
        run(bare, tmp_path / "none.kicad_pcb", "--replace")
    assert stop.value.code == 2
    assert "--no-creepage-rules" in capsys.readouterr().err
    assert not (tmp_path / "none.kicad_pcb").exists()


def test_what_is_said_of_the_distances(poured: tuple[Path, dict[str, Any], str]) -> None:
    """The result of the distance check stands on the screen, not only in the report."""
    assert "safety distances, pours filled: 0 place(s) too close" in poured[2]


def test_another_net(routed: Path, tmp_path: Path) -> None:
    """--net pours the net it names; under a zone of another net there is no room for it."""
    with pytest.raises(SystemExit):
        run(routed, tmp_path / "none.kicad_pcb", "--net", "DRIVE")
    board = pcbnew.LoadBoard(str(routed))
    for zone in list(board.Zones()):
        board.Delete(zone)
    bare = tmp_path / "bare.kicad_pcb"
    board.Save(str(bare))
    board_files.copy_rules(routed, bare)
    code, report = run(bare, tmp_path / "other.kicad_pcb", "--net", "DRIVE")
    assert code == 0
    assert report["net"] == "DRIVE"


@pytest.mark.parametrize(("options", "said"), [
    (["--net", "NOSUCH"], "NOSUCH"),
    (["--cell", "0.4"], "too coarse"),
    (["--pitch", "0.5"], "1 to 100"),
    (["--width", "0"], "--width"),
])
def test_refusals(routed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], options: list[str],
                  said: str) -> None:
    """A wrong option stops the command before anything is written."""
    with pytest.raises(SystemExit) as stop:
        main([str(routed), "--out", str(tmp_path / "no.kicad_pcb"), *options])
    assert stop.value.code == 2
    assert said in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_the_input_is_never_replaced(routed: Path) -> None:
    """--out can't name the board that is read, --overwrite or not."""
    with pytest.raises(SystemExit):
        main([str(routed), "--out", str(routed), "--overwrite"])


def test_inner_layers_are_refused(routed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A via would go through copper there, so no option lets such a board through."""
    board = pcbnew.LoadBoard(str(routed))
    board.SetCopperLayerCount(4)
    four = tmp_path / "four.kicad_pcb"
    board.Save(str(four))
    board_files.copy_rules(routed, four)
    with pytest.raises(SystemExit):
        main([str(four), "--out", str(tmp_path / "no.kicad_pcb")])
    assert "4 copper layers" in capsys.readouterr().err


def test_a_small_rule_for_a_part_goes_to_kicad(routed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The distance check can't measure it, so KiCad's DRC runs with creepage on the poured board, and counts."""
    board = tmp_path / "small.kicad_pcb"
    shutil.copyfile(routed, board)
    board_files.copy_rules(routed, board)
    part = next(p for p in pcbnew.LoadBoard(str(routed)).GetPads() if p.GetNetname() == "DRIVE").GetParentFootprint()
    with board.with_suffix(".kicad_dru").open("a", encoding="utf-8") as rules:
        rules.write(f"""(rule "small part"
  (condition "A.memberOfFootprint('{part.GetReference()}') && B.Type == 'Zone'")
  (constraint creepage (min 0.9mm)))\n""")
    asked: list[str] = []

    def drc(pcb: Path, report: Path) -> dict[str, Any]:
        asked.append(pcb.name)
        return final_checks.drc(pcb, report)

    monkeypatch.setattr(pour_board, "drc", drc)
    code, report = run(board, tmp_path / "out.kicad_pcb", "--replace")
    assert asked == ["before.kicad_pcb", "out.kicad_pcb"]
    assert (code == 0) == ("creepage" not in report["drc"]["new_violations"])


def test_filling_the_result_again_changes_nothing(routed: Path, tmp_path: Path) -> None:
    """What was judged is what the next fill gives, the teardrops included."""
    board = pcbnew.LoadBoard(str(routed))
    for pad in board.GetPads():
        pad.SetTeardropsEnabled(True)
        if pad.GetNetname() == "GND":   # teardrops of the pour's own net: they follow its shape
            for dx, dy in ((3, 0), (-3, 0), (0, 3), (0, -3)):
                stub = pcbnew.PCB_TRACK(board)
                stub.SetStart(pad.GetPosition())
                stub.SetEnd(pad.GetPosition() + pcbnew.VECTOR2I(pcbnew.FromMM(dx), pcbnew.FromMM(dy)))
                stub.SetWidth(pcbnew.FromMM(0.3))
                stub.SetNet(pad.GetNet())
                board.Add(stub)
    drops = tmp_path / "drops.kicad_pcb"
    board.Save(str(drops))
    board_files.copy_rules(routed, drops)
    gap_check.fill(drops)   # teardrops for the old pour
    run(drops, tmp_path / "out.kicad_pcb", "--replace")   # the added tracks may cross others: no matter here

    def copper() -> list[tuple[bool, float]]:
        zones = pcbnew.LoadBoard(str(tmp_path / "out.kicad_pcb")).Zones()
        return sorted((z.IsTeardropArea(), round(z.GetFilledArea() / 1e12, 3)) for z in zones if not z.GetIsRuleArea())

    judged = copper()
    assert any(drop for drop, _area in judged)
    gap_check.fill(tmp_path / "out.kicad_pcb")
    assert copper() == judged


def test_a_board_too_big_for_the_memory_is_refused(routed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """The command says so before it lays the grid."""
    monkeypatch.setattr(pour_board, "free_memory", lambda: 1000.0)
    with pytest.raises(SystemExit) as stop:
        main([str(routed), "--out", str(tmp_path / "no.kicad_pcb")])
    assert stop.value.code == 2
    assert "GB of memory" in capsys.readouterr().err


def star(corners: int, turned: bool = False) -> Polygon:
    """Return a star with this many corners round (1, 1), its points wound the other way when turned."""
    at = [(1 + r * math.cos(a), 1 + r * math.sin(a)) for k in range(corners)
          for r, a in [((2.0, 0.8)[k % 2], 2 * math.pi * k / corners)]]
    return Polygon(tuple(reversed(at) if turned else at))


@pytest.mark.parametrize("by", [0.0, 0.3, 2.0])
@pytest.mark.parametrize("shape", [Circle(1, 2, 0.5), Capsule(0, 0, 3, 1, 0.4), Capsule(2, 2, 2, 2, 0.3),
                                   Polygon(((0, 0), (3, 0), (3, 1), (1, 1), (1, 3), (0, 3))),
                                   Polygon(tuple((1 + 2 * math.cos(a / 150), 1 + 2 * math.sin(a / 150))
                                                 for a in range(942))), star(9 * 2), star(9 * 2, turned=True)])
def test_widened_covers_the_distance_and_hardly_more(shape: Circle | Capsule | Polygon, by: float) -> None:
    """Every point nearer than the distance lies in the wider shape, none much farther off does."""
    rng, wide = random.Random(1), given(widened(shape, by))  # noqa: S311 (test points)
    many = Outline(shape, by + 1) if isinstance(shape, Polygon) and len(shape.pts) > 100 else None

    def off(x: float, y: float) -> float:
        """Return how far a point is from the shape; of one with many sides only what is less than by + 1 counts."""
        return many.distance(x, y) if many else distance(shape, x, y)

    for _ in range(4000):
        x, y = rng.uniform(-4, 7), rng.uniform(-4, 7)
        away, inside = off(x, y), wide.Contains(pcbnew.VECTOR2I_MM(x, y))
        assert inside if away < by - 1e-5 else not inside or away <= by + 2 * ROUND + 0.001
    for k in range(wide.OutlineCount()):   # a side that cut a little off would slip between the points
        chain = wide.Outline(k)
        ends = [(chain.CPoint(n).x / 1e6, chain.CPoint(n).y / 1e6) for n in range(chain.PointCount())]
        for (x0, y0), (x1, y1) in itertools.pairwise([*ends, ends[0]]):
            for t in (0.0, 0.25, 0.5, 0.75):
                assert off(x0 + t * (x1 - x0), y0 + t * (y1 - y0)) >= by - 1e-5


def test_a_round_edge_of_many_sides_is_widened_at_once() -> None:
    """A zone's outline may have thousands of short sides: the wider one has no more corners for that."""
    ring = Polygon(tuple((20 * math.cos(k * math.tau / 3600), 20 * math.sin(k * math.tau / 3600))
                         for k in range(3600)))
    assert widened(ring, 4.0).corners <= 2 * 3600
