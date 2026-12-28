"""Draw the README's two pictures: the demo board before and after routing, and creepage round a slot.

  python -m creepaware.tests.readme_pictures      # writes pictures/*.svg anew; needs KiCad

test_readme_pictures.py fails when a picture no longer shows what the commands do.
"""
from __future__ import annotations

import math
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creepaware._internal import demo_board, picture, route_signals

PACKAGE = Path(__file__).resolve().parents[1]
FOLDER = next(p for p in (PACKAGE / "pictures", PACKAGE.parent / "pictures") if p.is_dir())   # or at a repository's top
ROUTED, SLOT = "demo-routed.svg", "creepage-slot.svg"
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
    zone = next(z for z in board.Zones() if z.IsOnLayer(pcbnew.F_Cu))
    x, y = demo_board.CORNER
    return (f'<path transform="translate({-x:g} {-y:g})" fill="{POUR}" fill-rule="evenodd" '
            f'd="{picture._path(zone.GetFilledPolysList(pcbnew.F_Cu))}"/>')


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
AIR, SURFACE = 5.0, 6.4     # mm, asked: clearance and creepage, as on the demo board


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
                 + f": the rule asks {SURFACE:g} mm of creepage", 15,
                 f' class="{"good" if good else "bad"}" font-weight="bold"'), "</g>"]


def slot_picture() -> str:
    """Return the picture of a slot that is too short, and one that is long enough."""
    words = f".along {{ fill: {LOW} }} .air {{ fill: {THROUGH_AIR} }}"   # said again for dark, over STYLE
    style = (f"<style>{words} .slot {{ fill: #fff }} "
             f"@media (prefers-color-scheme: dark) {{ {words} .slot {{ fill: #0d1117 }} }}</style>")
    return svg(804, 268, "Creepage goes round a slot, clearance straight over it: with a longer slot the same pads are "
               "far enough apart", [style, *panel(SHORT, 0), *panel(LONG, 414)])


def main() -> None:
    """Write both pictures."""
    with tempfile.TemporaryDirectory() as folder:
        picture.write(FOLDER / ROUTED, demo_picture(routed_demo(Path(folder))))
    picture.write(FOLDER / SLOT, slot_picture())


if __name__ == "__main__":
    main()
