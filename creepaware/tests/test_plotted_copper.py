"""Plot all kinds of things drawn on copper with KiCad and look for copper the distance check doesn't know of."""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

pcbnew = pytest.importorskip("pcbnew")   # comes with KiCad; without it this module is skipped
from creepaware._internal import board_copper, board_files  # noqa: E402 (after the skip)
from creepaware._internal.areas import Area  # noqa: E402
from creepaware._internal.kicad.convert import given  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("kicad-cli") or not shutil.which("pdftoppm"),
                                reason="needs KiCad's plot, and poppler to turn it into pixels")

DOT = 25.4 / 300   # mm, one pixel
NEAR = 0.06        # mm, how far a pixel's middle may lie outside: about half its diagonal
SIZE = "(effects (font (size 3 3) (thickness 0.4)))"
AUTO = "(effects (font (size 2 2)))"
LINE = "(stroke (width 0.3) (type default))"
THINGS = {   # each round (0, 0)
    "line": f'(gr_line (start -6 -4) (end 6 4) {LINE} (layer "F.Cu"))',
    "dashes": '(gr_line (start -6 -4) (end 6 4) (stroke (width 0.3) (type dash_dot)) (layer "F.Cu"))',
    "arc": f'(gr_arc (start 7 0) (mid 6.0622 3.5) (end 0 7) {LINE} (layer "F.Cu"))',
    "ring": f'(gr_circle (center 0 0) (end 5 0) {LINE} (fill no) (layer "F.Cu"))',
    "curve": f'(gr_curve (pts (xy -6 0) (xy -3 -14) (xy 3 14) (xy 6 0)) {LINE} (layer "F.Cu"))',
    "shape": f'(gr_poly (pts (xy -5 -5) (xy 5 -5) (xy 0 5)) {LINE} (fill yes) (layer "F.Cu"))',
    "text": f'(gr_text "Ågj_" (at 0 0 35) (layer "F.Cu") {SIZE})',
    "own width": f'(gr_text "RST" (at 0 0) (layer "F.Cu") {AUTO})',
    "bar": f'(gr_text "~{{RESET}}" (at 0 0 35) (layer "F.Cu") {SIZE})',
    "bar on two lines": f'(gr_text "~{{ab}}\\n~{{cd}}" (at 0 0) (layer "F.Cu") {SIZE})',
    "cut out": f'(gr_text "~{{RST}}" (at 0 0) (layer "F.Cu" knockout) {SIZE})',
    "box": f'(gr_text_box "ab cd ef gh" (start -6 -6) (end 6 6) (layer "F.Cu") {AUTO} (border yes) {LINE})',
    "dimension": f"""(dimension (type aligned) (layer "F.Cu") (pts (xy -5 3) (xy 5 3)) (height -4)
  (format (prefix "") (suffix "") (units 3) (units_format 1) (precision 4))
  (style (thickness 0.2) (arrow_length 1.27) (text_position_mode 0) (extension_height 0.6) (extension_offset 0.5))
  (gr_text "10 mm" (at 0 -2.5) (layer "F.Cu") {AUTO}))""",
}


def moved(name: str, folder: Path) -> Path:
    """Write a 40 mm board with one of the things in its middle, (40, 40); return its path."""
    path = folder / "one.kicad_pcb"
    path.write_text(f"""(kicad_pcb (version 20260206) (generator "x") (general (thickness 1.6)) (paper "A4")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
 (gr_rect (start -20 -20) (end 20 20) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts"))
 {THINGS[name]})""", encoding="utf-8")
    board = pcbnew.LoadBoard(str(path))
    for item in board.GetDrawings():
        item.Move(pcbnew.VECTOR2I_MM(40, 40))
    board.Save(str(path))
    return path


def plotted(path: Path) -> Iterator[tuple[float, float]]:
    """Yield the middle (mm) of each black pixel on the top side round (40, 40), as KiCad plots the board."""
    pdf = path.with_suffix(".pdf")
    subprocess.run(["kicad-cli", "pcb", "export", "pdf", "-l", "F.Cu", "--black-and-white", "--mode-single", "-o",
                    str(pdf), str(path)], check=True, capture_output=True, timeout=120)
    subprocess.run(["pdftoppm", "-gray", "-r", "300", "-singlefile", str(pdf), str(path.with_suffix(""))], check=True,
                   timeout=60)
    _magic, size, _white, pixels = path.with_suffix(".pgm").read_bytes().split(b"\n", 3)
    wide = int(size.split()[0])
    side = range(int(25 / DOT), int(55 / DOT))
    yield from (((i + 0.5) * DOT, (j + 0.5) * DOT) for j in side for i in side if pixels[j * wide + i] < 100)


@pytest.mark.parametrize("name", THINGS)
def test_what_kicad_plots_is_known_to_the_distance_check(name: str, tmp_path: Path) -> None:
    """Copper it doesn't know of could be too close without a word."""
    path = moved(name, tmp_path)
    known = pcbnew.SHAPE_POLY_SET()
    for both in board_copper.copper_of(board_files.load_board(path)).values():
        known.BooleanAdd(given(both.get(pcbnew.F_Cu, Area())))
    known.Inflate(pcbnew.FromMM(NEAR), pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, 1000)
    black = list(plotted(path))
    assert len(black) * DOT ** 2 > 1   # mm²: it is there at all
    lost = [(round(x - 40, 2), round(y - 40, 2)) for x, y in black if not known.Contains(pcbnew.VECTOR2I_MM(x, y))]
    assert lost == []
