"""Route KiCad's own example boards, their tracks taken off: every net must complete, with nothing too close.

Skipped without pcbnew or the examples (Debian and Ubuntu: package kicad-demos; elsewhere set KICAD_DEMOS to their
folder). KiCad's DRC judges the result as well, so this is a test against an independent check.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from creepaware._internal import board_files
from creepaware._internal.route_signals import main

pcbnew = pytest.importorskip("pcbnew")
DEMOS = Path(os.environ.get("KICAD_DEMOS", "/usr/share/kicad/demos"))


def stripped(board: str, folder: Path) -> Path:
    """Return a copy of an example board without its tracks and with its pours empty."""
    source = DEMOS / f"{board}.kicad_pcb"
    if not source.is_file():
        pytest.skip(f"no example board {source}")
    copy = folder / source.name
    pcb = pcbnew.LoadBoard(str(source))
    for track in list(pcb.GetTracks()):
        pcb.Delete(track)
    for zone in pcb.Zones():
        zone.UnFill()
    pcb.Save(str(copy))
    shutil.copyfile(source.with_suffix(".kicad_pro"), copy.with_suffix(".kicad_pro"))
    return copy


@pytest.mark.parametrize(("board", "options", "may_stay_open"), [
    ("ecc83/ecc83-pp_v2", ["--auto", "--jobs", "1"], 0),
    ("complex_hierarchy/complex_hierarchy", ["--auto", "--jobs", "1"], 0),
    ("multichannel/multichannel_mixer", ["--auto", "--jobs", "1"], 0),
    ("pic_programmer/pic_programmer", ["--auto", "--jobs", "1"], 0),
    ("sonde xilinx/sonde xilinx", ["--auto", "--jobs", "1"], 0),
    ("stickhub/StickHub", ["--cell", "0.0635", "--negotiate", "80"], 1),   # logos with bare copper: mask openings
])
def test_example_board(board: str, options: list[str], may_stay_open: int, tmp_path: Path,
                       monkeypatch: pytest.MonkeyPatch) -> None:
    """The board routes, the router's check and KiCad's DRC find nothing new, and an open net has its reason."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path / "out")
    report = tmp_path / "report.json"
    main(["--pcb", str(stripped(board, tmp_path)), "--out", str(tmp_path / "out" / "routed.kicad_pcb"),
          "--poured", "--no-creepage-rules", "--json", str(report), *options])
    result = json.loads(report.read_text(encoding="utf-8"))
    still_open = [net for net in result["nets"].values() if net["open_pads"]]
    assert result["problems"] == []
    assert result["drc"]["new_violations"] == {}
    assert len(still_open) <= may_stay_open
    assert all(net["why"] for net in still_open)
    assert result["ok"] == (not still_open)
