"""Tests for what is read from KiCad's own check, and for the files KiCad writes beside a board."""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import types
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pcbnew")   # comes with KiCad; without it this module is skipped
import pcbnew

from creepaware._internal import board_files, final_checks, gap_check, kicad_cli, kicad_rules
from creepaware._internal.errors import BoardError
from creepaware.tests.test_close_places import rules
from creepaware.tests.test_gap_check import OX, OY, add_part, board_with


def fault(x: float, *, excluded: bool = False) -> dict[str, Any]:
    """Return a clearance fault at x as KiCad's report has it."""
    return {"type": "clearance", "items": [{"pos": {"x": x, "y": 0.0}}], **({"excluded": True} if excluded else {})}


def test_excluded_faults_fill_the_count_but_are_no_faults() -> None:
    """KiCad stops counting at a limit: a project that excludes many could hide a new fault behind them."""
    report = {"violations": [fault(x, excluded=True) for x in range(final_checks.CAP)]}
    assert not final_checks.violations(report)
    assert final_checks.uncounted(report) == ["clearance"]
    report["violations"][0] = fault(0)
    assert final_checks.violations(report).total() == 1
    assert final_checks.uncounted({"violations": report["violations"][1:]}) == []


def test_another_part_of_a_long_cosmetic_list_is_no_new_fault() -> None:
    """KiCad lists some 199 of 233 footprints without a library, and not the same ones once the board is routed."""
    def listed(kind: str, start: int, many: int) -> dict[str, Any]:
        return {"violations": [fault(x) | {"type": kind} for x in range(start, start + many)]}
    cap = final_checks.CAP
    assert not final_checks.Drc.between(listed("silk_overlap", 0, cap), listed("silk_overlap", 9, cap)).failed
    assert len(final_checks.Drc.between(listed("silk_overlap", 0, 9), listed("silk_overlap", 1, 9)).fresh) == 1
    got = final_checks.Drc.between(listed("clearance", 0, cap), listed("clearance", 9, cap))
    assert (len(got.fresh), got.lost) == (9, ["clearance"])   # one that a track can cause still fails


def test_an_open_net_with_a_slash_in_its_name_is_found() -> None:
    """The board file and pcbnew say {slash} where KiCad's report has a plain one."""
    net = "/a{slash}b/X"
    item = {"items": [{"description": "Pad 1 [/a/b/X] of U1 on F.Cu"}]}
    assert final_checks.unconnected({"unconnected_items": [item]}, {net}) == {net: [item]}
    assert not final_checks.unconnected({"unconnected_items": [item | {"excluded": True}]}, {net})


def two_pads(path: Path, loose: bool, joined: bool, net: str = "A") -> Path:
    """Write a board with two pads of a net, perhaps joined, and perhaps a piece of its track that leads nowhere."""
    board = pcbnew.BOARD()
    board.Add(pcbnew.NETINFO_ITEM(board, net))
    for x in (10, 20):
        part = pcbnew.FOOTPRINT(board)
        part.SetReference(f"R{x}")
        pad = pcbnew.PAD(part)
        pad.SetNumber("1")
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pcbnew.PAD.SMDMask())
        pad.SetSize(pcbnew.VECTOR2I_MM(1, 1))
        pad.SetPosition(pcbnew.VECTOR2I_MM(x, 10))
        pad.SetNet(board.FindNet(net))
        part.Add(pad)
        board.Add(part)
    for y in [20] * loose + [10] * joined:
        track = pcbnew.PCB_TRACK(board)
        track.SetStart(pcbnew.VECTOR2I_MM(10, y))
        track.SetEnd(pcbnew.VECTOR2I_MM(20, y))
        track.SetNet(board.FindNet(net))
        board.Add(track)
    assert board.Save(str(path))
    return path


def test_a_loose_track_does_not_stand_for_an_open_pad(tmp_path: Path) -> None:
    """KiCad lists both the same way: which of them it is, the board tells."""
    item = {"items": [{"description": "Track [A] on F.Cu, length 10 mm", "pos": {"x": 10, "y": 20}}] * 2}
    for joined in (True, False):
        pcb = two_pads(tmp_path / f"{joined}.kicad_pcb", loose=True, joined=joined)
        found = final_checks.open_nets({"unconnected_items": [item]}, pcb, {"A"}, {"A": 1})
        assert list(found) == ([] if joined else ["A"])


def test_an_open_net_behind_kicads_limit_is_found(tmp_path: Path) -> None:
    """KiCad stops listing after so many open items: the nets it doesn't name are then looked up in the board."""
    many = {"unconnected_items": [{"items": [{"description": "Pad 1 [B] of C1"}]}] * final_checks.CAP_OPEN}
    pcb = two_pads(tmp_path / "x.kicad_pcb", loose=False, joined=False)
    [place] = final_checks.open_nets(many, pcb, {"A"}, {})["A"]
    assert place in [{"at": f"Pad 1 [A] of R{x}", "x_mm": x, "y_mm": 10} for x in (10, 20)]
    pcb = two_pads(tmp_path / "y.kicad_pcb", loose=False, joined=True)
    assert final_checks.open_nets(many, pcb, {"A"}, {}) == {}


def test_a_net_named_like_copper_without_one_is_refused(tmp_path: Path) -> None:
    """It would be taken for copper that no rule about nets fits."""
    pcb = two_pads(tmp_path / "x.kicad_pcb", loose=False, joined=False, net="(no net) 1")
    with pytest.raises(BoardError, match="rename it"):
        board_files.load_board(pcb)


def test_an_unconnected_item_is_named_by_its_pad() -> None:
    """KiCad gives two ends, such as a zone and the pad it doesn't reach; two zones have only themselves."""
    zone = {"description": "Zone [GND] on F.Cu, priority 1", "pos": {"x": 1, "y": 2}}
    pad = {"description": "Pad 1 [GND] of C4 on B.Cu", "pos": {"x": 3, "y": 4}}
    assert final_checks.place({"items": [zone, pad]}) == {"at": pad["description"], "x_mm": 3, "y_mm": 4}
    assert final_checks.place({"items": [zone, zone]}) == {"at": zone["description"], "x_mm": 1, "y_mm": 2}


@pytest.mark.skipif(os.name != "posix", reason="a shell script stands in for kicad-cli")
@pytest.mark.parametrize("before", [None, b"as the user left it"])
def test_kicads_view_settings_are_left_as_they_were(before: bytes | None, tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """KiCad writes them beside the board, also when it takes too long and is stopped."""
    board = tmp_path / "x.kicad_pcb"
    view = board.with_suffix(".kicad_prl")
    if before is not None:
        view.write_bytes(before)

    fake = tmp_path / "bin" / "kicad-cli"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\necho {{}} > '{view}'\nexec sleep 60\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent), prepend=":")
    with pytest.raises(BoardError, match="took over"):
        kicad_cli.drc(board, tmp_path / "r.json", 1)
    assert (view.read_bytes() if view.exists() else None) == before


def test_kicad_is_spared_the_creepage_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its slowest one runs on a copy that ignores that type; the project itself, and its other severities, stay.

    Unconnected items are never ignored there: they tell whether a pour reaches its pads.
    """
    board, project = tmp_path / "x.kicad_pcb", tmp_path / "x.kicad_pro"
    board.write_text("old", encoding="utf-8")
    severities = {"clearance": "warning", "unconnected_items": "ignore"}
    text = json.dumps({"board": {"design_settings": {"rule_severities": severities}}, "net_settings": {}})
    project.write_text(text, encoding="utf-8")

    def run(copy: Path, *_more: object) -> subprocess.CompletedProcess[str]:
        assert copy.parent != tmp_path
        said = json.loads(copy.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
        assert said["board"]["design_settings"]["rule_severities"] == {
            "clearance": "warning", "creepage": "ignore", "unconnected_items": "error"}
        copy.write_text("filled", encoding="utf-8")
        return subprocess.CompletedProcess([], 0, "", "")
    monkeypatch.setattr(kicad_cli, "_run", run)
    kicad_cli.quick(board, tmp_path / "r.json", 9)
    assert board.read_text(encoding="utf-8") == "old"
    kicad_cli.quick(board, tmp_path / "r.json", 9, "--save-board")
    assert board.read_text(encoding="utf-8") == "filled"
    assert project.read_text(encoding="utf-8") == text
    for broken in ("[]", '{"board": 3}', "{"):
        project.write_text(broken, encoding="utf-8")
        with pytest.raises(BoardError, match="can't be read as a KiCad project"):
            kicad_cli.quick(board, tmp_path / "r.json", 9)


def test_a_brief_check_leaves_the_wanted_types_as_the_project_has_them(tmp_path: Path) -> None:
    """A type the project ignores stays ignored, also when it is asked for; unconnected items always count."""
    project = tmp_path / "b.kicad_pro"
    for own in ("warning", "ignore"):
        severities = {"clearance": "error", "starved_thermal": own, "unconnected_items": "ignore"}
        project.write_text(json.dumps({"board": {"design_settings": {"rule_severities": severities}}}),
                           encoding="utf-8")
        kicad_cli._set_severities(project, gap_check.JOINTS)
        said = json.loads(project.read_text(encoding="utf-8"))["board"]["design_settings"]["rule_severities"]
        assert said == {"clearance": "ignore", "starved_thermal": own, "creepage": "ignore",
                        "unconnected_items": "error"}


def test_view_settings_that_are_a_link_stop_the_check(tmp_path: Path) -> None:
    """KiCad would write through it, over a file that has nothing to do with the board."""
    other = tmp_path / "other.txt"
    other.write_text("mine", encoding="utf-8")
    (tmp_path / "x.kicad_prl").symlink_to(other)
    with pytest.raises(BoardError, match="is a link"):
        kicad_cli.drc(tmp_path / "x.kicad_pcb", tmp_path / "r.json", 1)
    assert other.read_text(encoding="utf-8") == "mine"


def test_a_board_that_could_not_be_written_stops_the_run(tmp_path: Path) -> None:
    """KiCad only returns False: an older file of that name would be judged instead."""
    out = tmp_path / "out.kicad_pcb"
    out.write_text("an earlier run", encoding="utf-8")
    full = types.SimpleNamespace(Save=lambda _path: False)
    with pytest.raises(BoardError, match="could not write"):
        board_files.save(full, tmp_path / "in.kicad_pcb", out)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root may write anywhere")
def test_a_folder_that_cannot_be_written_stops_before_routing(tmp_path: Path) -> None:
    """The nearest folder that exists counts: the others are made."""
    shut = tmp_path / "shut"
    shut.mkdir(mode=0o500)
    for out in (shut / "a.kicad_pcb", shut / "new" / "a.kicad_pcb"):
        with pytest.raises(SystemExit, match="can't write in"):
            board_files.check_out(out, [], overwrite=True)


@pytest.mark.parametrize("place", ["net", "part", "pad", "zone"])
def test_a_board_with_a_line_break_in_a_name_is_refused(place: str, tmp_path: Path) -> None:
    """Printed, such a name could add a line of its own, such as one that says the board passes."""
    name = {what: "A\\nok: no place too close" if what == place else "A" for what in ("net", "part", "pad", "zone")}
    board = tmp_path / "x.kicad_pcb"
    board.write_text(f"""(kicad_pcb (version 20241229) (generator "x") (general (thickness 1.6)) (paper "A4")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user)) (net 0 "") (net 1 "{name["net"]}")
 (footprint "x:y" (layer "F.Cu") (at 5 5) (property "Reference" "{name["part"]}" (at 0 0) (layer "F.SilkS"))
  (pad "{name["pad"]}" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "{name["net"]}")))
 (zone (net 1) (net_name "{name["net"]}") (layer "F.Cu") (name "{name["zone"]}") (hatch edge 0.5)
  (polygon (pts (xy 0 0) (xy 9 0) (xy 9 9)))))""", encoding="utf-8")
    board.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
    with pytest.raises(BoardError, match="control character"):
        board_files.load_board(board)


@pytest.mark.parametrize("net_settings", [
    '{"classes": [{"name": "A\\nok"}]}', '{"netclass_patterns": [{"netclass": "A", "pattern": "x\\ny"}]}',
    '{"netclass_assignments": {"N": ["A\\u2028ok"]}}'])
def test_a_project_with_a_line_break_in_a_name_is_refused(net_settings: str, tmp_path: Path) -> None:
    """The names of net classes are printed too."""
    pro = tmp_path / "x.kicad_pro"
    pro.write_text(f'{{"net_settings": {net_settings}}}', encoding="utf-8")
    with pytest.raises(ValueError, match="control character"):
        kicad_rules.load(pro)


def test_a_new_place_is_not_hidden_by_an_older_one(tmp_path: Path) -> None:
    """The new track is one piece of copper with the pad that was too close before: its own place is told as new."""
    book = rules("creepage", 6)

    def made(*route: tuple[float, float]) -> Any:
        board = board_with(("LINE", "F", 40, 50), ("GND", "F", 90, 50))
        add_part(board, "R1", ("GND", 44, 47))
        for a, b in itertools.pairwise(route):
            track = pcbnew.PCB_TRACK(board)
            track.SetStart(pcbnew.VECTOR2I_MM(OX + a[0], OY + a[1]))
            track.SetEnd(pcbnew.VECTOR2I_MM(OX + b[0], OY + b[1]))
            track.SetNet(board.FindNet("GND"))
            board.Add(track)
        return board
    routed = tmp_path / "routed.kicad_pcb"
    assert made((44, 47), (46, 50), (44.8, 53)).Save(str(routed))
    told = final_checks.against(made(), routed, book, 2, final_checks.Distances())
    [old], [new] = [[g for g in gaps if g.kind == gap_check.CREEPAGE] for gaps in (told.before, told.new)]
    assert round(old.y - OY) == 47
    assert round(new.y - OY) == 53
    assert new.gap == pytest.approx(4.2, abs=0.05)
