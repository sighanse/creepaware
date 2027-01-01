"""Tests for fitness.py: more than two copper layers stop a run, another KiCad version or system only warns."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from creepaware._internal import board_files, check_board, demo_board, fitness, gap_check, notices
from creepaware._internal.kicad import board as kb
from creepaware._internal.route_signals import main


def test_only_the_tried_version_is_silent() -> None:
    """Another one is a warning, no error."""
    assert fitness.caution("10.0") == fitness.caution("10.1") == ""
    assert "KiCad 9.0" in fitness.caution("9.0")
    assert "KiCad 11.0" in fitness.caution("11.0")


def test_another_system_is_a_note(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """It is no warning, or --strict could never pass there."""
    pytest.importorskip("pcbnew")
    notices.start()
    monkeypatch.setattr(sys, "platform", "win32")
    fitness.warn()
    assert capsys.readouterr().err == "note: tried on Linux only so far\n"
    assert notices.told() == []


def four_layers(path: Path) -> Path:
    """Write the demo board with two inner copper layers."""
    pcbnew = pytest.importorskip("pcbnew")
    demo_board.make(path, demo_board.POUR_X)
    board = pcbnew.LoadBoard(str(path))
    assert kb.inner_layers(board) == []
    board.SetCopperLayerCount(4)
    board.Save(str(path))
    return path


def test_the_check_refuses_inner_layers_unless_told(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Exit 2 with the reason in the report; with the option it measures, warns, and the report names the layers."""
    board, report = four_layers(tmp_path / "b.kicad_pcb"), tmp_path / "r.json"
    gap_check.fill(board)
    with pytest.raises(SystemExit) as stop:
        check_board.main([str(board), "--json", str(report)])
    assert stop.value.code == 2
    assert "4 copper layers (In1.Cu, In2.Cu inside)" in capsys.readouterr().err
    stopped = json.loads(report.read_text(encoding="utf-8"))
    assert (stopped["ok"], stopped["failed"]) == (False, ["stopped"])
    assert "4 copper layers" in stopped["stopped"]
    assert check_board.main([str(board), "--json", str(report), fitness.IGNORE]) == 0
    assert "not looked at" in capsys.readouterr().err
    assert json.loads(report.read_text(encoding="utf-8"))["layers_ignored"] == ["In1.Cu", "In2.Cu"]


def test_the_router_refuses_inner_layers_unless_told(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is written without the option."""
    board, out, report = four_layers(tmp_path / "b.kicad_pcb"), tmp_path / "out.kicad_pcb", tmp_path / "r.json"
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    args = ["--pcb", str(board), "--out", str(out), "--poured", "--planes", "--no-drc", "--json", str(report)]
    with pytest.raises(SystemExit, match="4 copper layers"):
        main(args)
    assert not out.exists()
    assert main([*args, fitness.IGNORE]) == 0
    assert json.loads(report.read_text(encoding="utf-8"))["layers_ignored"] == ["In1.Cu", "In2.Cu"]
