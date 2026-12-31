"""The router and the distance check on demo_board.py's invented board, from the drawing to the verdict."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from creepaware._internal import board_files, check_board, demo_board, gap_check, kicad_cli
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_reader import read_board
from creepaware._internal.errors import BoardError
from creepaware._internal.final_checks import distances
from creepaware._internal.geometry import Circle
from creepaware._internal.route_signals import main

pytest.importorskip("pcbnew")
pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the pour")


def routed(folder: Path, monkeypatch: pytest.MonkeyPatch, *options: str) -> Path:
    """Return the demo board drawn, routed and filled in folder; every net must be complete and no rule broken."""
    monkeypatch.setattr(board_files, "OUT_DIR", folder)
    board, out = folder / "demo.kicad_pcb", folder / "routed.kicad_pcb"
    assert demo_board.main(["--out", str(board), *options]) == 0
    assert main(["--pcb", str(board), "--out", str(out), "--planes", "--poured", "--no-drc",
                 "--json", str(folder / "routed.json")]) == 0
    assert demo_board.main(["--fill", str(out)]) == 0
    return out


def drc(board: Path, folder: Path) -> list[str]:
    """Return KiCad's own creepage findings on board."""
    report = folder / "drc.json"
    kicad_cli.drc(board, report, 300).check_returncode()
    return [v["description"] for v in json.loads(report.read_text(encoding="utf-8"))["violations"]
            if v["type"] == "creepage"]


def test_route_fill_and_measure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                capsys: pytest.CaptureFixture[str]) -> None:
    """Every net is routed under the board's own rules, and the filled board keeps its creepage distances."""
    out = routed(tmp_path, monkeypatch)
    said = capsys.readouterr().out
    nets = {net for part in demo_board.PARTS for net, _x, _y in part.pads}
    assert f"{len(nets)} of {len(nets)} nets complete, 0 pads open" in said
    result = json.loads((tmp_path / "routed.json").read_text(encoding="utf-8"))
    assert result["ok"]
    assert result["complete"] == len(nets)
    assert set(result["nets"]) == nets
    assert result["nets"]["DRIVE"]["length_mm"] > 0
    assert sum(map(len, result["plane_islands"]["GND"])) == 5
    assert result["drc"] is None
    assert result["problems"] == []
    assert drc(out, tmp_path) == []   # KiCad agrees, C1's wide tracks included
    assert check_board.main([str(out)]) == 0
    assert re.search(r"[1-9]\d* net pairs with a creepage rule measured, 0 place\(s\) too close",
                     capsys.readouterr().out)


def test_a_pour_too_near_the_mains_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    """KiCad fills the pour to the 5 mm clearance: only the creepage check sees it, as KiCad's own does."""
    out = routed(tmp_path, monkeypatch, "--close")
    capsys.readouterr()
    assert check_board.main([str(out), "--json", str(tmp_path / "gaps.json")]) == 1
    found = [line for line in capsys.readouterr().out.splitlines() if line.startswith("TOO CLOSE")]
    assert found
    assert all(line.startswith("TOO CLOSE: GND / ") and "of 6.4" in line for line in found)
    assert min(float(line.split(" mm of")[0].split()[-1]) for line in found) == pytest.approx(5.0, abs=0.03)
    result = json.loads((tmp_path / "gaps.json").read_text(encoding="utf-8"))
    assert not result["ok"]
    close = [g for g in result["gaps"] if not g["accepted_part"]]
    assert result["too_close"] == len(close) == len(found)
    assert {g["needed_mm"] for g in close} == {6.4}
    assert {g["rule"] for g in close} == {"Mains to low voltage"}
    assert result["failed"] == ["too_close"]
    assert result["measuring"]["groove_mm"] == 1.0
    assert {g["accepted_part"] for g in result["gaps"]} == {None, "C1"}
    check_board.main([str(out), "--json", str(tmp_path / "gaps.json"), "--json-brief"])
    brief = json.loads((tmp_path / "gaps.json").read_text(encoding="utf-8"))
    assert all(g.pop("path") for g in close)
    assert brief["gaps"] == close, "the same, but for the way"
    assert brief["accepted"] == result["accepted"] > 0
    kicad = drc(out, tmp_path)
    assert len(kicad) == len(found)
    assert all("6.4000 mm; actual 5.0" in text for text in kicad)


def test_check_fills_a_copy_when_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                       capsys: pytest.CaptureFixture[str]) -> None:
    """A pour filled before a rule got stricter passes as it lies; --fill measures what KiCad would make of it now."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    board = tmp_path / "demo.kicad_pcb"
    assert demo_board.main(["--out", str(board), "--close"]) == 0
    with pytest.raises(SystemExit, match="2"):
        check_board.main([str(board)])   # not filled yet
    assert "not filled" in capsys.readouterr().err
    as_it_was = board.read_bytes()
    assert check_board.main([str(board), "--fill", "--json", str(tmp_path / "gaps.json")]) == 1
    assert board.read_bytes() == as_it_was
    assert "filled anew in a copy" in capsys.readouterr().out
    result = json.loads((tmp_path / "gaps.json").read_text(encoding="utf-8"))
    assert result["filled_anew"]
    assert {g["without_tracks"] for g in result["gaps"] if not g["accepted_part"]} == {False}


@pytest.mark.parametrize("too_near", [False, True])
def test_the_route_command_measures_the_filled_pours(too_near: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    """A pour drawn too near the mains fails the run, though every net is complete and KiCad's DRC is told apart."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    board, report = tmp_path / "demo.kicad_pcb", tmp_path / "routed.json"
    demo_board.main(["--out", str(board), *(["--close"] if too_near else [])])
    code = main(["--pcb", str(board), "--out", str(tmp_path / "routed.kicad_pcb"), "--planes", "--poured",
                 "--json", str(report)])
    said, result = capsys.readouterr().out, json.loads(report.read_text(encoding="utf-8"))
    assert result["drc"]["new_violations"] == {}
    assert code == too_near
    assert result["ok"] is not too_near
    assert result["failed"] == (["safety_distances"] if too_near else [])
    assert result["distances"]["measuring"]["pollution_degree"] == 2
    close = result["distances"]["too_close"]
    assert bool(close) == too_near
    assert all(g["needed_mm"] == 6.4 for g in close)
    assert result["distances"]["too_close_before"] == []
    assert (f"safety distances, pours filled (routed-filled.kicad_pcb, for `check` too): {len(close)} place(s) "
            "too close") in said


def test_a_brief_report_lists_only_the_open_nets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The nets left out are counted; the open one has its reason, as in the whole report."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    board, report = tmp_path / "demo.kicad_pcb", tmp_path / "r.json"
    demo_board.main(["--out", str(board)])
    rules = board.with_suffix(".kicad_dru")   # so far apart that nets stay open
    rules.write_text(rules.read_text(encoding="utf-8").replace("6.4mm", "18mm"), encoding="utf-8")

    def run(*more: str) -> dict[str, Any]:
        main(["--pcb", str(board), "--out", str(tmp_path / "r.kicad_pcb"), "--no-drc", "--cell", "0.5", "--json",
              str(report), *more])
        data: dict[str, Any] = json.loads(report.read_text(encoding="utf-8"))
        return data
    whole, brief = run(), run("--json-brief")
    assert brief["brief"] is not whole["brief"]
    still = {n: v for n, v in whole["nets"].items() if not v["complete"]}
    assert 0 < len(still) < len(whole["nets"])
    assert any(net["why"] for net in still.values())
    for net in still.values():
        net["why"] = [{k: v for k, v in reason.items() if k != "text"} for reason in net["why"]]
    assert brief["nets"] == still
    assert brief["routed"] == len(whole["nets"]) == whole["routed"]
    assert brief["complete"] == whole["complete"]


def test_what_the_parts_make_themselves_is_told_apart(tmp_path: Path) -> None:
    """Two parts of the unrouted board already too close are no fault of the routing."""
    board = tmp_path / "demo.kicad_pcb"
    demo_board.make(board)
    rules = board.with_suffix(".kicad_dru")
    strict = rules.read_text(encoding="utf-8").replace("6.4mm", "30mm")
    assert strict != rules.read_text(encoding="utf-8")
    rules.write_text(strict, encoding="utf-8")
    out = tmp_path / "same.kicad_pcb"   # nothing routed: only the pour can add a place
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        shutil.copyfile(board.with_suffix(ext), out.with_suffix(ext))
    found = distances(board, out, kr.load(board.with_suffix(".kicad_pro"), board=board))
    assert found.before
    assert found.new
    assert all("GND" in (g.net, g.other) for g in found.new)
    assert not found.ok


def test_a_board_that_cannot_be_judged_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without creepage rules there is nothing to measure; with them, a board that can't be filled is a fault."""
    board = tmp_path / "demo.kicad_pcb"
    demo_board.make(board)
    book = kr.load(board.with_suffix(".kicad_pro"), board=board)

    def broken(path: Path) -> None:
        raise BoardError(f"could not fill {path.name}")
    monkeypatch.setattr(gap_check, "fill", broken)
    found = distances(board, board, book)
    assert not found.ok
    assert found.lines() == ["safety distances: NOT CHECKED, could not fill demo-filled.kicad_pcb"]
    book.rules = []
    found = distances(board, board, book)
    assert found.ok
    assert found.lines() == ["warning: safety distances NOT MEASURED: the board has no creepage rule"]


def test_route_stops_without_a_creepage_rule(tmp_path: Path) -> None:
    """Its verdict would say nothing of the distances; --no-creepage-rules takes such a board, as --no-drc does."""
    board = tmp_path / "demo.kicad_pcb"
    demo_board.make(board)
    board.with_suffix(".kicad_dru").unlink()
    argv = [str(board), "--out", str(tmp_path / "r.kicad_pcb"), "--poured", "--planes"]
    with pytest.raises(SystemExit, match=r"no creepage rule in demo\.kicad_dru.*--no-creepage-rules"):
        main(argv)
    assert not (tmp_path / "r.kicad_pcb").exists()
    assert main([*argv, "--no-drc"]) == 0
    assert main([*argv, "--no-creepage-rules", "--overwrite"]) == 0


def test_the_demo_replaces_no_board_unasked(tmp_path: Path) -> None:
    """A file of the user's stays as it is unless --overwrite is given."""
    pytest.importorskip("pcbnew")
    mine = tmp_path / "mine.kicad_pro"
    mine.write_text("mine", encoding="utf-8")
    with pytest.raises(SystemExit):
        demo_board.main(["--out", str(tmp_path / "mine.kicad_pcb")])
    assert mine.read_text(encoding="utf-8") == "mine"
    assert demo_board.main(["--out", str(tmp_path / "mine.kicad_pcb"), "--overwrite"]) == 0


def test_nets_named_for_routing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A slip that leaves nothing to route is no success; a ground named itself is a signal of its own width."""
    pcb, out = tmp_path / "demo.kicad_pcb", tmp_path / "out.kicad_pcb"
    demo_board.make(pcb, demo_board.POUR_X)
    argv = ["--pcb", str(pcb), "--out", str(out), "--no-drc", "--nets"]
    with pytest.raises(SystemExit, match="no net left to route"):
        main([*argv, "GDN"])
    assert not out.exists()
    main([*argv, "GND"])
    pcbnew = pytest.importorskip("pcbnew")
    drawn = [t for t in board_files.load_board(out).GetTracks() if t.Type() == pcbnew.PCB_TRACE_T]
    wide = {pcbnew.ToMM(t.GetWidth()) for t in drawn}
    assert wide == {gap_check.read_rules(pcb).width("GND")}
    assert "left to its pour" not in capsys.readouterr().out


def test_a_countersunk_hole_is_as_wide_as_its_cone(tmp_path: Path) -> None:
    """The router keeps tracks off the whole cone, on both sides."""
    pcbnew = pytest.importorskip("pcbnew")
    pcb = tmp_path / "demo.kicad_pcb"
    demo_board.make(pcb, demo_board.POUR_X)
    board = board_files.load_board(pcb)
    pad = next(p for f in board.GetFootprints() for p in f.Pads() if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH)
    pad.SetBackPostMachiningMode(pcbnew.PAD_DRILL_POST_MACHINING_MODE_COUNTERBORE)
    pad.SetBackPostMachiningSize(pcbnew.FromMM(7))
    holes = [ob.shape for ob in read_board(board).obstacles if ob.kind == "hole"]
    assert [h.r for h in holes if isinstance(h, Circle) and h.r > 3] == [3.5]
