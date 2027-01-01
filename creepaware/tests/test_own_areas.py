"""Tests for own_areas.py / own_areas.c, the geometry without KiCad, and for areas.py, which chooses between the two.

Three ways to the same answers: figures worked out by hand, the C loops against their Python twins, and KiCad's library.
"""
from __future__ import annotations

import importlib.util
import inspect
import math
import os
import random
import shutil
import subprocess
import sys
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from creepaware._internal import BESIDE
from creepaware._internal import sigsearch as ss
from creepaware.tests.test_sigsearch import c_faults

MM = 10**6
needs_pyclipper = pytest.mark.skipif(importlib.util.find_spec("pyclipper") is None, reason="needs pyclipper")
PATHS = os.pathsep.join(filter(None, (str(BESIDE), os.environ.get("PYTHONPATH"))))   # for a Python started here
CC = next(filter(None, map(shutil.which, ss.COMPILERS)), None)
needs_c = pytest.mark.skipif(CC is None or os.name != "posix", reason="needs a C compiler")
Rng = random.Random   # noqa: S311 (test shapes)


def own() -> Any:
    """Return the module, where pyclipper is installed."""
    pytest.importorskip("pyclipper")
    from creepaware._internal import own_areas
    return own_areas


def star(rng: Rng, x: int, y: int, size: int) -> list[tuple[int, int]]:
    """Return an outline round a place that never crosses itself."""
    turns = sorted(rng.uniform(0, math.tau) for _ in range(rng.randint(5, 14)))
    if max(b - a for a, b in pairwise((*turns, turns[0] + math.tau))) >= 3:   # the place itself must lie inside
        return star(rng, x, y, size)
    return [(round(x + r * math.cos(t)), round(y + r * math.sin(t))) for t in turns
            for r in [rng.uniform(0.4, 1.0) * size]]


def pieces(rng: Rng) -> list[list[list[tuple[int, int]]]]:
    """Return some pieces, a few with a hole, that may overlap."""
    out = []
    for _ in range(rng.randint(1, 4)):
        x, y, size = rng.randrange(20 * MM), rng.randrange(20 * MM), rng.randrange(2 * MM, 8 * MM)
        out.append([star(rng, x, y, size), *([star(rng, x, y, size // 6)] if rng.random() < 0.5 else [])])
    return out


# ---------------------------------------------------------------- by hand

@needs_pyclipper
def test_distances_by_hand() -> None:
    """A square of 10 mm with a hole of 2 mm, and a small square in that hole."""
    o = own()
    square = o.piece_of([[(0, 0), (10 * MM, 0), (10 * MM, 10 * MM), (0, 10 * MM)],
                         [(4 * MM, 4 * MM), (6 * MM, 4 * MM), (6 * MM, 6 * MM), (4 * MM, 6 * MM)]])
    for x, y, far in ((1, 1, 0), (5, 5, 1), (4.5, 5, 0.5), (13, 14, 5), (-2, 5, 2), (10, 5, 0), (10, 10, 0), (4, 4, 0)):
        assert square.distance(x * MM, y * MM) == pytest.approx(far * MM)
        assert square.holds(x * MM, y * MM) is (far == 0)
        assert square.reaches(x * MM, y * MM, round(far * MM))
        assert far == 0 or not square.reaches(x * MM, y * MM, round(far * MM) - 1)
    assert square.size == 96 * MM**2
    assert square.outline_sizes() == [100 * MM**2]
    assert square.box == (0, 0, 10 * MM, 10 * MM)
    both = o.side_by_side([square, o.rectangle(round(4.8 * MM), round(4.8 * MM), round(5.2 * MM), round(5.2 * MM))])
    assert both.holds(5 * MM, 5 * MM)
    assert both.distance(round(4.4 * MM), 5 * MM) == pytest.approx(0.4 * MM)
    assert o.Area().distance(0, 0) == math.inf   # nothing is near nothing
    assert not o.Area()


@needs_pyclipper
def test_lines_by_hand() -> None:
    """A line comes upon an area by crossing, touching or lying in it, not by passing through a hole."""
    o = own()
    ring = o.rectangle(0, 0, 100, 100).less(o.rectangle(20, 20, 80, 80))
    for line, meets in (((-10, 50, 50, 50), True), ((30, 30, 70, 70), False), ((-5, -5, 0, 0), True),
                        ((5, 5, 10, 10), True), ((-10, 0, -1, 0), False), ((-10, 0, 200, 0), True),
                        ((101, 0, 101, 100), False), ((-10, 105, 105, -10), True), ((5, 5, 5, 5), True)):
        assert ring.crossed(*line) is meets, line


@needs_pyclipper
def test_new_areas_by_hand() -> None:
    """Joining, cutting, growing and shrinking squares give the sizes they must have."""
    o = own()
    a, b = o.rectangle(0, 0, 10 * MM, 10 * MM), o.rectangle(5 * MM, 0, 15 * MM, 10 * MM)
    assert a.joined(b).size == 150 * MM**2
    assert a.common(b).size == a.less(b).size == 50 * MM**2
    assert not a.less(a)
    assert o.side_by_side([a, b]).size == 200 * MM**2
    assert o.side_by_side([a, b]).merged().size == 150 * MM**2
    assert a.grown(MM, sharp=True).size == 144 * MM**2
    assert a.shrunk(MM).size == 64 * MM**2
    assert not a.shrunk(6 * MM)
    round_one = a.grown(MM).size / MM**2
    assert 140 + math.pi - 0.02 < round_one <= 140 + math.pi   # inside the true shape, by 2 um at most
    far = a.less(b)
    assert far.joined(o.Area()).size == far.size
    assert not o.Area().joined(o.Area())
    assert not o.Area().common(a)


@needs_pyclipper
def test_nothing_with_an_area_is_left_out() -> None:
    """Clipper refuses a line without area, which is no copper; an 8 whose halves cancel out is copper."""
    o = own()
    assert not o.polygon([(0, 0), (5 * MM, 5 * MM), (10 * MM, 10 * MM)]).merged()
    assert not o.polygon([(3, 3)]).grown(MM)
    eight = o.polygon([(0, 0), (4 * MM, 4 * MM), (4 * MM, 0), (0, 4 * MM)])
    assert eight.merged().size == pytest.approx(8 * MM**2)
    with pytest.raises(ValueError, match="kilometre"):   # Clipper would end the program without a word of why
        o.rectangle(0, 0, 2**62 + 2**61, 10).merged()


@needs_pyclipper
@pytest.mark.parametrize("seed", range(40))
def test_an_area_without_holes_covers_the_same(seed: int) -> None:
    """Cutting holes open changes neither the size nor what is inside."""
    o, rng = own(), Rng(seed)
    area = o.Area(pieces(rng)).merged().less(o.Area(pieces(rng)).shrunk(MM))
    area = area.less(o.side_by_side(o.rectangle(x, y, x + MM // 3, y + MM // 3)
                                    for x in range(0, 20 * MM, 2 * MM) for y in range(0, 20 * MM, 2 * MM)))
    whole = area.unbroken()
    assert all(len(rings) == 1 for rings in whole.parts)
    assert whole.size == pytest.approx(area.size, abs=1e-6 * MM**2 * 100)
    for _ in range(200):
        at = rng.randrange(-MM, 21 * MM), rng.randrange(-MM, 21 * MM)
        assert whole.holds(*at) == area.holds(*at) or min(
            o.Area([[ring]]).distance(*at) or math.inf for ring in area.rings) < 5 or _edge(area, at) < 5


def _edge(area: Any, at: tuple[int, int]) -> float:
    """Return how far a place is from the nearest edge, also from inside."""
    o = own()
    return min(math.sqrt(o._squared(bx - ax, by - ay, at[0] - ax, at[1] - ay))
               for ring in area.rings for (ax, ay), (bx, by) in pairwise((*ring, ring[0])))


def _length(area: Any) -> float:
    """Return how long its edges are together."""
    return sum(math.dist(a, b) for ring in area.rings for a, b in pairwise((*ring, ring[0])))


# ---------------------------------------------------------------- C and Python

def compare_twins(rounds: int, seed: int) -> None:
    """Ask both twins the same, at random places and at corners and edges, where rounding would show."""
    o, rng = own(), Rng(seed)
    assert o._library() is not None
    for _ in range(rounds):
        wide = rng.choice((1, 50))   # also as far out as the C code may go
        area = o.Area([[[(x * wide, y * wide) for x, y in ring] for ring in rings] for rings in pieces(rng)])
        corners = [at for ring in area.rings for at in ring]
        for _ in range(40):
            a, b = rng.choice(corners), rng.choice(corners)
            x, y = rng.choice((a, ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2), (a[0], b[1]),
                               (rng.randrange(-5 * MM, 25 * MM) * wide, rng.randrange(-5 * MM, 25 * MM) * wide)))
            assert area.distance(x, y) == o.away(area.parts, x, y)
            line = x, y, *rng.choice((b, (b[0], y), (rng.randrange(25 * MM), rng.randrange(25 * MM))))
            assert area.crossed(*line) == (o.away(area.parts, x, y) == 0 or o.crossed(area.parts, *line))


@needs_pyclipper
@needs_c
def test_c_and_python_give_the_same() -> None:
    """Not about the same: the last bit too."""
    compare_twins(150, seed=1)


@needs_pyclipper
def test_far_out_python_counts() -> None:
    """Past 1 m the C code's products could overflow, so it isn't asked."""
    o = own()
    far = o.rectangle(0, 0, 3 * o.FAR, 10)
    assert far._in_c(0, 0) is None
    assert far.distance(2 * o.FAR, 110) == 100
    assert o.rectangle(0, 0, 10, 10)._in_c(2 * o.FAR, 0) is None


@needs_c
def test_c_source_is_clean(tmp_path: Path) -> None:
    """No tool finds anything in it."""
    assert c_faults(Path(ss.__file__).with_name("own_areas.c"), tmp_path) == []


@needs_pyclipper
@needs_c
@pytest.mark.skipif(sys.platform != "linux", reason="preloads the sanitizer's library the Linux way")
def test_no_memory_errors_under_sanitizers(tmp_path: Path) -> None:
    """The comparison runs clean with memory fenced by AddressSanitizer and undefined behaviour trapped."""
    assert CC is not None
    asan = subprocess.run([CC, "-print-file-name=libasan.so"], capture_output=True, encoding="utf-8", check=True,
                          timeout=30).stdout.strip()
    if not Path(asan).is_absolute():
        pytest.skip("no AddressSanitizer library")
    env = os.environ | {"LD_PRELOAD": asan, "ASAN_OPTIONS": "detect_leaks=0", "PYTHONMALLOC": "malloc",
                        "PYTHONPATH": PATHS}
    done = subprocess.run([sys.executable, __file__, CC, str(tmp_path)], env=env, capture_output=True, encoding="utf-8",
                          errors="replace", timeout=600, check=False)
    assert done.returncode == 0, done.stderr[-3000:]
    assert done.stdout.strip() == "clean"


def _sanitized(cc: str, folder: Path) -> None:
    """Run the comparison on a sanitizer build, in a process with libasan preloaded (see the test above)."""
    o = own()
    path = ss.build(cc, folder, (*ss.CFLAGS, "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"),
                    source=o.SOURCE)
    lib = o.bind(path)
    o._library = lambda: lib
    compare_twins(40, seed=2)
    print("clean")


# ---------------------------------------------------------------- and KiCad's

def both_ways() -> tuple[Any, Any]:
    """Return the two modules, where both can be had."""
    pytest.importorskip("pcbnew")
    from creepaware._internal.kicad import shapes
    return shapes, own()


def members(what: Any) -> dict[str, Any]:
    """Return what a class or module offers: names, and the arguments of what can be called."""
    return {name: str(inspect.signature(value)) if callable(value) else type(value).__name__
            for name, value in vars(what).items()
            if not name.startswith("_") and name not in {"raw", "parts"}
            and (inspect.isclass(what) or inspect.isfunction(value))}


@needs_pyclipper
def test_both_offer_the_same() -> None:
    """What one has the other has, with the same arguments, so that either can be used."""
    from creepaware._internal.kicad import shapes  # loads without KiCad
    o = own()
    here, there = members(o.Area), members(shapes.Area)
    assert set(here) == set(there)
    assert {k: v for k, v in here.items() if "(" in v} == {k: v for k, v in there.items() if "(" in v}
    made = ("polygon", "rectangle", "piece_of", "side_by_side")
    assert [members(o)[name] for name in made] == [members(shapes)[name] for name in made]
    assert o.FINE == shapes.FINE
    assert o.rectangle(0, 0, 1, 1).parts == [[[(0, 0), (1, 0), (1, 1), (0, 1)]]]   # an attribute there


def same_area(a: Any, b: Any, by: float) -> None:
    """Fail unless the edges of KiCad's area and ours are nowhere further apart than by nm."""
    assert bool(a) == bool(b) or min(a.size, b.size) == 0
    for one, other in ((a, b), (b, a)):
        for ring in one.rings:
            for at in ring:
                assert _edge(other, at) <= by, (at, _edge(other, at))


@needs_pyclipper
@pytest.mark.parametrize("seed", range(60))
def test_kicad_gives_the_same(seed: int) -> None:
    """Random areas put together, grown, cut and measured by both: within rounding, and 2 um at round corners."""
    shapes, o = both_ways()
    rng = Rng(seed)
    first, second = pieces(rng), pieces(rng)
    k1, k2, o1, o2 = (m.side_by_side(map(m.piece_of, p)) for m in (shapes, o) for p in (first, second))
    by = rng.randrange(MM // 10, 2 * MM)
    ways: list[Callable[[Any, Any], Any]] = [
        lambda a, _b: a.merged(), lambda a, b: a.joined(b), lambda a, b: a.merged().common(b.merged()),
        lambda a, b: a.merged().less(b.merged()), lambda a, _b: a.merged().unbroken()]
    for make in ways:
        mine, kicads = make(o1, o2), make(k1, k2)
        same_area(kicads, mine, 5)
        assert mine.size == pytest.approx(kicads.size, abs=5 * _length(kicads))
    k, m = k1.merged(), o1.merged()
    for how in ("grown", "shrunk"):   # no corner for corner: where round edges cross, 2 um along them are many across
        mine, kicads = getattr(m, how)(by), getattr(k, how)(by)
        assert mine.size == pytest.approx(kicads.size, abs=(o.FINE + 4) * _length(kicads))
        for ring in mine.rings:
            for (ax, ay), (bx, by_) in pairwise((*ring, ring[0])):
                assert by - o.FINE - 4 <= _edge(m, ((ax + bx) // 2, (ay + by_) // 2)) <= by + 4
    assert m.box == pytest.approx(k.box, abs=1)
    for _ in range(100):
        x, y = rng.randrange(-5 * MM, 25 * MM), rng.randrange(-5 * MM, 25 * MM)
        assert m.distance(x, y) == pytest.approx(k.distance(x, y), abs=3)
        if _edge(m, (x, y)) > 5:
            assert m.holds(x, y) == k.holds(x, y)
            x2, y2 = rng.randrange(-5 * MM, 25 * MM), rng.randrange(-5 * MM, 25 * MM)
            assert m.crossed(x, y, x2, y2) == k.crossed(x, y, x2, y2) or min(
                _edge(m, (round(x + (x2 - x) * i / 9999), round(y + (y2 - y) * i / 9999))) for i in range(10000)) < 5000
    assert m.may_meet(o2, by) == k.may_meet(k2, by)


@needs_pyclipper
@pytest.mark.parametrize("seed", range(40))
def test_kicad_gives_the_same_pointed_corners(seed: int) -> None:
    """One piece at a time: where two touch in a point, either pair of edges may make the corner."""
    shapes, o = both_ways()
    rng = Rng(seed)
    line, by = star(rng, 0, 0, 5 * MM), rng.randrange(MM // 10, MM)
    for how in ("grown", "shrunk"):
        kicads, mine = (getattr(m.polygon(line), how)(by, sharp=True) for m in (shapes, o))
        same_area(kicads, mine, 100)


@needs_pyclipper
@pytest.mark.parametrize("error", [500, 2000, 5000])
def test_round_corners_keep_their_tolerance(error: int) -> None:
    """No edge lies further inside the true round shape than allowed: a gap would look larger than it is."""
    o = own()
    for by in range(MM // 10, 3 * MM, MM // 7):
        for turn in range(0, 90, 7):
            c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
            line = [(round(5 * MM * (x * c - y * s)), round(5 * MM * (x * s + y * c)))
                    for x, y in ((-1, -1), (1, -0.8), (1.3, 0.2), (0.4, 1))]
            rings = o.polygon(line).grown(by, error).parts
            true = o.polygon(line)
            for (ax, ay), (bx, by_) in pairwise((*rings[0][0], rings[0][0][0])):
                assert by - error - 3 <= true.distance((ax + bx) / 2, (ay + by_) / 2) <= by + 3


@needs_pyclipper
@pytest.mark.parametrize("height", [4.0, 1.0, 0.5, 0.3, 0.15])
def test_pointed_corners_reach_as_far_as_kicads(height: float) -> None:
    """A narrow point sticks out far when grown, and one still narrower is cut off: as far as KiCad does, not less."""
    shapes, o = both_ways()
    tip = [(0, 0), (4 * MM, round(height * MM / 2)), (0, round(height * MM))]
    boxes = [m.polygon(tip).grown(MM // 10, sharp=True).box for m in (shapes, o)]
    assert boxes[1] == pytest.approx(boxes[0], abs=2)


# ---------------------------------------------------------------- which one is used

def ask(choice: str | None, code: str) -> subprocess.CompletedProcess[str]:
    """Run Python code with the choice made in the environment."""
    env = {k: v for k, v in os.environ.items() if k != "CREEPAWARE_GEOMETRY"} | {"PYTHONPATH": PATHS}
    if choice is not None:
        env["CREEPAWARE_GEOMETRY"] = choice
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, encoding="utf-8", check=False)


@pytest.mark.parametrize("choice", [None, "", "kicad"])
def test_nobody_needs_pyclipper(choice: str | None) -> None:
    """Without a word about it KiCad's geometry is used, and pyclipper isn't even looked for."""
    done = ask(choice, "import sys; sys.modules['pyclipper'] = None\n"
                       "from creepaware._internal import areas; from creepaware._internal.kicad import board, shapes\n"
                       "import creepaware.api, creepaware._internal.check_board, creepaware._internal.pour_board\n"
                       "assert areas.Area is shapes.Area and areas.note() == ''\n"
                       "assert 'creepaware._internal.own_areas' not in sys.modules")
    assert (done.returncode, done.stderr) == (0, "")


@pytest.mark.parametrize(("choice", "says"), [("pyclipper", "sudo apt install python3-pyclipper"),
                                              ("Shapely", "it can be kicad or pyclipper")])
def test_a_library_that_is_missing_stops_the_run(choice: str, says: str) -> None:
    """Asked for a library that isn't there, a command says what to do; it never takes the other one instead."""
    done = ask(choice, "import sys; sys.modules['pyclipper'] = None\n"
                       "from creepaware.__main__ import main; sys.exit(main(['check', 'board.kicad_pcb']))")
    assert done.returncode == 2
    assert says in done.stderr
    assert "Traceback" not in done.stderr


@needs_pyclipper
def test_the_trial_is_named() -> None:
    """A run with the other library says so."""
    done = ask("pyclipper", "from creepaware.__main__ import main; main(['rules', '--help'])")
    assert "geometry by pyclipper, on trial" in done.stderr
    assert done.returncode == 0


if __name__ == "__main__":
    _sanitized(sys.argv[1], Path(sys.argv[2]))
