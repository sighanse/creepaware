"""Route random boards and let KiCad's DRC and the distance check look for what the router misses.

A few boards run with the other tests. For many more, from the folder that holds creepaware/ (about 20 s each):
  python -m creepaware.tests.test_random_boards 0 200     # seeds 0 to 199: a line for each, exit 1 if one is bad
Each board is then routed again from a copy that keeps only some of its tracks, as if drawn by hand.
One thing is no fault here: KiCad calls a track end that lies on the middle of a slanted track of its net loose now and
then, while it counts the net as whole.
The boards, KiCad's reports and the router's text stay in out/random/<seed>/ (second run: again/), to open a bad one.
"""
from __future__ import annotations

import collections
import contextlib
import json
import shutil
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import board_files, final_checks, gap_check  # noqa: E402 (after the skip: random_boards needs pcbnew)
from creepaware._internal import route_signals as rs  # noqa: E402
from creepaware._internal.board_reader import read_board  # noqa: E402
from creepaware.tests import random_boards  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs KiCad's DRC")


def route(folder: Path, seed: int) -> dict[str, Any]:
    """Route board.kicad_pcb in folder with the seed's options; return the router's report."""
    board = folder / "board.kicad_pcb"
    with (folder / "log.txt").open("w", encoding="utf-8") as log, contextlib.redirect_stdout(log):
        rs.main([str(board), "--no-creepage-rules", "--out", str(folder / "routed.kicad_pcb"),
                 "--json", str(folder / "report.json"), "--poured", *random_boards.options(seed)])
    report: dict[str, Any] = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    return report


def faults(folder: Path, report: dict[str, Any]) -> list[str]:
    """Return what is wrong with a routed board, or with the board it was made from."""
    whole, loose = {net for net, r in report["nets"].items() if r["complete"]}, report["drawn_before"]["loose"]
    out = [f"exact check: {p}" for p in report["problems"]]
    out += [f"KiCad's DRC: {n} new {kind}" for kind, n in report["drc"]["new_violations"].items()
            if kind != "track_dangling" or {net for net in report["drc"]["unconnected"] if net not in loose} & whole]
    out += [f"{net}: whole for the router, not for KiCad" for net in report["drc"]["not_joined"]]
    own = [final_checks.violations(final_checks.drc(folder / f"{name}.kicad_pcb", folder / f"{name}-creepage.json"))
           for name in ("board", "routed")]   # route leaves creepage to the distance check: KiCad is asked here
    out += [f"KiCad's DRC: creepage at {at}" for kind, at in (own[1] - own[0]) if kind == "creepage"]
    before = json.loads((folder / "routed-input.drc.json").read_text(encoding="utf-8"))["violations"]
    out += [f"the board itself: {v['description']}" for v in before if v["severity"] == "error"]
    far = report["distances"]
    if far["failed"]:
        out.append(f"distances not measured: {far['failed']}")
    if near := far["too_close"]:   # KiCad fills a pour to the clearance only: what do the tracks do alone?
        book = gap_check.rules_of(folder / "routed.kicad_pcb")
        alone = gap_check.check(pcbnew.LoadBoard(str(folder / "routed.kicad_pcb")), book, [])
        out += ["without the pour: " + gap_check.line(g) for g in alone]
        out += [f"too close: {g}" for g in near if "GND" not in (g["net"], g["other"])]
    return out + [f"parts too close: {g}" for g in far["too_close_before"]]


def twice(folder: Path, seed: int) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Route the board of a seed, then what is left of it with some tracks off; return both reports and the faults."""
    again = folder / "again"
    again.mkdir(parents=True, exist_ok=True)
    random_boards.make(folder / "board.kicad_pcb", seed)
    first = route(folder, seed)
    random_boards.keep_some(folder / "routed.kicad_pcb", again / "board.kicad_pcb", seed)
    second = route(again, seed)
    wrong = [f"from some tracks: {f}" for f in faults(again, second)]
    wrong += [f"from some tracks: {net} was whole and got more" for net in second["drawn_before"]["complete"]
              if second["nets"][net]["segments"] or second["nets"][net]["vias"]]
    left, ends = (collections.Counter(places(again / f"{name}.kicad_pcb")) for name in ("board", "routed"))
    wrong += [f"from some tracks: {n} drawn pieces gone" for n in [(left - ends).total()] if n]
    return first, second, faults(folder, first) + wrong


def places(board: Path) -> list[tuple[int, ...]]:
    """Return where each track and via of a board file is."""
    return [(t.GetX(), t.GetY(), t.GetEnd().x, t.GetEnd().y, t.GetLayer()) for t in pcbnew.LoadBoard(
        str(board)).GetTracks()]


@pytest.mark.parametrize("seed", [2, 6, 23])   # 6: screw holes among mains parts
def test_random_board(seed: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is too close on a routed random board, by the router's own check, KiCad's DRC and the distances."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    first, second, wrong = twice(tmp_path, seed)
    assert wrong == []
    assert first["complete"] > 0
    assert second["drawn_before"]["complete"] or second["drawn_before"]["partly"]


def test_same_seed_same_board(tmp_path: Path) -> None:
    """A seed gives the same model for the router each time, and another seed another one."""
    models = []
    for name, seed in (("a", 4), ("b", 4), ("c", 5)):
        random_boards.make(tmp_path / f"{name}.kicad_pcb", seed)
        models.append(read_board(pcbnew.LoadBoard(str(tmp_path / f"{name}.kicad_pcb"))))
    assert models[0].obstacles == models[1].obstacles != models[2].obstacles


def main(start: int, end: int) -> int:
    """Route the boards of seeds start to end - 1 and print a line for each; return 1 if one is bad."""
    bad = 0
    for seed in range(start, end):
        folder, began = board_files.OUT_DIR / "random" / str(seed), time.monotonic()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            first, second, wrong = twice(folder, seed)
            done = f"{first['complete']} of {len(first['nets'])} nets, {second['complete']} from some tracks"
        except (Exception, SystemExit) as e:  # noqa: BLE001 (a crash is a finding too: go on with the next board)
            wrong, done = [f"stopped: {e!r}", *traceback.format_exc().splitlines()[-4:-1]], "no result"
        bad += bool(wrong)
        print(f"{seed}: {'BAD' if wrong else 'ok'}, {done}, {time.monotonic() - began:.0f} s, "
              f"{' '.join(random_boards.options(seed))}", *wrong, sep="\n    ", flush=True)
    print(f"{bad} of {end - start} boards bad")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
