"""The memory a run is said to take: a finer grid is left out by it, and as many runs start at once as fit."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUN = """
import sys
from pathlib import Path
from creepaware._internal import demo_board, route_runs
from creepaware._internal.route_signals import main
board, cell, *more = sys.argv[1:]
demo_board.make(Path(board))
said, real = [], route_runs.memory
def spy(*args):
    per_mm2 = real(*args)
    said.append(route_runs.RUN_BYTES + per_mm2 / float(cell) ** 2)
    return per_mm2
route_runs.memory = spy
main(["--pcb", board, "--out", board + "-out.kicad_pcb", "--poured", "--overwrite", "--no-drc", "--cell", cell, *more])
peak = next(int(line.split()[1]) * 1024 for line in open("/proc/self/status") if line.startswith("VmHWM"))
print("MEMORY", int(said[0]), peak)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
@pytest.mark.parametrize("more", [[], ["--negotiate"]])
def test_a_run_takes_no_more_than_said(tmp_path: Path, more: list[str]) -> None:
    """Too low a figure could fill the memory; one far too high leaves out grids that fit."""
    pytest.importorskip("pcbnew")
    done = subprocess.run([sys.executable, "-c", RUN, str(tmp_path / "b.kicad_pcb"), "0.05", *more], cwd=ROOT,
                          capture_output=True, encoding="utf-8", check=True, timeout=600)
    said, peak = map(int, done.stdout.rsplit("MEMORY", 1)[1].split())
    assert said / 4 < peak < said
