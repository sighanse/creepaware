"""Nets the board's own copper zones join: found, left to them, and told when the filled copper doesn't join them."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from creepaware._internal import demo_board
from creepaware._internal.board_files import load_board
from creepaware._internal.board_reader import read_board
from creepaware._internal.own_pours import zone_nets
from creepaware._internal.route_signals import main

pcbnew = pytest.importorskip("pcbnew")
Box = tuple[float, float, float, float]   # left, top, right, bottom from the board's corner, mm
LED = 52.0, 39.0, 60.0, 45.0              # takes in both pads of LED_A
NARROW = 52.0, 41.0, 60.0, 43.0           # so does this, but the gap round a pad leaves no copper to reach it


def demo(path: Path, *zones: tuple[str, str, Box, int], track: tuple[float, float] | None = None) -> Path:
    """Write the demo board with more zones (net, layer, box, priority), and a track from LED_A's pad at R3 to track.

    A zone without a net is an area that no pour may enter.
    """
    demo_board.make(path)
    board = load_board(path)

    def at(x: float, y: float) -> Any:
        return pcbnew.VECTOR2I(*(pcbnew.FromMM(c + v) for c, v in zip(demo_board.CORNER, (x, y), strict=True)))
    for net, layer, (left, top, right, bottom), priority in zones:
        zone = pcbnew.ZONE(board)
        zone.SetLayer(board.GetLayerID(layer))
        if net:
            zone.SetNet(board.FindNet(net))
        else:
            zone.SetIsRuleArea(True)
            zone.SetDoNotAllowZoneFills(True)
            zone.SetDoNotAllowTracks(False)
            zone.SetDoNotAllowVias(False)
            zone.SetDoNotAllowPads(False)
            zone.SetDoNotAllowFootprints(False)
        zone.SetAssignedPriority(priority)
        zone.Outline().NewOutline()
        for x, y in ((left, top), (right, top), (right, bottom), (left, bottom)):
            zone.Outline().Append(at(x, y))
        board.Add(zone)
    if track:
        line = pcbnew.PCB_TRACK(board)
        line.SetStart(at(53.0, 42.0))
        line.SetEnd(at(*track))
        line.SetWidth(pcbnew.FromMM(0.3))
        line.SetLayer(pcbnew.F_Cu)
        line.SetNet(board.FindNet("LED_A"))
        board.Add(line)
    assert board.Save(str(path))
    return path


@pytest.mark.parametrize(("zones", "track", "joined"), [
    ([("LED_A", "F.Cu", LED, 1)], None, True),
    ([("LED_A", "B.Cu", LED, 1)], None, False),                          # the pads are on the other side
    ([("LED_A", "F.Cu", (52.0, 41.0, 56.0, 43.0), 1)], None, False),     # one pad only
    ([("LED_A", "F.Cu", (57.0, 41.0, 60.0, 43.0), 1)], (58.0, 42.0), True),   # a track leads the other one in
    ([("LED_A", "F.Cu", (52.0, 41.0, 55.0, 43.0), 1), ("LED_A", "F.Cu", (57.0, 41.0, 60.0, 43.0), 1)], None, False),
])
def test_zones_that_take_in_every_pad(tmp_path: Path, zones: list[tuple[str, str, Box, int]],
                                      track: tuple[float, float] | None, joined: bool) -> None:
    """Judged by the outlines on the pads' own side, and by the tracks already drawn."""
    board = load_board(demo(tmp_path / "b.kicad_pcb", *zones, track=track))
    found = zone_nets(board, read_board(board))
    assert found == {"GND": True, "LED_A": joined}


def test_a_teardrop_is_no_pour(tmp_path: Path) -> None:
    """KiCad keeps teardrops as small zones; a net that has only those is routed as any other."""
    path = demo(tmp_path / "b.kicad_pcb", ("LED_A", "F.Cu", LED, 1))
    text = path.read_text(encoding="utf-8")
    assert text.count("(priority 1)") == 1   # pcbnew can't make a teardrop from Python, so it goes into the file
    path.write_text(text.replace("(priority 1)", "(priority 1) (attr (teardrop (type padvia)))"), encoding="utf-8")
    board = load_board(path)
    assert [z.GetNetname() for z in board.Zones() if z.IsTeardropArea()] == ["LED_A"]
    assert zone_nets(board, read_board(board)) == {"GND": True}


def route(board: Path, *options: str) -> tuple[int, dict[str, object]]:
    """Route a board; return the exit code and the report."""
    report = board.with_suffix(".json")
    code = main(["--pcb", str(board), "--out", str(board.with_name("out.kicad_pcb")), "--poured", "--overwrite",
                 "--json", str(report), *options])
    return code, json.loads(report.read_text(encoding="utf-8"))


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zones")
def test_a_net_is_left_to_its_zone(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Nothing is routed for it, unless --ignore-zones or --nets asks; the filled zone does join it."""
    board = demo(tmp_path / "b.kicad_pcb", ("LED_A", "F.Cu", LED, 1))
    code, report = route(board, "--planes")
    said = capsys.readouterr().out
    assert "the board has zones that join them: LED_A" in said
    assert "NOT JOINED by" not in said
    assert (code, report["left_to_pour"]) == (0, ["LED_A"])
    assert "LED_A" not in report["nets"]   # type: ignore[operator]
    for options in (["--ignore-zones"], ["--nets", "LED_A"]):
        _code, report = route(board, "--no-drc", *options)
        assert "LED_A" in report["nets"]   # type: ignore[operator]


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zones")
@pytest.mark.parametrize(("zones", "rules"), [   # rules: None for a board without a rule file
    ([("LED_A", "F.Cu", LED, 1), ("+12V", "F.Cu", (55.5, 38.0, 56.5, 46.0), 2)], True),    # cut in two
    ([("LED_A", "F.Cu", LED, 1), ("+12V", "F.Cu", (55.5, 38.0, 56.5, 46.0), 2)], False),
    ([("LED_A", "F.Cu", LED, 1), ("+12V", "F.Cu", (55.5, 38.0, 56.5, 46.0), 2)], None),
    ([("LED_A", "F.Cu", NARROW, 1)], True),
])
def test_a_zone_that_does_not_reach_leaves_its_net_open(tmp_path: Path, zones: list[tuple[str, str, Box, int]],
                                                        rules: bool | None, capsys: pytest.CaptureFixture[str]) -> None:
    """The outline takes in both pads, but the filled copper doesn't join them: no pass, creepage rules or not."""
    board = demo(tmp_path / "b.kicad_pcb", *zones)
    if rules is None:
        board.with_suffix(".kicad_dru").unlink()
    elif not rules:
        board.with_suffix(".kicad_dru").write_text("(version 1)\n", encoding="utf-8")
    code, report = route(board, "--planes", *([] if rules else ["--no-creepage-rules"]))
    assert code == 1
    assert "open_nets" in report["failed"]   # type: ignore[operator]
    said = capsys.readouterr().out
    assert re.search(r"NOT JOINED by its pour once filled: LED_A, 1 missing: Pad . \[LED_A\] of (R3|D2) .* at \(", said)
    assert "(--ignore-zones routes the net)" in said
    [place] = report["distances"]["not_joined_by_pour"]["LED_A"]   # type: ignore[index]
    assert place["y_mm"] == 82


CUT = [("LED_A", "F.Cu", LED, 1), ("+12V", "F.Cu", (55.5, 38.0, 56.5, 46.0), 2)]   # the second cuts the first in two


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zones")
def test_a_project_that_ignores_open_items_hides_none(tmp_path: Path) -> None:
    """The pads a cut zone doesn't join are told, and fail the run, whatever severity the project gives them."""
    board = demo(tmp_path / "b.kicad_pcb", *CUT)
    project = board.with_suffix(".kicad_pro")
    data = json.loads(project.read_text(encoding="utf-8"))
    settings = data.setdefault("board", {}).setdefault("design_settings", {})
    settings["rule_severities"] = {"unconnected_items": "ignore"}
    project.write_text(json.dumps(data), encoding="utf-8")
    code, report = route(board)
    assert code == 1
    assert report["failed"] == ["open_nets"]
    assert "LED_A" in report["distances"]["not_joined_by_pour"]   # type: ignore[index]


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zones")
def test_a_net_left_out_with_a_wildcard_is_not_judged(tmp_path: Path) -> None:
    """--exclude takes a pattern: a net it names is no longer one the board's zones have to join."""
    code, report = route(demo(tmp_path / "b.kicad_pcb", *CUT), "--exclude", "LED_*")
    assert (code, report["failed"]) == (0, [])


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zones")
def test_a_ground_pour_in_pieces_is_told_without_creepage_rules(tmp_path: Path) -> None:
    """Whether the pour reaches its pads has nothing to do with distances, so --no-creepage-rules changes nothing."""
    across = 66.0, 0.0, 69.0, 60.0
    board = demo(tmp_path / "b.kicad_pcb", ("", "F.Cu", across, 0), ("", "B.Cu", across, 0))
    board.with_suffix(".kicad_dru").write_text("(version 1)\n", encoding="utf-8")
    _code, report = route(board, "--no-creepage-rules", "--ignore-zones")
    assert "GND" in report["distances"]["not_joined_by_pour"]   # type: ignore[index]


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zones")
def test_a_track_drawn_too_close_is_listed_as_not_new(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The router is not to blame for it, but each place is printed, not only a number."""
    board = demo(tmp_path / "b.kicad_pcb")
    drawn = load_board(board)
    for a, b in (((60.0, 28.0), (45.0, 28.0)), ((45.0, 28.0), (31.0, 24.0))):   # DRIVE, towards the mains side
        line = pcbnew.PCB_TRACK(drawn)
        line.SetStart(pcbnew.VECTOR2I(*(pcbnew.FromMM(c + v) for c, v in zip(demo_board.CORNER, a, strict=True))))
        line.SetEnd(pcbnew.VECTOR2I(*(pcbnew.FromMM(c + v) for c, v in zip(demo_board.CORNER, b, strict=True))))
        line.SetWidth(pcbnew.FromMM(0.3))
        line.SetLayer(pcbnew.B_Cu)
        line.SetNet(drawn.FindNet("DRIVE"))
        drawn.Add(line)
    assert drawn.Save(str(board))
    _code, report = route(board)
    said = capsys.readouterr().out
    assert report["distances"]["too_close_before"]   # type: ignore[index]
    assert "more that were so before routing" in said
    assert re.search(r"NOT NEW, but too close.*\n  TOO CLOSE: DRIVE / LINE_SW", said)


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the zones")
@pytest.mark.parametrize(("zone", "code", "said"), [
    (None, 1, "OPEN: GND: a pour could join the pads left, but the board has no zone of it yet"),
    ((35.0, 0.0, 60.0, 60.0), 1, "NOT JOINED by its pour once filled: GND"),   # one side of the area only
])
def test_a_ground_that_needs_a_pour_is_open_without_one(tmp_path: Path, zone: Box | None, code: int, said: str,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    """--planes: that a pour could join what the tracks don't is no pass; the real one has to."""
    path = tmp_path / "b.kicad_pcb"
    demo_board.make(path)
    board = load_board(path)
    for old in list(board.Zones()):
        board.Delete(old)
    assert board.Save(str(path))
    across = 66.0, 0.0, 69.0, 60.0   # no track or via crosses it, a pour may
    board = load_board(path)
    corner = demo_board.CORNER
    for box, net in ((across, ""), *([(zone, "GND")] if zone else [])):
        new = pcbnew.ZONE(board)
        new.SetLayerSet(pcbnew.LSET.AllCuMask(2))
        if net:
            new.SetNet(board.FindNet(net))
        else:
            new.SetIsRuleArea(True)
            for forbid, on in ((new.SetDoNotAllowTracks, True), (new.SetDoNotAllowVias, True),
                               (new.SetDoNotAllowZoneFills, False), (new.SetDoNotAllowPads, False),
                               (new.SetDoNotAllowFootprints, False)):
                forbid(on)
        new.Outline().NewOutline()
        left, top, right, bottom = box
        for x, y in ((left, top), (right, top), (right, bottom), (left, bottom)):
            new.Outline().Append(pcbnew.VECTOR2I_MM(corner[0] + x, corner[1] + y))
        board.Add(new)
    assert board.Save(str(path))
    found, report = route(path, "--planes", "--nets", "NONE")
    assert found == code
    assert "open_nets" in report["failed"]   # type: ignore[operator]
    assert said in capsys.readouterr().out
