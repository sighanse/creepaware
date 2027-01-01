"""Tests for air_gaps.Air.pours(): zones KiCad filled are silent, and stricter rules find every place too close.

For many more random boards, from the folder that holds creepaware/ (1 to 3 s each):
  python -m creepaware.tests.test_pours 0 300     # seeds 0 to 299: a line for each fault, exit 1 if there is any

KiCad fills the zones, and the gaps are measured a second time between the plain edges of the fills.
"""
from __future__ import annotations

import itertools
import json
import math
import random
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pcbnew")
from creepaware._internal import air_gaps, kicad_cli
from creepaware._internal import board_copper as bc
from creepaware._internal import gap_check as gc
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_files import load_board
from creepaware._internal.kicad.convert import given

Point = tuple[float, float]
Edge = tuple[Point, Point]
HEAD = """(kicad_pcb (version 20260206) (generator "test") (general (thickness 1.6)) (paper "A4")
(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
(gr_rect (start 100 100) (end 140 140) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))"""
SHORT = 0.0055   # mm, what may pass: board_copper.ROUND and the rounding of the numbers here


def zone(net: str, points: list[Point], filled: bool, layer: str = "F.Cu") -> str:
    """Return a zone, filled to its outline or not at all, as a board file has it."""
    line = "(pts " + " ".join(f"(xy {x:.4f} {y:.4f})" for x, y in points) + ")"
    fill = f'(filled_polygon (layer "{layer}") {line})' if filled else ""
    return (f'(zone (net "{net}") (layer "{layer}") (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.25) '
            f"(fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5) (island_removal_mode 1)) (polygon {line}) {fill})")


def box(x: float, y: float, w: float, h: float) -> list[Point]:
    """Return the corners of a rectangle."""
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def book(text: str, least: float = 0.05) -> kr.RuleBook:
    """Return a rule book with these rules, and least (mm) as the clearance of the only net class."""
    return kr.RuleBook({"Default": kr.NetClass("Default", least)}, [], rules=kr.parse_rules(f"(version 1){text}"))


def asking(need: float) -> str:
    """Return a rule that asks a clearance everywhere."""
    return f"(rule all (constraint clearance (min {need}mm)))"


def saved(folder: Path, *things: str) -> Any:
    """Write a board with these things on it, and return it loaded."""
    path = folder / "b.kicad_pcb"
    path.write_text("\n".join([HEAD, *things]) + ")", encoding="utf-8")
    return load_board(path)


SIDE_BY_SIDE = zone("A", box(105, 105, 10, 30), True), zone("B", box(115.1, 110, 15, 20), True)


@pytest.mark.parametrize(("rules", "asked"), [
    (asking(0.5), [(0.5, "all")]), ("", [(0.2, "net class 'Default'")]),
    (asking(0.08), []),   # the last rule that fits decides, also where it asks less than the net class
    (asking(1.0), []),    # find() measures from there on
    ("(rule low (layer B.Cu) (constraint clearance (min 0.5mm)))", [(0.2, "net class 'Default'")])])
def test_two_zones_side_by_side(tmp_path: Path, rules: str, asked: list[tuple[float, str]]) -> None:
    """Zones 0.1 mm apart, of which KiCad's DRC says nothing."""
    found = air_gaps.Air(saved(tmp_path, *SIDE_BY_SIDE), book(rules, 0.2)).pours(gc.LEAST)
    assert [(p.need, p.rule) for p in found] == asked
    assert all(p.gap == pytest.approx(0.09, abs=0.011) for p in found)


@pytest.mark.parametrize("second", [
    zone("A", box(115.1, 110, 15, 20), True), zone("B", box(115.1, 110, 15, 20), True, "B.Cu"),
    '(segment (start 115.2 110) (end 115.2 130) (width 0.2) (layer "F.Cu") (net "B"))'])
def test_only_two_nets_zones_on_one_layer(tmp_path: Path, second: str) -> None:
    """One net, the other layer, or a track, which KiCad's DRC does compare: nothing to say."""
    assert not air_gaps.Air(saved(tmp_path, SIDE_BY_SIDE[0], second), book(asking(0.5))).pours(gc.LEAST)


@pytest.mark.parametrize("name", ["", "shield"])
def test_zones_without_a_net(tmp_path: Path, name: str) -> None:
    """Two of them are one net to KiCad, with a name or not; one beside a net's zone is measured."""
    bare, near = (zone("", box(x, 110, w, 20), True).replace("(hatch", f'(name "{name}") (hatch', 1)
                  for x, w in ((105, 10), (115.1, 5)))
    board = saved(tmp_path, bare, near, zone("B", box(120.2, 110, 5, 20), True))
    (found,) = air_gaps.Air(board, book(asking(0.5))).pours(gc.LEAST)
    assert found.gap == pytest.approx(0.09, abs=0.011)
    assert "B" in {found.net, found.other}


def test_the_check_command_reports_them(tmp_path: Path) -> None:
    """The whole check of a board whose rules ask 0.5 mm between everything."""
    creep = "(rule creep (condition \"A.Type == 'Track'\") (constraint creepage (min 1mm)))"
    found = gc.check(saved(tmp_path, *SIDE_BY_SIDE), book(creep + asking(0.5)))
    assert [(g.need, g.rule) for g in found if g.kind == gc.CLEARANCE] == [(0.5, "all")]


def random_board(seed: int, folder: Path, need: float) -> Any:
    """Return a board with two to five random zones, filled by KiCad to a clearance of need (mm)."""
    rng = random.Random(seed)  # noqa: S311 (test boards)
    things = []
    for i in range(rng.randint(2, 5)):
        x, y, corners, turn = rng.uniform(105, 135), rng.uniform(105, 135), rng.randint(3, 9), rng.uniform(0, math.tau)
        spots = [(x + rng.uniform(4, 18) * math.cos(turn + math.tau * k / corners),
                  y + rng.uniform(4, 18) * math.sin(turn + math.tau * k / corners)) for k in range(corners)]
        spots = [(min(139.5, max(100.5, a)), min(139.5, max(100.5, b))) for a, b in spots]
        things += [zone(f"N{i}", spots, False).replace("(connect_pads", f"(priority {i}) (connect_pads"),
                   f'(via (at {x:.4f} {y:.4f}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "N{i}"))']
    path = folder / "b.kicad_pcb"
    path.write_text("\n".join([HEAD, *things]) + ")", encoding="utf-8")
    path.with_suffix(".kicad_dru").write_text(f"(version 1)\n{asking(need)}\n", encoding="utf-8")
    path.with_suffix(".kicad_pro").write_text(json.dumps(
        {"net_settings": {"classes": [{"name": "Default", "clearance": 0.05}]}, "meta": {"version": 3}}),
        encoding="utf-8")
    kicad_cli.drc(path, folder / "drc.json", 120, "--refill-zones", "--save-board")
    return load_board(path)


def edges(shape: Any) -> list[Edge]:
    """Return the edges of a filled zone, those of its holes too."""
    chains = [c for i in range(shape.OutlineCount())
              for c in (shape.Outline(i), *(shape.Hole(i, k) for k in range(shape.HoleCount(i))))]
    rings = [[(c.CPoint(k).x / 1e6, c.CPoint(k).y / 1e6) for k in range(c.PointCount())] for c in chains]
    return [edge for ring in rings for edge in itertools.pairwise([*ring, ring[0]])]


def off(p: Point, edge: Edge) -> float:
    """Return how far a point is from an edge."""
    (ax, ay), (bx, by) = edge
    dx, dy = bx - ax, by - ay
    long = dx * dx + dy * dy
    along = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / long)) if long else 0.0
    return math.dist(p, (ax + along * dx, ay + along * dy))


def compare(seed: int, folder: Path) -> list[str]:
    """Return what is wrong on a seed's board: a word about zones just filled, or a wrong one under a stricter rule."""
    rng = random.Random(-seed - 1)  # noqa: S311 (test boards)
    need = round(rng.uniform(0.1, 0.9), 3)
    more = round(need + rng.uniform(0.006, 0.09), 3)
    board = random_board(seed, folder, need)
    zones = [z for z in bc.zones_of(board) if z[0].filled(z[1])]
    out = [f"just filled to {need}: {p}" for p in air_gaps.Air(board, book(asking(need)), zones).pours(gc.LEAST)]
    said: dict[frozenset[str], float] = {}
    for p in air_gaps.Air(board, book(asking(more)), zones).pours(gc.LEAST):
        key = frozenset((p.net, p.other))
        said[key] = min(p.gap, said.get(key, math.inf))
    drawn = [(z.net, edges(given(z.fill(layer)))) for z, layer in zones]
    for (a, first), (b, second) in itertools.combinations(drawn, 2):
        real = min(min(*(off(p, f) for p in e), *(off(p, e) for p in f)) for e in first for f in second)
        gap = said.get(frozenset((a, b)))
        if real < more - SHORT if gap is None else not real - bc.SLACK - bc.ROUND <= gap <= min(real, more) + 0.001:
            out.append(f"{a} / {b}, asked {more}: check {gap}, reference {real:.4f}")
    return out


@pytest.mark.skipif(not shutil.which("kicad-cli"), reason="needs kicad-cli")
@pytest.mark.parametrize("seed", range(5))
def test_random_zones(seed: int, tmp_path: Path) -> None:
    """Nothing is said of zones just filled, and all of it when the rule is made stricter afterwards."""
    assert compare(seed, tmp_path) == []


def main(start: int, end: int) -> int:
    """Compare the boards of seeds start to end - 1, print what is wrong and return 1 if anything is."""
    bad = 0
    for seed in range(start, end):
        with tempfile.TemporaryDirectory() as folder:
            if wrong := compare(seed, Path(folder)):
                bad += 1
                print(f"{seed}:", *wrong, sep="\n    ")
    print(f"{bad} of {end - start} boards bad")
    return int(bool(bad))


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
