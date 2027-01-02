"""Tests for sigsearch.c / sigsearch.py: the C loops against their Python twins, bad input, linters, sanitizers."""

import concurrent.futures
import math
import os
import random
import shutil
import subprocess
import sys
from array import array
from collections.abc import Iterator
from pathlib import Path

import pytest

from creepaware._internal import BESIDE, explain
from creepaware._internal import sigsearch as ss
from creepaware._internal import slots as sl
from creepaware._internal.board_model import LAYERS, Board, Obstacle
from creepaware._internal.geometry import Capsule, Circle, Polygon, Shape
from creepaware._internal.router_settings import DEFAULTS, Settings, cost_tables
from creepaware._internal.sigroute import Router
from creepaware.tests.test_sigroute import BOTH, TOP, FlatRules, board, pad

CC = next(filter(None, map(shutil.which, ss.COMPILERS)), None)
TIDY = ss.SOURCE.parents[1] / ".clang-tidy"
WARNINGS = ("-Wall", "-Wextra", "-Wpedantic", "-Wconversion", "-Wshadow", "-Wdouble-promotion", "-Wstrict-prototypes",
            "-Wmissing-prototypes", "-Wcast-qual", "-Wvla", "-Werror")
needs_c = pytest.mark.skipif(ss.load()[0] is None, reason=f"no C search: {ss.load()[1]}")


@pytest.fixture
def fresh_load() -> Iterator[None]:
    """Let load() decide anew in the test, and again after it."""
    ss.load.cache_clear()
    yield
    ss.load.cache_clear()


def random_router(rng: random.Random, settings: Settings = DEFAULTS) -> Router:
    """Return a router on a small board with random pads and walls, random routes counted and random history."""
    size = rng.uniform(4.0, 9.0)

    def at() -> float:
        return round(rng.uniform(0.7, size - 0.7), 2)

    pads = [pad(net, at(), at(), *rng.choice([(TOP, False), (BOTH, True)])) for net in "AAABB"]
    walls = [Obstacle(rng.choice("BC"), rng.choice([TOP, frozenset({1}), BOTH]),
                      Capsule(at(), at(), at(), at(), 0.1), "track") for _ in range(rng.randint(0, 6))]
    b = board(pads, walls, size)
    b.rim = [Capsule(0, 0, size, 0, 0), Capsule(size, 0, size, size, 0)]   # counts where settings.edge_room is set
    router = Router(b, FlatRules(), settings)
    prof = router.profile("A")
    for counts in (*prof.occ, prof.vocc):
        for _ in range(rng.randint(0, 12)):   # stretches other routes keep to themselves
            start = rng.randrange(router.grid.n)
            for i in range(start, min(router.grid.n, start + rng.randint(1, 40))):
                counts[i] += 1
    prof.hist = [array("f", (rng.choice((0.0, 0.0, 0.3, 0.9)) for _ in range(router.grid.n))) for _ in LAYERS]
    prof.vhist = array("f", (rng.choice((0.0, 0.3)) for _ in range(router.grid.n)))
    return router


def compare_searches(rounds: int, seed: int, settings: Settings = DEFAULTS) -> int:
    """Search random boards with both versions in every mode; return how many paths were found (all equal)."""
    rng, found = random.Random(seed), 0  # noqa: S311
    for _ in range(rounds):
        router = random_router(rng, settings)
        fast = router.fast
        assert fast is not None
        for soft, pres in ((False, None), (True, None), (False, 0.5), (False, 7.3)):
            for target in (1, 2):
                sources = {layer: set(cells) for layer, cells in router.pad_cells(0, "A").items() if cells}
                router.close.fast = fast
                quick = router.search("A", sources, target, soft, pres)
                router.close.fast = None
                assert quick == router.search("A", sources, target, soft, pres)
                found += quick is not None
    return found


def compare_covers(rounds: int, seed: int) -> None:
    """Check the cells of random capsules, some partly or wholly off the grid, against Grid.cells_within."""
    rng = random.Random(seed)  # noqa: S311
    routers = [Router(Board(area, [], []), FlatRules(), Settings(cell=cell)) for area, cell in (
        ((0.0, 0.0, 10.0, 10.0), 0.2), ((-1.3, 2.7, 9.1, 8.0), 0.25), ((0.0, 5.0, 10.0, 5.1), 0.2))]   # the last: a row
    for _ in range(rounds):
        router = rng.choice(routers)
        assert router.fast is not None
        caps = []
        for _ in range(rng.randint(0, 4)):
            x1, y1, x2, y2 = (round(rng.uniform(-3, 13), 1) for _ in range(4))   # 0.1 mm: many centres on the limit
            line = rng.choice([(x1, y1, x2, y2), (x1, y1, x2, y1), (x1, y1, x1, y2), (x1, y1, x1, y1)])
            caps.append((*line, rng.choice([0.0, 0.1, 0.5, rng.uniform(0, 3)])))
        want = set().union(*(router.grid.cells_within(Capsule(*c[:4], 0.0), c[4]) for c in caps))
        got = router.fast.cover(array("d", [v for c in caps for v in c]))
        assert len(got) == len(set(got))
        assert set(got) == want


def random_slots(rng: random.Random) -> sl.Slots:
    """Return a few cut-outs in 12 x 12 mm: long ones, turned ones, L-shapes and polygons, some overlapping."""
    shapes = []
    for _ in range(rng.randint(1, 5)):
        x, y, w, h = rng.randint(1, 10), rng.randint(1, 10), rng.choice((0.6, 1, 4)), rng.choice((0.6, 1, 5))
        turn = rng.choice((0.0, 0.0, rng.uniform(0, math.tau)))
        corners = rng.choice([[(0, 0), (w, 0), (w, h), (0, h)], [(0, 0), (w, 0), (w, 1), (0.5, 1), (0.5, h), (0, h)],
                              [(w / 2 + w * math.cos(k * 0.7), h / 2 + w * math.sin(k * 0.7)) for k in range(9)]])
        shapes.append([(x + a * math.cos(turn) - b * math.sin(turn), y + a * math.sin(turn) + b * math.cos(turn))
                       for a, b in corners])
    return sl.Slots(shapes)


def compare_ways(rounds: int, seed: int) -> int:
    """Check the cells kept free beside random slots, C against Python; return how many a slot decided."""
    rng, decided = random.Random(seed), 0  # noqa: S311
    for _ in range(rounds):
        b = board([], [], 12.0)
        b.slots = random_slots(rng)
        router = Router(b, FlatRules(), Settings(cell=rng.choice((0.2, 0.25, 0.5))))
        fast = router.fast
        assert fast is not None
        x, y = rng.randint(0, 24) / 2, rng.randint(0, 24) / 2   # often on a corner, or in line with one
        shapes: list[Shape] = [
            Circle(x, y, 0.4), Capsule(x, y, x + rng.randint(-3, 3), y + rng.randint(-3, 3), 0.2),
            Polygon(((x, y), (x + 2, y), (x + 2, y + 1), (x, y + 1)))]
        shape = rng.choice(shapes)
        keep = rng.uniform(1.0, 6.0), rng.choice((0.0, 0.5))
        quick = router.close.past_slots(shape, keep)
        assert not any(fast._marks[:])   # left as found: the next call relies on it
        router.close.fast = None
        router.close._measured.clear()
        slow = router.close.past_slots(shape, keep)
        assert (quick is None) == (slow is None)
        if quick is not None and slow is not None:
            assert len(quick) == len(set(quick))
            assert set(quick) == set(slow)
            decided += set(quick) != set(router.grid.cells_within(shape, keep[0]))
    return decided


@needs_c
def test_same_cells_beside_slots_as_python() -> None:
    """The C code goes round slots just as slots.py does, on many random ones."""
    assert compare_ways(400, seed=6) > 100


@needs_c
def test_same_prices_as_python() -> None:
    """Prices rise to the same floats; a cell off the grid raises before any changes."""
    dll, rng = ss.load()[0], random.Random(8)  # noqa: S311
    assert dll is not None
    s = ss.Searcher(dll, ss.Area(0.0, 0.0, 1.0, 10, 10), cost_tables(Settings(cell=1.0)), 50)
    quick = array("f", (rng.choice((0.0, 0.1, 0.3, math.inf)) for _ in range(100)))
    slow = quick[:]
    for _ in range(50):
        cells, price = array("I", (rng.randrange(100) for _ in range(30))), rng.choice((0.1, 0.3, rng.random()))
        s.raise_(quick, cells, price)
        explain._raise(slow, cells, price)
        assert quick == slow
    with pytest.raises(ValueError, match="outside"):
        s.raise_(quick, array("I", [3, 100]), 9.0)
    assert quick == slow


@needs_c
def test_same_paths_as_python() -> None:
    """Both searches return the same path, cell for cell, on random boards in every mode."""
    assert compare_searches(60, seed=1) > 100
    assert compare_searches(30, 2, Settings(edge_room=1.0)) > 50   # a price beside the board's edge


@needs_c
def test_same_cells_as_python() -> None:
    """Both versions list the same cells around random tracks and vias."""
    compare_covers(600, seed=2)


@needs_c
def test_same_marks_around_fixed_copper() -> None:
    """Building a profile in C blocks the same cells for the same nets as in Python, polygons included."""
    rng = random.Random(9)  # noqa: S311
    ell = Polygon(((2, 2), (8, 2), (8, 4), (4, 4), (4, 8), (2, 8)))
    for _ in range(10):
        pads = [pad(net, rng.uniform(1, 11), rng.uniform(1, 11), BOTH, tht=True) for net in "ABC"]
        fixed = [Obstacle("C", TOP, ell, "pad"), Obstacle("", BOTH, Capsule(0, 0, 12, 0, 0), "edge")]
        router = Router(board(pads, fixed, 12.0), FlatRules())
        assert router.fast is not None
        quick = router.profile("A")
        router.close.fast, router.profiles, router.close._fixed = None, {}, {}
        slow = router.profile("A")
        assert (quick.fixed, quick.vfixed) == (slow.fixed, slow.vfixed)


@needs_c
def test_own_route_blocks_only_in_negotiation() -> None:
    """A net searches through its own committed route, in both versions, and its counts are put back."""
    router = Router(board([pad("A", 2, 5), pad("A", 8, 5), pad("A", 5, 2)], size=10.0), FlatRules())
    fast = router.fast
    assert fast is not None
    router.commit(router.route_net("A")[0])
    tree = {layer: set(cells) for layer, cells in router.pad_cells(0, "A").items()}
    prof = router.profile("A")
    prof.occ[0][router.grid.nearest(5, 5)] += 1   # another route's, on the way
    before = [array("H", counts) for counts in (*prof.occ, prof.vocc)]
    for soft in (False, True):
        router.close.fast = fast
        quick = router.search("A", tree, 1, soft)
        assert quick is not None
        router.close.fast = None
        assert quick == router.search("A", tree, 1, soft)
    assert [*prof.occ, prof.vocc] == before


@needs_c
def test_no_memory_falls_back_to_python(monkeypatch: pytest.MonkeyPatch) -> None:
    """A router whose C buffers can't be had, or whose grid is too big for them, uses the Python loops."""
    def nothing(size: int) -> None:
        raise OSError(12, f"no room for {size}")

    log: list[str] = []
    monkeypatch.setattr(ss, "_scratch", nothing)
    assert Router(board([pad("A", 5, 5)]), FlatRules(), log=log.append).fast is None
    assert "no room" in log[0]
    dll = ss.load()[0]
    assert dll is not None
    with pytest.raises(ValueError, match="too many for the C search"):
        ss.Searcher(dll, ss.Area(0.0, 0.0, 0.2, 2**20, 2**12), cost_tables(Settings(cell=0.2)), 10)


@needs_c
def test_struct_change_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A library whose structs differ from this module's is not used."""
    assert CC is not None
    monkeypatch.setattr(ss, "ENTRY_BYTES", 32)
    with pytest.raises(OSError, match="structs differ"):
        ss.bind(ss.build(CC))


@needs_c
def test_whole_routing_is_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    """Negotiation with rip-up ends in the same copper with and without the C code."""
    rng = random.Random(5)  # noqa: S311
    spots = [(x + 0.5, y + 0.5) for x in range(1, 12, 2) for y in range(1, 12, 2)]
    pads = [pad(net, *spot, TOP) for net, spot in zip("AABBCCDDEEFF", rng.sample(spots, 12), strict=True)]
    fast = Router(board(pads, size=13.0), FlatRules())
    monkeypatch.setattr(ss, "load", lambda: (None, "test"))
    slow = Router(board(pads, size=13.0), FlatRules())
    assert fast.fast is not None
    assert slow.fast is None
    a, b = (r.negotiate("ABCDEF") for r in (fast, slow))
    assert {n: (r.tracks, r.vias, r.open) for n, r in a.items()} == {n: (r.tracks, r.vias, r.open)
                                                                     for n, r in b.items()}


@needs_c
def test_search_stops_at_the_limit() -> None:
    """A search gives up after max_expand states, as the Python one does."""
    dll = ss.load()[0]
    assert dll is not None
    n, zero = 100, array("H", bytes(200))
    cells = ss.Cells([zero, zero], zero, [zero, zero], zero)
    area = ss.Area(0.0, 0.0, 1.0, n, 1)
    # a straight line of 100 cells: 99 expansions reach the goal, and there must be one left to take it
    costs = cost_tables(Settings(cell=1.0))
    assert ss.Searcher(dll, area, costs, 99).run(cells, 1, ([0], [99]), []) is None
    assert ss.Searcher(dll, area, costs, 100).run(cells, 1, ([0], [99]), []) == list(range(n))


@needs_c
@pytest.mark.parametrize("limit", [1, 40, 200])
def test_same_paths_when_searches_are_cut_short(limit: int) -> None:
    """Both versions give up at the same state."""
    compare_searches(12, limit, Settings(max_expand=limit))


@needs_c
def test_same_paths_with_other_settings() -> None:
    """Every cost reaches both versions: far from the defaults they still agree."""
    assert compare_searches(20, 5, Settings(cell=0.25, layer_cost=(1.7, 0.6), turn_cost=1.1, via_cost=0.9,
                                            soft_cost=3.0))


@needs_c
def test_bad_input_is_refused() -> None:
    """Indices off the grid and arrays of the wrong type or length raise instead of touching other memory."""
    dll = ss.load()[0]
    assert dll is not None
    zero, short, floats = array("H", bytes(200)), array("H", bytes(198)), array("f", bytes(400))
    s = ss.Searcher(dll, ss.Area(0.0, 0.0, 1.0, 10, 10), cost_tables(Settings(cell=1.0)), 50)
    good = ss.Cells([zero, zero], zero, [zero, zero], zero)
    for ends, tht in ((([-1], [5]), []), (([200], [5]), []), (([0], [200]), []), (([0], [5]), [100])):
        with pytest.raises(RuntimeError, match="error -1"):
            s.run(good, 1, ends, tht)
    with pytest.raises(ValueError, match="expected 'H' of 100"):
        s.run(ss.Cells([zero, short], zero, [zero, zero], zero), 1, ([0], [5]), [])
    with pytest.raises(ValueError, match="expected 'f' of 100"):
        s.run(ss.Cells([zero, zero], zero, [zero, zero], zero, [floats, floats], floats[:9]), 1, ([0], [5]), [],
              pres=1.0)
    with pytest.raises(ValueError, match="needs the congestion history"):
        s.run(good, 1, ([0], [5]), [], pres=1.0)
    for cells, step in ([3, 100], 1), ([3], -1), ([3], 65536):   # off the grid; below 0; over 65535
        with pytest.raises(ValueError, match="outside"):
            s.count(zero, array("I", cells), step)
    ones = array("H", [1] * 100)
    with pytest.raises(ValueError, match="outside"):    # a cell listed twice would go below 0: nothing changes
        s.count(ones, array("I", [4, 3, 3]), -1)
    assert set(ones) == {1}
    with pytest.raises(ValueError, match="outside"):
        s.mark(zero, array("I", [3, 100]), 7)
    assert not any(zero)
    for name in ("path_cap", "queue_cap"):   # the C code's own check: this module never sends one below 0
        value = getattr(s.args, name)
        setattr(s.args, name, -1)
        with pytest.raises(RuntimeError, match="error -1"):
            s.run(good, 1, ([0], [5]), [])
        setattr(s.args, name, value)
    with pytest.raises(ValueError, match="five for each"):
        s.cover(array("d", [1.0, 2.0]))
    ways, none = random_slots(random.Random(1)).start([(1.0, 1.0, 2.0, 2.0)], 5.0), array("I")  # noqa: S311
    for lists in ((array("I", [100]), none, none), (none, array("I", [100]), none), (none, none, array("I", [100]))):
        with pytest.raises(RuntimeError, match="error -1"):
            s.beside(ways, ways.shadows(), 3.0, lists)
    assert not any(s._marks[:])
    nan, inf = float("nan"), float("inf")   # no answer is right here, but none may leave the grid
    assert all(c < 100 for c in s.cover(array("d", [nan, 1, 2, 3, 1, 5, 5, 5, 5, inf, -inf, 1, inf, 2, 1e300])))


@needs_c
def test_nodes_are_renewed_when_generations_run_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scratch nodes start afresh before the generation counter would overflow."""
    monkeypatch.setattr(ss, "GENERATIONS", 3)
    dll = ss.load()[0]
    assert dll is not None
    zero = array("H", bytes(200))
    s = ss.Searcher(dll, ss.Area(0.0, 0.0, 1.0, 10, 10), cost_tables(Settings(cell=1.0)), 500)
    cells = ss.Cells([zero, zero], zero, [zero, zero], zero)
    assert [s.run(cells, 1, ([0], [3]), []) for _ in range(5)] == [[0, 1, 2, 3]] * 5
    assert s.args.generation < 3


@pytest.mark.usefixtures("fresh_load")
def test_falls_back_to_python(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Switched off, without a compiler or with a broken one, load() says why and the router still routes."""
    monkeypatch.setenv("SIGROUTE_C", "0")
    assert ss.load() == (None, "switched off by SIGROUTE_C=0")
    log: list[str] = []
    router = Router(board([pad("A", 5, 5), pad("A", 15, 5)]), FlatRules(), log=log.append)
    assert not router.route_net("A")[0].open
    assert log[0] == "path search in Python (switched off by SIGROUTE_C=0)"
    monkeypatch.delenv("SIGROUTE_C")
    ss.load.cache_clear()
    monkeypatch.setenv("PATH", str(tmp_path))
    assert ss.load() == (None, "no C compiler")
    if os.name == "posix":
        ss.load.cache_clear()
        fake = tmp_path / "cc"
        fake.write_text('#!/bin/sh\n[ "$1" = --version ] && exit 0\necho no luck >&2\nexit 1\n', encoding="utf-8")
        fake.chmod(0o755)
        monkeypatch.setattr(ss, "BUILD_DIR", tmp_path / "native")
        dll, why = ss.load()
        assert dll is None
        assert why.endswith("failed: no luck")


@needs_c
def test_build_is_reused_and_follows_the_flags(tmp_path: Path) -> None:
    """The same source and flags give the same file, not built twice; other flags another; nothing else is left."""
    assert CC is not None
    first = ss.build(CC, tmp_path)
    stamp = first.stat().st_mtime_ns
    assert ss.build(CC, tmp_path) == first
    assert first.stat().st_mtime_ns == stamp
    other = ss.build(CC, tmp_path, (*ss.CFLAGS, "-DOTHER"))
    assert {p.name for p in tmp_path.iterdir()} == {first.name, other.name}


def c_faults(source: Path, folder: Path) -> list[str]:
    """Return what the compiler's strict warnings, and cppcheck and clang-tidy where installed, say of a C file."""
    assert CC is not None
    runs = [[CC, *ss.CFLAGS, *WARNINGS, "-o", str(folder / "x.so"), str(source), "-lm"]]
    if cppcheck := shutil.which("cppcheck"):
        runs.append([cppcheck, "--std=c11", "--enable=all", "--check-level=exhaustive", "--error-exitcode=1", "--quiet",
                     "--suppress=missingIncludeSystem", "--suppress=checkersReport", "--suppress=unusedFunction",
                     str(source)])
    if tidy := shutil.which("clang-tidy"):
        runs.append([tidy, "--quiet", f"--config-file={TIDY}", str(source), "--", "-std=c17"])

    def said(cmd: list[str]) -> str:
        done = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=300, check=False)
        return f"{cmd[0]}:\n{done.stdout}{done.stderr}" if done.returncode else ""

    with concurrent.futures.ThreadPoolExecutor() as pool:
        return [text for text in pool.map(said, runs) if text]


@needs_c
def test_c_source_is_clean(tmp_path: Path) -> None:
    """No tool finds anything in the router's C loops."""
    assert c_faults(ss.SOURCE, tmp_path) == []


@needs_c
@pytest.mark.skipif(sys.platform != "linux", reason="preloads the sanitizer's library the Linux way")
def test_no_memory_errors_under_sanitizers(tmp_path: Path) -> None:
    """The comparisons run clean with every buffer fenced by AddressSanitizer, and with undefined behaviour trapped."""
    assert CC is not None
    asan = subprocess.run([CC, "-print-file-name=libasan.so"], capture_output=True, encoding="utf-8", check=True,
                          timeout=30).stdout.strip()
    if not Path(asan).is_absolute():
        pytest.skip("no AddressSanitizer library")
    env = os.environ | {"LD_PRELOAD": asan, "ASAN_OPTIONS": "detect_leaks=0", "PYTHONMALLOC": "malloc",
                        "PYTHONPATH": str(BESIDE)}   # no conftest.py there to put scripts/ on the path
    done = subprocess.run([sys.executable, __file__, CC, str(tmp_path)], env=env, capture_output=True, encoding="utf-8",
                          errors="replace", timeout=600, check=False)
    assert done.returncode == 0, done.stderr[-3000:]
    assert done.stdout.strip() == "clean"


def _sanitized(cc: str, folder: Path) -> None:
    """Run the comparisons on a sanitizer build, in a process with libasan preloaded (see the test above)."""
    lib = ss.build(cc, folder, (*ss.CFLAGS, "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"))
    dll = ss.bind(lib)
    ss.load = lambda: (dll, "sanitized")   # type: ignore[assignment]
    # bytearrays come from malloc, so AddressSanitizer fences them; it can't see the end of an mmap
    ss._scratch = bytearray   # type: ignore[assignment]
    compare_searches(12, seed=3)
    compare_covers(100, seed=4)
    compare_ways(60, seed=7)
    test_same_prices_as_python()
    test_bad_input_is_refused()
    test_same_marks_around_fixed_copper()
    test_search_stops_at_the_limit()
    print("clean")


if __name__ == "__main__":
    _sanitized(sys.argv[1], Path(sys.argv[2]))


@needs_c
def test_a_library_others_could_have_written_is_built_again(tmp_path: Path) -> None:
    """Loading a library runs it, so one that others may write, or a link to one, is replaced by our own."""
    assert CC is not None
    lib = ss.build(CC, tmp_path)
    assert ss.trusted(lib)
    lib.chmod(0o775)
    assert not ss.trusted(lib)
    assert ss.trusted(ss.build(CC, tmp_path))
    other = tmp_path / "other.so"
    lib.rename(other)
    lib.symlink_to(other)
    assert not ss.trusted(lib)
    assert ss.trusted(ss.build(CC, tmp_path))
    assert not lib.is_symlink()
    assert not ss.trusted(tmp_path / "none.so")
