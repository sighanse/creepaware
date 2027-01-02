"""Draw the places a command complains of as one SVG file: the board with numbers on it, then a close-up of each.

  python creepaware route BOARD --picture out/problems.svg
  python creepaware check BOARD --picture out/problems.svg      # any browser opens it

Both sides are drawn as KiCad shows them, the bottom seen through the board, so places can be compared. In a close-up
the two nets concerned are red and blue, the black line is the measured way between them and the dashed circle is as
large as the distance asked for. The text is that of the screen. The same board and problems give the same file.
"""
from __future__ import annotations

import argparse
import html
import math
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from creepaware._internal import board_copper, gap_check, json_report
from creepaware._internal.areas import Area, side_by_side
from creepaware._internal.geometry import nm
from creepaware._internal.kicad import board as kb

SIDES = ("top", "bottom")
MOST = 24                 # close-ups in one file; the others are on the overview, with their text below it
WIDE, MARGIN = 1200, 20   # pixels: the sheet and its border
HIGH = 800                # pixels, the overview at most
PANEL, ROOM = 570, 380    # pixels, width and height of a close-up
SMALL, LARGE = 5.0, 60.0  # mm, what a close-up shows across its height: at least, at most
LINE, WRAP = 17, 84       # pixels from one line of text to the next, letters in a line
SAME = 0.5                # mm, two problems of the same nets this near are one place
FINE = 0.005              # mm, how far a drawn outline may be off
RED, BLUE, NEAR, FAR = "#c62828", "#1565c0", "#8d8d8d", "#d0d0d0"   # the two nets, copper on this side and the other


@dataclass(frozen=True)
class Problem:
    """One place to show. x, y: KiCad's page coordinates (mm); layer: 0 top, 1 bottom, None both or unknown."""

    title: str
    text: str
    x: float
    y: float
    layer: int | None = None
    need: float = 0.0             # mm, the circle's radius; 0: only the place is marked
    nets: tuple[str, ...] = ()    # at most two are coloured
    ways: tuple[tuple[tuple[float, float], ...], ...] = ()   # lines to draw between them


def add_option(ap: argparse._ActionsContainer) -> None:
    """Add the option that asks for a picture."""
    ap.add_argument("--picture", type=json_report.file_type(".svg"), metavar="FILE.svg",
                    help="draw the board and each problem found, for a browser")


def of_gap(gap: gap_check.Gap, title: str) -> Problem:
    """Return a place too close as a problem."""
    layer = SIDES.index(gap.layer) if gap.layer in SIDES else None
    way = tuple((x, y) for x, y, _side in gap.path)
    text = gap_check.line(gap).removeprefix("TOO CLOSE: ").removeprefix("accepted, ")   # the title says so already
    return Problem(title, text, gap.x, gap.y, layer, gap.need, (gap.net, gap.other), (way,) * bool(way))


def _clean(text: str) -> str:
    """Return text for XML: escaped, and without the control characters no XML file may hold."""
    return html.escape("".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in text))


def _path(area: Area) -> str:
    """Return an area as SVG path data in mm; holes stay open with the even-odd rule."""
    return "".join("M" + " ".join(f"{x / 1e6:.3f},{y / 1e6:.3f}" for x, y in ring) + "Z"
                   for ring in area.plainer(nm(FINE)).rings)


def _holes(board: Any) -> str:
    """Return the drilled holes of pads and vias as SVG path data."""
    holes = side_by_side(pad.hole(error=nm(FINE), inside=True) for pad in kb.pads(board) if pad.has_hole)
    out = [_path(holes.merged())]   # one hole over another must not cancel it out
    for via in kb.tracks(board):
        if isinstance(via, kb.Via) and via.drill:
            x, y, r = via.at[0] / 1e6, via.at[1] / 1e6, via.drill / 2e6
            arc = f"a{r:.3f},{r:.3f} 0 1 0"
            out.append(f"M{x - r:.3f},{y:.3f}{arc} {2 * r:.3f},0{arc} {-2 * r:.3f},0Z")
    return "".join(out)


class _Sheet:
    """The drawing: the board's shapes once, shown in as many windows as needed."""

    def __init__(self, board: Any, zones: board_copper.Zones | None) -> None:
        """Take the board's shapes; zones as in board_copper.copper_of."""
        copper = board_copper.copper_of(board, zones)
        self.ids = {net: k for k, net in enumerate(sorted(copper))}
        ground = board_copper.outline(board)
        x0, y0, x1, y1 = ground.box
        self.area = (x0 / 1e6, y0 / 1e6, (x1 - x0) / 1e6, (y1 - y0) / 1e6)
        self.shapes = [f'<path id="b" d="{_path(ground)}"/>', f'<path id="h" d="{_holes(board)}"/>']
        self.sides: tuple[list[str], list[str]] = ([], [])
        for net, k in self.ids.items():
            for side, poly in enumerate(copper[net].values()):
                if poly:
                    self.sides[side].append(f"n{k}s{side}")
                    self.shapes.append(f'<path id="n{k}s{side}" d="{_path(poly)}"/>')
        self.shapes += [f'<g id="s{side}">' + "".join(f'<use href="#{i}"/>' for i in ids) + "</g>"
                        for side, ids in enumerate(self.sides)]

    def window(self, box: tuple[float, float, float, float], view: tuple[float, float, float, float],
               layer: int | None, nets: Sequence[str], marks: str) -> str:
        """Return the board as seen in view (mm) drawn into box (pixels); the side of layer lies on top."""
        x, y, w, h = box
        near = layer or 0
        seen = " ".join(f"{v:.3f}" for v in view)
        out = [f'<svg x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" viewBox="{seen}" fill-rule="evenodd">',
               '<use href="#b" fill="#f3eedd"/>']
        for side in (1 - near, near):
            out.append(f'<use href="#s{side}" fill="{NEAR if side == near else FAR}"/>')
            for net, colour in zip(nets, (RED, BLUE), strict=False):
                if (name := f"n{self.ids.get(net, -1)}s{side}") in self.sides[side]:
                    pale = "" if side == near else ' fill-opacity="0.35"'
                    out.append(f'<use href="#{name}" fill="{colour}"{pale}/>')
        return "".join([*out, '<use href="#h" fill="#fff"/>', marks, "</svg>"])


def _lines(text: str) -> list[str]:
    """Return text cut into lines that fit under a close-up."""
    return [part for line in text.splitlines() for part in textwrap.wrap(line, WRAP, subsequent_indent="   ") or [""]]


def _write(x: float, y: float, text: str, size: int = 13, more: str = "") -> str:
    """Return a line of text, its foot at y (pixels)."""
    return f'<text x="{x:g}" y="{y:g}" font-size="{size}"{more}>{_clean(text)}</text>'


def merged(problems: Sequence[Problem]) -> list[Problem]:
    """Return the problems with those of the same kind, nets and place as one: a pad's top and bottom, say."""
    out: list[Problem] = []
    for p in problems:
        for k, q in enumerate(out):
            if (p.title, p.nets) == (q.title, q.nets) and math.dist((p.x, p.y), (q.x, q.y)) <= SAME:
                out[k] = replace(q, text=q.text if p.text == q.text else f"{q.text}\n{p.text}",
                                 layer=q.layer if p.layer == q.layer else None, need=max(p.need, q.need),
                                 ways=q.ways + p.ways)
                break
        else:
            out.append(p)
    return out


def labels(problems: Sequence[Problem], wide: float, high: float) -> list[tuple[Problem, str]]:
    """Return the numbers to write on the board, each at the first of the places that lie within wide and high (mm)."""
    groups: list[tuple[Problem, list[int]]] = []
    for number, p in enumerate(problems, 1):
        near = next((g for q, g in groups if abs(p.x - q.x) < wide and abs(p.y - q.y) < high), None)
        if near is None:
            groups.append((p, [number]))
        else:
            near.append(number)
    return [(p, ", ".join(map(str, numbers[:2])) + (f" +{len(numbers) - 2}" if len(numbers) > 2 else ""))
            for p, numbers in groups]


def _labels(problems: Sequence[Problem], mm: float) -> str:
    """Return the numbered marks of the overview; mm: the size of a pixel there."""
    out = []
    for p, label in labels(problems, 36 * mm, 20 * mm):
        wide = 10 + 7 * len(label)
        out.append(f'<circle cx="{p.x:.3f}" cy="{p.y:.3f}" r="{3 * mm:.3f}" fill="{RED}"/>'
                   f'<rect x="{p.x - wide / 2 * mm:.3f}" y="{p.y - 9 * mm:.3f}" width="{wide * mm:.3f}" '
                   f'height="{18 * mm:.3f}" rx="{9 * mm:.3f}" fill="#fff" fill-opacity="0.85" stroke="{RED}" '
                   f'stroke-width="{2 * mm:.3f}"/><text x="{p.x:.3f}" y="{p.y + 4 * mm:.3f}" '
                   f'font-size="{12 * mm:.3f}" text-anchor="middle">{label}</text>')
    return "".join(out)


def _way(way: Sequence[tuple[float, float]], mm: float) -> str:
    """Return the way between two pieces of copper as a line that shows on any colour; mm: the size of a pixel."""
    points = " ".join(f"{x:.3f},{y:.3f}" for x, y in way)
    return "".join(f'<polyline points="{points}" fill="none" stroke="{colour}" stroke-width="{wide * mm:.4f}" '
                   'stroke-linecap="round" stroke-linejoin="round"/>' for colour, wide in (("#fff", 6), ("#000", 2.5)))


def _close_up(sheet: _Sheet, problem: Problem, number: int, x: float, y: float) -> str:
    """Return a problem's close-up with its title and text, its top left corner at x, y (pixels)."""
    high = min(max(6 * problem.need, SMALL), LARGE)
    wide = high * PANEL / ROOM
    mm = high / ROOM
    circle = (f'<circle cx="{problem.x:.3f}" cy="{problem.y:.3f}" r="{problem.need or 8 * mm:.3f}" fill="none" '
              f'stroke="#000" stroke-width="{1.5 * mm:.4f}" stroke-dasharray="{6 * mm:.4f} {4 * mm:.4f}"/>'
              f'<circle cx="{problem.x:.3f}" cy="{problem.y:.3f}" r="{2 * mm:.4f}"/>')
    marks = "".join(_way(way, mm) for way in problem.ways) + circle
    view = problem.x - wide / 2, problem.y - high / 2, wide, high
    side = "both sides" if problem.layer is None else f"{SIDES[problem.layer]} side in front"
    bar = next(v for v in (20, 10, 5, 2, 1, 0.5) if v < wide / 4)
    out = [_write(x, y + 15, f"{number}  {problem.title}", 15, ' font-weight="bold"')]
    at = x
    for net, colour in zip(problem.nets, (RED, BLUE), strict=False):
        out.append(f'<rect x="{at:g}" y="{y + 24:g}" width="12" height="12" fill="{colour}"/>'
                   + _write(at + 17, y + 35, net[:30]))
        at += 32 + 7.5 * len(net[:30])
    out += [_write(x + PANEL, y + 35, side, 13, ' text-anchor="end"'),
            sheet.window((x, y + 42, PANEL, ROOM), view, problem.layer, problem.nets, marks),
            f'<path d="M{x + 12:g},{y + 30 + ROOM:g}h{bar / mm:g}" stroke="#000" stroke-width="3"/>',
            _write(x + 18 + bar / mm, y + 34 + ROOM, f"{bar:g} mm")]
    out += [_write(x, y + 42 + ROOM + LINE * (k + 1), line) for k, line in enumerate(_lines(problem.text))]
    return "".join(out)


def draw(board: Any, title: str, problems: Sequence[Problem], zones: board_copper.Zones | None = None) -> str:
    """Return the picture (SVG) of a board and its problems; zones: as in board_copper.copper_of."""
    sheet, problems = _Sheet(board, zones), merged(problems)
    left, top, w, h = sheet.area
    scale = min((WIDE - 2 * MARGIN) / w, HIGH / h)   # pixels per mm
    marks = _labels(problems, 1 / scale)
    out = [_write(MARGIN, 34, title, 20, ' font-weight="bold"'),
           _write(MARGIN, 56, (f"{len(problems)} place(s) marked" if problems else "No problem to show")
                  + ". Dark grey: top copper, light grey: bottom copper, seen through the board.")]
    edge = 8 / scale   # so that the outline and a mark on it aren't cut off
    out.append(sheet.window((MARGIN - 8, 62, w * scale + 16, h * scale + 16),
                            (left - edge, top - edge, w + 2 * edge, h + 2 * edge), None, (), marks))
    y = 62 + h * scale + 46
    for k in range(0, min(len(problems), MOST), 2):
        row = problems[k:min(k + 2, MOST)]
        out += [_close_up(sheet, p, k + i + 1, MARGIN + i * (PANEL + MARGIN), y) for i, p in enumerate(row)]
        y += 42 + ROOM + LINE * max(len(_lines(p.text)) for p in row) + 34
    for number, p in enumerate(problems[MOST:], MOST + 1):   # no close-up: the text at least
        for line in _lines(f"{number}  {p.title}. {p.text}"):
            out.append(_write(MARGIN, y, line))
            y += LINE
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDE}" height="{y + MARGIN:.0f}" '
            f'font-family="sans-serif"><defs>{"".join(sheet.shapes)}</defs>'
            f'<rect width="100%" height="100%" fill="#fff"/>{"".join(out)}</svg>\n')


def write(path: Path, picture: str) -> None:
    """Write a picture to path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(picture, encoding="utf-8", newline="\n")
    print(f"wrote {path}")
