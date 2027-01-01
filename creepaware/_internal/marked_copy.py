"""Mark the places a check complains of in a copy of the board, to see them in KiCad itself (needs pcbnew).

  python creepaware check BOARD --mark out/marked.kicad_pcb   # open the copy in KiCad

Everything is drawn on one of KiCad's user layers, called LAYER: at each place its number, a circle as large as the
distance asked for and the measured way between the two nets; right of the board a list of the numbers with the text of
the screen. The numbers are those of the picture (picture.py). The layer isn't copper and no Gerber file has it unless
somebody asks for it, but the copy is there to look at, not to order from.
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path

from creepaware._internal import board_copper, board_files, json_report, picture
from creepaware._internal.errors import BoardError
from creepaware._internal.kicad import writer

LAYER = "creepaware"
THIN, THICK = 0.1, 0.2   # mm, the circle and the measured way
HIGH = 1.5               # mm, the letters
ROW = 2.5                # mm from one line of the list to the next
SPOT = 1.0               # mm, the circle's radius where no distance is asked


def add_options(ap: argparse.ArgumentParser) -> None:
    """Add --mark and --overwrite to a command's options."""
    ap.add_argument("--mark", type=json_report.file_type(".kicad_pcb"), metavar="FILE.kicad_pcb",
                    help=f"write a copy of the board with each problem marked on a layer called {LAYER}, for KiCad")
    ap.add_argument("--overwrite", action="store_true", help="let --mark replace a board from an earlier run outside "
                    f"{board_files.OUT_DIR.name}/")


def begin(ap: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Stop when the copy would replace a board that nobody said may go; remove an earlier run's copy."""
    if args.mark:
        files = [args.mark.with_suffix(ext) for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru")]
        board_files.check_out(args.mark, [args.pcb], args.overwrite, files, "--mark")
        json_report.clear(args.mark)
    elif args.overwrite:
        ap.error("--overwrite needs --mark FILE.kicad_pcb")


def write(measured: Path, source: Path, out: Path, problems: Sequence[picture.Problem]) -> None:
    """Write a copy of the board that was measured, with the problems marked, and the rules beside source, to out."""
    board = board_files.load_board(measured)
    if (layer := writer.mark_layer(board, LAYER)) is None:
        raise BoardError(f"--mark: {source} has no user layer free for the marks")
    problems = picture.merged(problems)
    for p in problems:
        writer.add_circle(board, layer, (p.x, p.y), p.need or SPOT, THIN)
        for way in p.ways:
            for ends in pairwise(way):
                if ends[0] != ends[1]:
                    writer.add_line(board, layer, ends, THICK)
    for p, label in picture.labels(problems, 4 * HIGH, 1.5 * HIGH):
        writer.add_text(board, layer, (p.x + (p.need or SPOT) + HIGH / 2, p.y), label, HIGH)
    _x0, top, right, _y1 = (v / 1e6 for v in board_copper.outline(board).box)
    count = f"{len(problems)} place(s) marked" if problems else "none marked"
    rows = [f"creepaware check of {source.name}: {count}"]
    for number, p in enumerate(problems, 1):
        first, *more = p.text.splitlines() or [""]
        rows += [f"{number}  {p.title}. {first}", *(f"    {line}" for line in more)]
    for k, row in enumerate(rows):
        writer.add_text(board, layer, (right + 10, top + k * ROW), _clean(row), HIGH)
    board_files.save(board, source, out)
    print(f"wrote {out}: a copy to look at in KiCad, the marks are on its layer {LAYER}")


def _clean(text: str) -> str:
    """Return text without control characters: a name from a board may hold some."""
    return "".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in text)
