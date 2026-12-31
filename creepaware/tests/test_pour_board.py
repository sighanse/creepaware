"""The command `pour` on the demo board: distances, vias, spokes, options and what it refuses."""
from __future__ import annotations

import itertools
import json
import math
import random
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
    pour_board,
    pour_draw,
)
from creepaware._internal.geometry import Capsule, Circle, Polygon, distance  # noqa: E402
from creepaware._internal.pour_board import main  # noqa: E402
from creepaware._internal.pour_shape import ROUND, widened  # noqa: E402
from creepaware._internal.route_signals import main as route  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the pour")


@pytest.fixture(scope="module")
def routed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return the demo board, routed, with a ground zone that comes too close once KiCad fills it."""
    folder = tmp_path_factory.mktemp("pour")
    assert demo_board.main(["--out", str(folder / "demo.kicad_pcb"), "--close"]) == 0
    route([str(folder / "demo.kicad_pcb"), "--out", str(folder / "routed.kicad_pcb"), "--no-drc"])
    return folder / "routed.kicad_pcb"


def run(board: Path, out: Path, *more: str) -> tuple[int, dict[str, Any]]:
    """Pour on board into out; return the exit code and the report."""
    report = out.with_suffix(".json")
    code = main([str(board), "--out", str(out), "--json", str(report), *more])
    return code, json.loads(report.read_text(encoding="utf-8"))


def test_the_pour_keeps_what_kicads_own_fill_does_not(routed: Path, tmp_path: Path) -> None:
    """With --replace nothing is too close, by the check and by KiCad; without it the old zone still is."""
    before = routed.read_bytes()
    code, report = run(routed, tmp_path / "poured.kicad_pcb", "--replace")
    assert code == 0
    assert report["ok"]
    assert report["zones_taken_off"] == 2
    assert report["stitching_vias"] > 50
    assert routed.read_bytes() == before
    assert check_board.main([str(tmp_path / "poured.kicad_pcb")]) == 0
    found = final_checks.violations(final_checks.drc(tmp_path / "poured.kicad_pcb", tmp_path / "drc.json"))
    assert "creepage" not in {kind for kind, _at in found}

    code, report = run(routed, tmp_path / "both.kicad_pcb")
    assert code == 1
    assert report["failed"] == ["safety_distances"]


def test_vias_that_are_there_count(routed: Path, tmp_path: Path) -> None:
    """Pouring again on a poured board adds next to no vias."""
    _code, first = run(routed, tmp_path / "one.kicad_pcb", "--replace")
    code, second = run(tmp_path / "one.kicad_pcb", tmp_path / "two.kicad_pcb", "--replace")
    assert code == 0
    assert second["stitching_vias"] < first["stitching_vias"] / 10


def test_pitch_sets_the_vias(routed: Path, tmp_path: Path) -> None:
    """Twice the distance gives far fewer vias."""
    counts = [run(routed, tmp_path / f"{p}.kicad_pcb", "--replace", "--pitch", p)[1]["stitching_vias"]
              for p in ("5", "10")]
    assert counts[1] < counts[0] / 2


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


def test_a_pad_no_angle_helps_keeps_its_own(routed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """fill() tries every angle once and ends."""
    _code, _report = run(routed, tmp_path / "p.kicad_pcb", "--replace")
    board = pcbnew.LoadBoard(str(tmp_path / "p.kicad_pcb"))
    pad = next(p for p in board.GetPads() if p.GetNetname() == "GND")
    bad = {"violations": [{"type": "starved_thermal", "items": [{"uuid": pad.m_Uuid.AsString()}]}]}
    fills: list[Path] = []

    def fill(path: Path) -> dict[str, Any]:
        fills.append(path)
        return bad

    monkeypatch.setattr(gap_check, "fill", fill)
    report, turned = pour_draw.fill(tmp_path / "p.kicad_pcb", "GND")
    assert report is bad
    assert turned == {}
    assert len(fills) <= len(pour_draw.TURNS) + 3   # the first, one per angle, its own again, the last
    after = pcbnew.LoadBoard(str(tmp_path / "p.kicad_pcb"))
    assert [p.GetThermalSpokeAngleDegrees() for p in after.GetPads()] == [
        p.GetThermalSpokeAngleDegrees() for p in board.GetPads()]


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
    rng, wide = random.Random(1), widened(shape, by)  # noqa: S311 (test points)
    for _ in range(4000):
        x, y = rng.uniform(-4, 7), rng.uniform(-4, 7)
        away, inside = distance(shape, x, y), wide.Contains(pcbnew.VECTOR2I_MM(x, y))
        assert inside if away < by - 1e-5 else not inside or away <= by + 2 * ROUND + 0.001
    for k in range(wide.OutlineCount()):   # a side that cut a little off would slip between the points
        chain = wide.Outline(k)
        ends = [(chain.CPoint(n).x / 1e6, chain.CPoint(n).y / 1e6) for n in range(chain.PointCount())]
        for (x0, y0), (x1, y1) in itertools.pairwise([*ends, ends[0]]):
            for t in (0.0, 0.25, 0.5, 0.75):
                assert distance(shape, x0 + t * (x1 - x0), y0 + t * (y1 - y0)) >= by - 1e-5


def test_a_round_edge_of_many_sides_is_widened_at_once() -> None:
    """A zone's outline may have thousands of short sides: the wider one has no more corners for that."""
    ring = Polygon(tuple((20 * math.cos(k * math.tau / 3600), 20 * math.sin(k * math.tau / 3600))
                         for k in range(3600)))
    assert widened(ring, 4.0).TotalVertices() <= 2 * 3600
