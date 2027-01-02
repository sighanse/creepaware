"""Draw the pictures of the README and the manual: a slot, the demo board routed, faults on it, and thermal spokes.

  python -m creepaware.tests.readme_pictures      # writes pictures/*.svg anew; needs KiCad

test_readme_pictures.py fails when a picture no longer shows what the commands do.
"""
from __future__ import annotations

import html
import math
import tempfile
import textwrap
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creepaware._internal import check_board, demo_board, gap_check, marked_copy, picture, route_signals

PACKAGE = Path(__file__).resolve().parents[1]
FOLDER = next(p for p in (PACKAGE / "pictures", PACKAGE.parent / "pictures") if p.is_dir())   # or at a repository's top
ROUTED, CHECKED, MARKED = "demo-routed.svg", "demo-checked.svg", "demo-marked.svg"
SLOT, SPOKES = "creepage-slot.svg", "thermal-spokes.svg"
Point = tuple[float, float]

BOARD, POUR, MAINS, LOW, HOLE = "#1f6b4f", "#3f8f70", "#f08a4b", "#ffe27a", "#123f2f"
THROUGH_AIR = "#8cc8ff"
STYLE = """<style>
  text { font-family: sans-serif; fill: #1d2b26 }
  .good { fill: #1a7f37 } .bad { fill: #c62828 }
  @media (prefers-color-scheme: dark) { text { fill: #e8efe9 } .good { fill: #56d364 } .bad { fill: #ff7b72 } }
</style>"""


def svg(width: float, height: float, title: str, body: Iterable[str]) -> str:
    """Return an SVG file with a title for those who can't see it."""
    head = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:g} {height:g}" width="{width:g}" '
            f'height="{height:g}">')
    return "\n".join([head, f"<title>{title}</title>", STYLE, *body, "</svg>\n"])


def text(x: float, y: float, words: str, size: float = 15, more: str = "") -> str:
    """Return a line of text, its middle at x and its foot at y."""
    return f'<text x="{x:g}" y="{y:g}" font-size="{size:g}" text-anchor="middle"{more}>{words}</text>'


# --- the demo board ---

SCALE, GAP, HEAD = 5.0, 24.0, 28.0   # pixels: per mm, between the two boards, and above them for a heading


def colour(net: str) -> str:
    """Return the colour of a net's copper."""
    return MAINS if net in demo_board.MAINS else LOW


def pads() -> str:
    """Return the demo board's pads (mm from its corner), each part with its name."""
    out = []
    for part in demo_board.PARTS:
        w, h = part.size
        for net, dx, dy in part.pads:
            x, y = part.x + dx, part.y + dy
            out.append(f'<circle cx="{x:g}" cy="{y:g}" r="{w / 2:g}" fill="{colour(net)}"/>'
                       f'<circle cx="{x:g}" cy="{y:g}" r="{part.drill / 2:g}" fill="{HOLE}"/>' if part.drill else
                       f'<rect x="{x - w / 2:g}" y="{y - h / 2:g}" width="{w:g}" height="{h:g}" fill="{colour(net)}"/>')
    return "".join(out)


def links() -> str:
    """Return the connections still to make as thin lines: each net's pads joined the shortest way."""
    nets: dict[str, list[Point]] = {}
    for part in demo_board.PARTS:
        for net, dx, dy in part.pads:
            nets.setdefault(net, []).append((part.x + dx, part.y + dy))
    out = []
    for net, places in nets.items():
        done, left = places[:1], places[1:]
        while left:
            a, b = min(((p, q) for p in done for q in left), key=lambda ends: math.dist(*ends))
            out.append(f'<path d="M{a[0]:g} {a[1]:g}L{b[0]:g} {b[1]:g}" stroke="{colour(net)}" stroke-width="0.2" '
                       'stroke-dasharray="0.8 0.6"/>')
            left.remove(b)
            done.append(b)
    return "".join(out)


def tracks(board: Any) -> str:
    """Return a routed demo board's tracks; those on the bottom are paler."""
    import pcbnew
    mm = pcbnew.ToMM
    sides: tuple[list[str], list[str]] = ([], [])   # bottom, top: the top is drawn over the bottom
    for t in board.GetTracks():
        a, b = t.GetStart(), t.GetEnd()
        (x0, y0), (x1, y1) = ((mm(p.x) - demo_board.CORNER[0], mm(p.y) - demo_board.CORNER[1]) for p in (a, b))
        top = t.GetLayer() == pcbnew.F_Cu
        pale = "" if top else ' stroke-opacity="0.6"'
        sides[top].append(f'<path d="M{x0:.2f} {y0:.2f}L{x1:.2f} {y1:.2f}" stroke="{colour(t.GetNetname())}" '
                          f'stroke-width="{mm(t.GetWidth()):g}"{pale}/>')
    return "".join(line for side in sides for line in sorted(side))


def pour(board: Any) -> str:
    """Return the filled GND pour on the top."""
    import pcbnew

    from creepaware._internal.kicad.convert import taken
    zone = next(z for z in board.Zones() if z.IsOnLayer(pcbnew.F_Cu))
    x, y = demo_board.CORNER
    return (f'<path transform="translate({-x:g} {-y:g})" fill="{POUR}" fill-rule="evenodd" '
            f'd="{picture._path(taken(zone.GetFilledPolysList(pcbnew.F_Cu)))}"/>')


def routed_demo(folder: Path) -> Any:
    """Return the demo board as `demo` and `route` leave it in folder, its pours filled."""
    import pcbnew
    pcb, out = folder / "demo.kicad_pcb", folder / "routed.kicad_pcb"
    demo_board.make(pcb)
    if route_signals.main([str(pcb), "--out", str(out)]):
        raise SystemExit("the demo board doesn't route")
    return pcbnew.LoadBoard(str(out.with_name(f"{out.stem}-filled{out.suffix}")))


def demo_picture(board: Any) -> str:
    """Return the picture of the demo board without tracks, and as routed (board)."""
    w, h = (v * SCALE for v in demo_board.SIZE)
    body = []
    boards = (("The demo board", links() + pads()),
              ("After creepaware route", f"{pour(board)}\n{tracks(board)}{pads()}"))
    for k, (name, inside) in enumerate(boards):
        x = k * (w + GAP)
        place = f"translate({x:g} {HEAD:g}) scale({SCALE:g})"
        body += [text(x + w / 2, 18, name), f'<g transform="{place}" stroke-linecap="round">',
                 f'<rect width="{w / SCALE:g}" height="{h / SCALE:g}" rx="1.5" fill="{BOARD}"/>', inside, "</g>"]
    x, y = 0.0, HEAD + h + 24
    for shade, words, room in ((MAINS, "Mains", 80.0), (LOW, "Low voltage", 122.0), (POUR, "Ground pour", 122.0),
                               (BOARD, "Bare board", 0.0)):
        body.append(f'<rect x="{x:g}" y="{y - 12:g}" width="14" height="14" rx="3" fill="{shade}"/>'
                    + text(x + 20, y, words, 14).replace("middle", "start"))
        x += room
    return svg(2 * w + GAP, y + 10, "The demo board before and after routing: the tracks and the ground pour keep away "
               "from the mains side", body)


# --- the demo board with a pour too near ---

WIDE, HIGH, ZOOM = 390.0, 300.0, 18.0   # pixels: each half, and per mm in the close-up
MARK = "#ffffff"


def faulty_demo(folder: Path) -> tuple[Any, list[gap_check.Gap]]:
    """Return the demo board with its pour too near the mains side, filled, and the places `check` finds, one a pad."""
    import pcbnew
    pcb = folder / "close.kicad_pcb"
    demo_board.make(pcb, demo_board.CLOSE_X)
    gap_check.fill(pcb)
    board = pcbnew.LoadBoard(str(pcb))
    found = gap_check.check(board, gap_check.rules_of(pcb))
    return board, [g for g in found if not g.part and g.layer == "top"]   # the bottom has the same


def marks(gaps: Iterable[gap_check.Gap], line: float) -> str:
    """Return a circle as large as the distance required and the measured way, for each place (mm)."""
    x0, y0 = demo_board.CORNER
    return "".join(f'<circle cx="{g.x - x0:.2f}" cy="{g.y - y0:.2f}" r="{g.need:g}" fill="none" stroke="{MARK}" '
                   f'stroke-width="{line:g}" stroke-dasharray="{4 * line:g} {3 * line:g}"/><path d="M'
                   + "L".join(f"{x - x0:.2f} {y - y0:.2f}" for x, y, _ in g.path)
                   + f'" fill="none" stroke="{MARK}" stroke-width="{2 * line:g}"/>' for g in gaps)


def check_picture(board: Any, gaps: list[gap_check.Gap]) -> str:
    """Return the picture of what `check` finds: every place on the board, and the first one near by."""
    (w, h), (x0, y0), first = demo_board.SIZE, demo_board.CORNER, gaps[0]
    scale = min(HIGH / h, WIDE / w)
    wide, high = WIDE / ZOOM, HIGH / ZOOM
    left, top = (WIDE - w * scale) / 2, HEAD + (HIGH - h * scale) / 2
    near = f"{first.x - x0 - wide / 2:.2f} {first.y - y0 - high / 2:.2f} {wide:.2f} {high:.2f}"
    boards = ((0.0, left, w * scale, f"0 0 {w:g} {h:g}", 0.25, "What creepaware check finds"),
              (WIDE + GAP, 0.0, WIDE, near, 0.1, "Place 1, close up"))
    body = []
    for at, inset, width, view, line, name in boards:
        body += [text(at + WIDE / 2, 18, name),
                 f'<svg x="{at + inset:g}" y="{HEAD:g}" width="{width:g}" height="{HIGH:g}" viewBox="{view}">',
                 f'<rect width="{w:g}" height="{h:g}" rx="1.5" fill="{BOARD}"/>',
                 pour(board), pads(), marks(gaps, line), "</svg>"]
    body += [text(left + (g.x - x0 + g.need) * scale + 12, top + (g.y - y0) * scale + 6, str(k), 17,
                  f' style="fill: {MARK}" font-weight="bold"') for k, g in enumerate(gaps, 1)]
    told = f"{first.net} to {first.other}: {first.gap:.2f} mm, but the rule requires {first.need:g} mm"
    body += [text(WIDE + GAP + WIDE / 2, HEAD + HIGH + 24, told, 15, ' class="bad" font-weight="bold"'),
             text(WIDE / 2, HEAD + HIGH + 24, f"{len(gaps)} places too close to the ground pour", 15,
                  ' class="bad" font-weight="bold"')]
    return svg(2 * WIDE + GAP, HEAD + HIGH + 36, "The demo board with a ground pour too near the mains side: each "
               "place too close has a number, a circle as large as the distance required and "
               "a line along the measured way",
               body)


# --- the same board as `check --mark` leaves it ---

def marked_demo(folder: Path) -> Any:
    """Return the copy that `check --mark` writes of the demo board with its pour too near the mains side."""
    import pcbnew
    pcb, out = folder / "close.kicad_pcb", folder / "marked.kicad_pcb"
    demo_board.make(pcb, demo_board.CLOSE_X)
    if check_board.main([str(pcb), "--fill", "--mark", str(out)]) != 1:
        raise SystemExit("check finds nothing on the faulty demo board")
    return pcbnew.LoadBoard(str(out))


def on_the_layer(board: Any) -> tuple[str, list[str]]:
    """Return what stands on the layer of the marks: the circles, lines and numbers (mm), and the list beside them."""
    import pcbnew
    mm, (x0, y0) = pcbnew.ToMM, demo_board.CORNER
    shapes, rows = [], []
    for d in board.GetDrawings():
        if board.GetLayerName(d.GetLayer()) != marked_copy.LAYER:
            continue
        x, y = mm(d.GetPosition().x) - x0, mm(d.GetPosition().y) - y0
        if isinstance(d, pcbnew.PCB_TEXT):
            if x > demo_board.SIZE[0]:
                rows.append((y, str(d.GetText())))
            else:
                shapes.append(f'<text x="{x:.2f}" y="{y + 1.2:.2f}" font-size="3.6" font-weight="bold" '
                              f'style="fill: {MARK}">{d.GetText()}</text>')
        elif d.GetShape() == pcbnew.SHAPE_T_CIRCLE:
            shapes.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{mm(d.GetRadius()):g}" fill="none" stroke="{MARK}" '
                          'stroke-width="0.25"/>')
        else:
            a, b = d.GetStart(), d.GetEnd()
            shapes.append(f'<path d="M{mm(a.x) - x0:.2f} {mm(a.y) - y0:.2f}L{mm(b.x) - x0:.2f} {mm(b.y) - y0:.2f}" '
                          f'stroke="{MARK}" stroke-width="0.5"/>')
    return "".join(sorted(shapes)), [row for _y, row in sorted(rows)]


def mark_picture(board: Any) -> str:
    """Return the picture of a marked copy: the board, and the list beside it with its lines broken to fit."""
    (w, h), (shapes, rows) = demo_board.SIZE, on_the_layer(board)
    scale, step = WIDE / w, 17.0
    body = [f'<g transform="scale({scale:g})">', f'<rect width="{w:g}" height="{h:g}" rx="1.5" fill="{BOARD}"/>',
            pour(board), pads(), shapes, "</g>"]
    y = 14.0
    for row in rows:
        more = row.startswith(" ")   # a further line of the same number
        for k, line in enumerate(textwrap.wrap(row.strip(), 58)):
            x = WIDE + GAP + (16 if more or k else 0)
            body.append(text(x, y, html.escape(line), 13).replace("middle", "start"))
            y += step
    return svg(2 * WIDE + GAP, max(h * scale, y - step) + 8, "The demo board marked by check --mark: each place has "
               "a number, a circle as large as the distance required and a line along the measured way; the list "
               "beside the board says what each is", body)


# --- thermal spokes ---

@dataclass(frozen=True)
class Relief:
    """A round pad beside the straight edge of its pour, with a ring of bare board round it (mm)."""

    pad: float = 1.6     # radius
    ring: float = 2.4    # radius
    spoke: float = 0.7   # width
    edge: float = 2.0    # from the pad's middle to the pour's edge, on the right

    def spokes(self, turn: float) -> list[float]:
        """Return the angles (degrees) of the spokes whose whole end meets the pour, the four turned by turn."""
        def reach(angle: float) -> float:
            """Return how far right the spoke's end lies."""
            a = math.radians(angle)
            return self.ring * math.cos(a) + self.spoke / 2 * abs(math.sin(a))
        return [a for a in (turn + 90 * k for k in range(4)) if reach(a) <= self.edge]


RELIEF, TURN = Relief(), 45.0


def spoke_picture() -> str:
    """Return the picture of a pad at the edge of a pour, its spokes as KiCad draws them and as turned."""
    wide, high, scale, pad = 390.0, 200.0, 30.0, RELIEF
    view = f"{-wide / 2 / scale:.3f} {-high / 2 / scale:.3f} {wide / scale:.3f} {high / scale:.3f}"
    body = []
    for x, turn, name in ((0.0, 0.0, "Upright"), (414.0, TURN, f"Turned by {TURN:g} degrees")):
        met = pad.spokes(turn)
        body += [f'<svg x="{x:g}" y="0" width="{wide:g}" height="{high:g}" viewBox="{view}">',
                 f'<rect x="-9" y="-9" width="18" height="18" fill="{BOARD}"/>',
                 f'<rect x="-9" y="-9" width="{9 + pad.edge:g}" height="18" fill="{POUR}"/>',
                 f'<circle r="{pad.ring:g}" fill="{BOARD}"/>',
                 *(f'<path transform="rotate({a:g})" d="M0 0H{pad.ring + 0.05:g}" stroke="{POUR}" '
                   f'stroke-width="{pad.spoke:g}"/>' for a in met),
                 f'<circle r="{pad.pad:g}" fill="{LOW}"/><circle r="0.8" fill="{HOLE}"/></svg>',
                 text(x + wide / 2, high + 26, f"{name}: {len(met)} of 4 spokes reach the pour", 15,
                      f' class="{"good" if len(met) == 4 else "bad"}" font-weight="bold"')]
    return svg(804, 238, "A pad at the edge of a ground pour: upright, one of its four spokes meets no copper; turned, "
               "all four do", body)


# --- creepage round a slot ---

@dataclass(frozen=True)
class Slot:
    """Two round pads with a slot between them, upright and with round ends (mm)."""

    apart: float            # between the pads' centres
    pad: float              # radius of a pad
    width: float            # of the slot
    length: float           # from end to end

    @property
    def air(self) -> float:
        """Return the distance straight from pad to pad."""
        return self.apart - 2 * self.pad

    def way(self) -> tuple[Point, Point, float]:
        """Return where the shortest way leaves the left pad and meets the slot's upper end, and its whole length.

        The origin is the middle of the slot. The way is straight from the pad to the round end, follows it, and goes on
        to the other pad as in a mirror.
        """
        r, up = self.width / 2, (self.length - self.width) / 2   # the end's radius, and its centre above the middle
        far = math.hypot(self.apart / 2, up)
        lean = math.acos(r / far) - math.atan2(up, self.apart / 2)   # of the radius to where the line touches
        touch = (-r * math.cos(lean), -up - r * math.sin(lean))
        line = math.sqrt(far ** 2 - r ** 2)
        share = self.pad / line
        leave = (-self.apart / 2 + share * (touch[0] + self.apart / 2), share * touch[1])
        return leave, touch, 2 * (line - self.pad) + r * (math.pi - 2 * lean)


SHORT, LONG = Slot(8.2, 1.5, 1.5, 3.9), Slot(8.2, 1.5, 1.5, 5.5)
AIR, SURFACE = 5.0, 6.4     # mm, required: clearance and creepage, as on the demo board


def panel(slot: Slot, x: float) -> list[str]:
    """Return one of the two slots with its distances, its left edge at x (pixels)."""
    wide, high, scale = 390.0, 230.0, 28.0
    (ax, ay), (bx, by), long = slot.way()
    r, a, good = slot.width / 2, slot.apart / 2, long >= SURFACE
    path = f"M{ax:.3f} {ay:.3f}L{bx:.3f} {by:.3f}A{r:g} {r:g} 0 0 1 {-bx:.3f} {by:.3f}L{-ax:.3f} {ay:.3f}"
    pad = f'cy="0" r="{slot.pad:g}" fill="{MAINS}"/>'
    hole = f'x="{-r:g}" y="{-slot.length / 2:g}" width="{2 * r:g}" height="{slot.length:g}" rx="{r:g}"'
    dashes = f'stroke="{THROUGH_AIR}" stroke-width="0.12" stroke-dasharray="0.3 0.2"'
    return [f'<g transform="translate({x:g} 0)">', f'<rect width="{wide:g}" height="{high:g}" rx="8" fill="{BOARD}"/>',
            f'<g transform="translate({wide / 2:g} {high / 2 + 12:g}) scale({scale:g})" fill="none">',
            f'<rect class="slot" {hole}/>', f'<circle cx="{-a:g}" {pad}<circle cx="{a:g}" {pad}',
            f'<path d="M{slot.pad - a:g} 0H{a - slot.pad:g}" {dashes}/>',
            f'<path d="{path}" stroke="{LOW}" stroke-width="0.18" stroke-linecap="round"/></g>',
            text(wide / 2, 26, f"creepage {long:.1f} mm, along the surface", 15, ' class="along" font-weight="bold"'),
            text(wide / 2, high - 12, f"clearance {slot.air:.1f} mm, through the air", 14, ' class="air"'),
            text(wide / 2, high + 26, ("Far enough" if good else "Too close")
                 + f": the rule requires {SURFACE:g} mm of creepage", 15,
                 f' class="{"good" if good else "bad"}" font-weight="bold"'), "</g>"]


def slot_picture() -> str:
    """Return the picture of a slot that is too short, and one that is long enough."""
    words = f".along {{ fill: {LOW} }} .air {{ fill: {THROUGH_AIR} }}"   # said again for dark, over STYLE
    style = (f"<style>{words} .slot {{ fill: #fff }} "
             f"@media (prefers-color-scheme: dark) {{ {words} .slot {{ fill: #0d1117 }} }}</style>")
    return svg(804, 268, "Creepage goes round a slot, clearance straight over it: with a longer slot the same pads are "
               "far enough apart", [style, *panel(SHORT, 0), *panel(LONG, 414)])


def main() -> None:
    """Write all pictures."""
    with tempfile.TemporaryDirectory() as folder:
        picture.write(FOLDER / ROUTED, demo_picture(routed_demo(Path(folder))))
        picture.write(FOLDER / CHECKED, check_picture(*faulty_demo(Path(folder))))
        picture.write(FOLDER / MARKED, mark_picture(marked_demo(Path(folder))))
    picture.write(FOLDER / SPOKES, spoke_picture())
    picture.write(FOLDER / SLOT, slot_picture())


if __name__ == "__main__":
    main()
