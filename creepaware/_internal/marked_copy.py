"""Mark the places a command complains of in a copy of the board, to see them in KiCad itself (needs pcbnew).

  python creepaware check BOARD --mark out/marked.kicad_pcb   # open the copy in KiCad; route and pour have it too

Everything is drawn on one of KiCad's user layers, called LAYER: at each place its number, a circle as large as the
distance asked for and the measured way between the two nets; right of the board a list of the numbers with the text of
the screen. The numbers are those of the picture (picture.py). The layer isn't copper and no Gerber file has it unless
somebody asks for it, but the copy is there to look at, not to order from.
"""
from __future__ import annotations

import argparse
from collections.abc import Iterable, Sequence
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


def add_option(ap: argparse._ActionsContainer) -> None:
    """Add --mark to a command's options; it heeds the command's --overwrite."""
    ap.add_argument("--mark", type=json_report.file_type(".kicad_pcb"), metavar="FILE.kicad_pcb",
                    help=f"write a copy of the board with each problem marked on a layer called {LAYER}, for KiCad")


def begin(args: argparse.Namespace, inputs: Iterable[Path], results: Iterable[Path] = ()) -> None:
    """Stop when the copy would replace a board that nobody said may go; remove an earlier run's copy.

    inputs: the boards the run reads; results: the files it writes besides.
    """
    if not args.mark:
        return
    files = [args.mark.with_suffix(ext) for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru")]
    board_files.check_out(args.mark, inputs, args.overwrite, files, "--mark")
    taken = {p.resolve() for p in results}
    if both := next((p for p in files if p.resolve() in taken), None):
        raise BoardError(f"--mark {args.mark} would replace {both.name}, a result of the same run: name another file")
    json_report.clear(args.mark)


def write(measured: Path, source: Path, out: Path, problems: Sequence[picture.Problem], command: str,
          failed: Sequence[str]) -> None:
    """Write a copy of the board that was measured, with the problems marked, and the rules beside source, to out.

    command, failed: what was run and why it failed, for the head of the list: not every failure has a place.
    """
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
    rows = [f"creepaware {command} of {source.name}: {count}" + (f"; FAILED: {', '.join(failed)}" if failed else "")]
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
