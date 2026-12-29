"""Pour ground on random routed boards and let KiCad's DRC, creepage included, look for what the pour comes too near.

A few boards run with the other tests. For many more, from the folder that holds creepaware/ (about 12 s each):
  python -m creepaware.tests.test_random_pours 0 100      # seeds 0 to 99: a line for each, exit 1 if one is bad
A pour that can't reach a pad, or can't give it enough thermal spokes, is no fault as long as the command says so: those
boards are counted apart. The boards and reports stay in out/random-pours/<seed>/.
"""
from __future__ import annotations

import contextlib
import json
import random
import shutil
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import board_files, final_checks, pour_board  # noqa: E402 (after the skip: random_boards needs pcbnew)
from creepaware._internal import route_signals as rs  # noqa: E402
from creepaware.tests import random_boards  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs KiCad's DRC")


def options(seed: int) -> list[str]:
    """Return random options for creepaware pour, to go with the board of this seed."""
    rng = random.Random(-seed - 1)  # noqa: S311 (test boards)
    return rng.choice(([], [], ["--pitch", "3"], ["--cell", "0.1"], ["--cell", "0.127", "--width", "0.3"],
                       ["--cell", "0.33", "--pitch", "10"], ["--width", "1"]))


def poured(folder: Path, seed: int) -> dict[str, Any] | None:
    """Route the board of a seed in folder, pour its ground instead of any it has; return the pour's report.

    None if the board has no ground pad.
    """
    random_boards.make(folder / "board.kicad_pcb", seed)
    if "GND" not in {pad.GetNetname() for pad in pcbnew.LoadBoard(str(folder / "board.kicad_pcb")).GetPads()}:
        return None
    with (folder / "log.txt").open("w", encoding="utf-8") as log, contextlib.redirect_stdout(log):
        rs.main([str(folder / "board.kicad_pcb"), "--no-creepage-rules", "--no-drc", "--planes",
                 "--out", str(folder / "routed.kicad_pcb")])
        pour_board.main([str(folder / "routed.kicad_pcb"), "--no-creepage-rules", "--replace", "--out",
                         str(folder / "poured.kicad_pcb"), "--json", str(folder / "report.json"), *options(seed)])
    report: dict[str, Any] = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    return report


def faults(folder: Path, report: dict[str, Any]) -> list[str]:
    """Return what is wrong with a poured board, whatever the command said of it."""
    out = [f"too close: {gap}" for gap in report["distances"]["too_close"]]
    if report["distances"]["failed"]:
        out.append(f"distances not measured: {report['distances']['failed']}")
    before, after = (final_checks.violations(final_checks.drc(folder / f"{name}.kicad_pcb", folder / f"{name}.json"))
                     for name in ("routed", "poured"))
    fine = {"starved_thermal", "isolated_copper", "via_dangling"}   # the command says so itself, see trouble()
    out += [f"KiCad's DRC: {kind} at {at}" for kind, at in after - before if kind not in fine]
    if report["ok"] and (thin := [at for kind, at in after - before if kind in fine]):
        out.append(f"passed with loose copper or too few spokes at {thin}")
    return out


def trouble(report: dict[str, Any]) -> list[str]:
    """Return what the command itself says is missing."""
    return [f"{len(report['not_joined'])} pad(s) not joined"] * bool(report["not_joined"]) + [
        f"{n} {kind}" for kind, n in report["drc"]["new_violations"].items()]


@pytest.mark.parametrize("seed", [1, 3, 12])
def test_random_pour(seed: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pour on a random board comes too near nothing, by KiCad's creepage check too."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    report = poured(tmp_path, seed)
    assert report is not None
    assert faults(tmp_path, report) == []
    assert report["zones"] > 0


def main(start: int, end: int) -> int:
    """Pour on the boards of seeds start to end - 1 and print a line for each; return 1 if one is bad."""
    bad = short = 0
    for seed in range(start, end):
        folder, began = board_files.OUT_DIR / "random-pours" / str(seed), time.monotonic()
        folder.mkdir(parents=True, exist_ok=True)
        said: list[str] = []
        try:
            if (report := poured(folder, seed)) is None:
                print(f"{seed}: no ground pad")
                continue
            wrong, said = faults(folder, report), trouble(report)
            done = f"{report['zones']} zones, {report['stitching_vias']} vias, {len(report['spokes_turned'])} turned"
        except SystemExit:   # it said why, on stderr
            wrong, said, done = [], ["refused"], "no result"
        except Exception as e:  # noqa: BLE001 (a crash is a finding too: go on with the next board)
            wrong, done = [f"stopped: {e!r}", *traceback.format_exc().splitlines()[-4:-1]], "no result"
        bad += bool(wrong)
        short += bool(said)
        print(f"{seed}: {'BAD' if wrong else 'short' if said else 'ok'}, {done}, {time.monotonic() - began:.0f} s, "
              f"{' '.join(options(seed))}", *wrong, *said, sep="\n    ", flush=True)
    print(f"{bad} of {end - start} boards bad, {short} more or less short of copper, as the command says")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
