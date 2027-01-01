"""Teardrops fit the pours before a board is judged: KiCad's own fill leaves them as they fitted the last one."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import check_board, final_checks, gap_check, kicad_cli  # noqa: E402 (after the skip)
from creepaware._internal.errors import BoardError  # noqa: E402
from creepaware.tests.test_gap_check import OX, OY, board_with  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli to fill the pours")

RULE = """(version 1)
(rule "mains" (condition "A.NetName == 'LINE' && B.NetName != 'LINE'") (constraint creepage (min 2.15mm)))"""


def at(x: float, y: float) -> Any:
    """Return a place on the board (mm) as KiCad's vector."""
    return pcbnew.VECTOR2I(pcbnew.FromMM(OX + x), pcbnew.FromMM(OY + y))


@pytest.fixture
def changed(tmp_path: Path) -> Path:
    """Return a board filled while its GND pour joined a pad, and changed since so that it keeps 3 mm off that pad.

    Off the pour, KiCad draws a teardrop where GND's track leaves the pad. It comes nearer to LINE than the 2.15 mm
    asked; pad, track and pour don't.
    """
    board = board_with()
    for net in ("LINE", "GND"):
        board.Add(pcbnew.NETINFO_ITEM(board, net))
    for ref, net, x, y, size in (("P1", "GND", 50, 50, 3.0), ("P2", "LINE", 53.6, 47.3, 0.2)):
        part = pcbnew.FOOTPRINT(board)
        part.SetReference(ref)
        part.SetPosition(at(x, y))
        pad = pcbnew.PAD(part)
        pad.SetNumber("1")
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pcbnew.PAD.SMDMask())
        pad.SetShape(pcbnew.PAD_SHAPE_RECT)
        pad.SetSize(pcbnew.VECTOR2I(pcbnew.FromMM(size), pcbnew.FromMM(size)))
        pad.SetPosition(at(x, y))
        pad.SetNet(board.FindNet(net))
        if net == "GND":
            pad.SetTeardropsEnabled(True)
            pad.SetTeardropMaxLength(pcbnew.FromMM(3))
            pad.SetTeardropMaxWidth(pcbnew.FromMM(3))
            pad.SetTeardropBestLengthRatio(1.0)
        part.Add(pad)
        board.Add(part)
    track = pcbnew.PCB_TRACK(board)
    track.SetStart(at(50, 50))
    track.SetEnd(at(60, 50))
    track.SetWidth(pcbnew.FromMM(0.3))
    track.SetNet(board.FindNet("GND"))
    board.Add(track)
    zone = pcbnew.ZONE(board)
    zone.SetNet(board.FindNet("GND"))
    zone.SetLayer(pcbnew.F_Cu)
    zone.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
    zone.Outline().NewOutline()
    for x, y in ((45, 49.6), (65, 49.6), (65, 60), (45, 60)):
        zone.Outline().Append(at(x, y))
    board.Add(zone)
    path = tmp_path / "changed.kicad_pcb"
    board.Save(str(path))
    path.with_suffix(".kicad_pro").write_text(json.dumps({
        "meta": {"filename": path.stem + ".kicad_pro", "version": 3},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.2}], "meta": {"version": 5}}}),
        encoding="utf-8")
    path.with_suffix(".kicad_dru").write_text(RULE, encoding="utf-8")
    gap_check.settle(path)
    board = pcbnew.LoadBoard(str(path))
    assert drops(board) == 0
    zone = next(z for z in board.Zones())
    zone.SetPadConnection(pcbnew.ZONE_CONNECTION_NONE)
    zone.SetThermalReliefGap(pcbnew.FromMM(3))
    zone.SetLocalClearance(pcbnew.FromMM(3))
    board.Save(str(path))
    return path


def drops(board: Any) -> int:
    """Return how many teardrops a board has."""
    return sum(z.IsTeardropArea() for z in board.Zones())


def test_a_teardrop_the_next_fill_draws_counts(changed: Path) -> None:
    """`check --fill` finds what comes too close only by a teardrop that one fill leaves out."""
    before = changed.read_bytes()
    assert check_board.main([str(changed), "--fill"]) == 1
    assert changed.read_bytes() == before
    for teardrops, verdict in ((0, 0), (1, 1)):   # what KiCad gives after one fill, and after two
        gap_check.fill(changed)
        assert drops(pcbnew.LoadBoard(str(changed))) == teardrops
        assert check_board.main([str(changed)]) == verdict


def test_route_counts_it_too(changed: Path) -> None:
    """The filled copy that `route` measures has the teardrop as well."""
    found = final_checks.distances(changed, changed, gap_check.rules_of(changed))
    assert found.failed == ""
    assert [{g.net, g.other} for g in found.new] == [{"LINE", "GND"}]


def count_fills(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Return a list that gets an entry for every fill from now on."""
    fills: list[Path] = []
    once = gap_check.fill

    def fill(path: Path, *, joints: bool = False) -> dict[str, Any]:
        fills.append(path)
        return once(path, joints=joints)

    monkeypatch.setattr(gap_check, "fill", fill)
    return fills


def test_only_as_many_fills_as_it_takes(changed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Three for the changed pour, one when nothing has changed, one without teardrops."""
    fills = count_fills(monkeypatch)
    gap_check.settle(changed)
    assert len(fills) == 3   # the pour, its teardrop, and nothing more
    gap_check.settle(changed)
    assert len(fills) == 4
    board = pcbnew.LoadBoard(str(changed))
    for zone in list(board.Zones()):
        if zone.IsTeardropArea():
            board.Delete(zone)
        else:
            zone.SetLocalClearance(pcbnew.FromMM(4))
    for pad in board.GetPads():
        pad.SetTeardropsEnabled(False)
    board.Save(str(changed))
    gap_check.settle(changed)
    assert len(fills) == 5


def test_a_settled_board_is_judged_on_everything(changed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fills before look at the joints alone; what comes back is all KiCad finds on the board as it is then."""
    looks: list[object] = []
    quick = kicad_cli.quick

    def noted(*args: Any, only: Any = None) -> Any:
        looks.append(only)
        return quick(*args, only=only)

    severities = {"design_settings": {"rule_severities": {"silk_over_copper": "warning", "clearance": "error"}}}
    project = changed.with_suffix(".kicad_pro")
    project.write_text(json.dumps({**json.loads(project.read_text(encoding="utf-8")), "board": severities}),
                       encoding="utf-8")
    monkeypatch.setattr(kicad_cli, "quick", noted)
    said = gap_check.settle(changed)
    assert looks == [gap_check.JOINTS] * 3 + [None]
    assert "silk_over_copper" in {v["type"] for v in said["violations"]}
    again = gap_check.fill(changed)   # filled once more, with all checks in the same run
    assert final_checks.violations(said) == final_checks.violations(again)
    assert len(said["unconnected_items"]) == len(again["unconnected_items"])


def test_a_look_at_the_joints_fills_alike(changed: Path, tmp_path: Path) -> None:
    """Leaving checks out changes no copper and nothing KiCad says of the joints."""
    other = tmp_path / "other.kicad_pcb"
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        shutil.copyfile(changed.with_suffix(ext), other.with_suffix(ext))
    for _ in range(2):
        full, brief = gap_check.fill(changed), gap_check.fill(other, joints=True)
        assert gap_check._copper(pcbnew.LoadBoard(str(changed))) == gap_check._copper(pcbnew.LoadBoard(str(other)))
        assert len(full["unconnected_items"]) == len(brief["unconnected_items"])


def test_a_board_that_never_settles_is_not_judged(changed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No verdict on copper that may be another one after the next fill."""
    monkeypatch.setattr(gap_check, "MOST_FILLS", 1)
    with pytest.raises(BoardError, match="still change after 1 fills"):
        gap_check.settle(changed)
