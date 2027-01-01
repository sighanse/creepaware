"""Compile and call sigsearch.c, the signal router's hot loops in C (path search and cell lists).

load() returns the compiled library, or None with the reason when this machine can't have it (no C compiler, not
a POSIX system, SIGROUTE_C=0); the router then runs its own Python loops, which give the same routes. Standard
library only (ctypes); like the router it knows nothing of the project.

The library is built on first use into out/native/ beside this folder, under a name that hashes the source, the
flags and the compiler, so a change of any of them builds a new one and an old one is never picked up by mistake.
It is written under a temporary name and moved into place, so two routers starting together can't load half a file.

All memory belongs to Python: the C code allocates nothing. Its arguments are checked here where only Python can
(array types and lengths) and there for the rest (index ranges, room in the queue).
"""
from __future__ import annotations

import contextlib
import ctypes
import functools
import hashlib
import mmap
import os
import platform
import shutil
import stat
import subprocess
import tempfile
from array import array
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from creepaware._internal import BESIDE
from creepaware._internal.geometry import Box
from creepaware._internal.slots import BLOCK, GRAZE, ON_SIDE, Ways

SOURCE = Path(__file__).with_suffix(".c")
BUILD_DIR = BESIDE / "out" / "native"
# -ffp-contract=off: a fused multiply-add rounds once instead of twice and would pick other paths than Python.
# No -O3 or -march=native: measured, neither gains anything here. The warnings are test_sigsearch.py's business.
CFLAGS = ("-std=c17", "-O2", "-ffp-contract=off", "-fPIC", "-shared")
COMPILERS = ("cc", "gcc", "clang")
BUILD_TIMEOUT_S = 120
LAYERS, DIRS = 2, 8
NODE_BYTES, ENTRY_BYTES, CAPSULE_BYTES = 16, 24, 40   # sig_node, sig_entry, sig_capsule
INT32_MAX = 2**31 - 1
GENERATIONS = 1 << 30                     # searches one set of nodes serves before it is replaced by a zeroed one


class _Args(ctypes.Structure):
    """The struct sig_search of sigsearch.c, field for field."""

    _fields_ = (
        ("fixed", ctypes.c_void_p * LAYERS), ("occ", ctypes.c_void_p * LAYERS),
        ("vfixed", ctypes.c_void_p), ("vocc", ctypes.c_void_p),
        ("hist", ctypes.c_void_p * LAYERS), ("vhist", ctypes.c_void_p), ("dear", ctypes.c_void_p),
        ("starts", ctypes.c_void_p), ("goals", ctypes.c_void_p), ("tht", ctypes.c_void_p),
        ("nodes", ctypes.c_void_p), ("pool", ctypes.c_void_p), ("heap", ctypes.c_void_p), ("path", ctypes.c_void_p),
        ("step", ctypes.c_double * DIRS * LAYERS), ("turn", ctypes.c_double * DIRS),
        ("via", ctypes.c_double), ("soft", ctypes.c_double), ("pres", ctypes.c_double), ("hcell", ctypes.c_double),
        ("nx", ctypes.c_int32), ("ny", ctypes.c_int32),
        ("n_starts", ctypes.c_int32), ("n_goals", ctypes.c_int32), ("n_tht", ctypes.c_int32),
        ("queue_cap", ctypes.c_int32), ("path_cap", ctypes.c_int32), ("max_expand", ctypes.c_int32),
        ("generation", ctypes.c_uint32), ("net", ctypes.c_uint16), ("negotiated", ctypes.c_uint16),
    )


class _Grid(ctypes.Structure):
    """The struct sig_grid of sigsearch.c."""

    _fields_ = (("x0", ctypes.c_double), ("y0", ctypes.c_double), ("cell", ctypes.c_double),
                ("nx", ctypes.c_int32), ("ny", ctypes.c_int32))


class _Ways(ctypes.Structure):
    """The struct sig_ways of sigsearch.c."""

    _fields_ = (*((name, ctypes.c_void_p) for name in ("corners", "boxes", "first", "core", "bends", "shadows")),
                *((name, ctypes.c_double) for name in ("reach", "block", "on_side", "graze")),
                *((name, ctypes.c_int32) for name in ("n_slots", "n_core", "n_bends", "n_shadows")))


def _layout() -> list[int]:
    """Return the sizes and offsets this module relies on, in the order of sig_layout in sigsearch.c."""
    return [NODE_BYTES, ENTRY_BYTES, ctypes.sizeof(_Grid), CAPSULE_BYTES, ctypes.sizeof(_Args),
            *(getattr(_Args, name).offset for name, _ in _Args._fields_),
            ctypes.sizeof(_Ways), _Ways.reach.offset, _Ways.n_slots.offset, _Ways.n_shadows.offset]


def build(cc: str, folder: Path = BUILD_DIR, flags: Sequence[str] = CFLAGS, source: Path = SOURCE) -> Path:
    """Return the library compiled from source with cc, building it unless folder already has it."""
    version = subprocess.run([cc, "--version"], capture_output=True, encoding="utf-8", errors="replace",
                             timeout=BUILD_TIMEOUT_S, check=True).stdout
    parts = (source.read_bytes(), "\0".join(flags).encode(), version.encode(), platform.machine().encode())
    key = hashlib.sha256(b"\0".join(parts)).hexdigest()[:32]
    lib = folder / f"{source.stem}-{key}.so"
    if not trusted(lib):
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            new = Path(tmp) / lib.name
            subprocess.run([cc, *flags, "-o", str(new), str(source), "-lm"], capture_output=True, encoding="utf-8",
                           errors="replace", timeout=BUILD_TIMEOUT_S, check=True)
            new.chmod(0o700)
            new.replace(lib)
    return lib


def trusted(lib: Path) -> bool:
    """Return True if a library built earlier is there and only this user can have put it: loading it runs it."""
    try:
        found = lib.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(found.st_mode) and found.st_uid == os.geteuid() and not found.st_mode & 0o022


def bind(lib: Path) -> ctypes.CDLL:
    """Return the library at lib with its functions typed; raise OSError if its structs aren't laid out as here."""
    dll = ctypes.CDLL(str(lib))
    dll.sig_search_run.argtypes, dll.sig_search_run.restype = [ctypes.POINTER(_Args)], ctypes.c_int32
    dll.sig_count.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int32]
    dll.sig_count.restype = ctypes.c_int32
    dll.sig_mark.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint16]
    dll.sig_mark.restype = ctypes.c_int32
    dll.sig_cover.argtypes = [ctypes.POINTER(_Grid), ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                              ctypes.c_void_p]
    dll.sig_cover.restype = ctypes.c_int32
    dll.sig_raise.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_double]
    dll.sig_raise.restype = ctypes.c_int32
    dll.sig_beside.argtypes = [ctypes.POINTER(_Grid), ctypes.POINTER(_Ways), *[ctypes.c_void_p] * 4]
    dll.sig_beside.restype = ctypes.c_int32
    want = _layout()
    if list((ctypes.c_size_t * len(want)).in_dll(dll, "sig_layout")) != want:
        raise OSError(f"{lib.name}: its structs differ from those in sigsearch.py")
    return dll


def compiled(source: Path) -> tuple[Path | None, str]:
    """Return the library built from a C source and its name, or None and why there is none on this machine."""
    if os.environ.get("SIGROUTE_C") == "0":
        return None, "switched off by SIGROUTE_C=0"
    if os.name != "posix":
        return None, "only built on Linux and macOS"
    cc = next(filter(None, map(shutil.which, COMPILERS)), None)
    if cc is None:
        return None, "no C compiler"
    try:
        lib = build(cc, BUILD_DIR, source=source)
        return lib, lib.name
    except subprocess.CalledProcessError as e:
        return None, f"{cc} failed: {str(e.stderr).strip()[:300]}"
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)


@functools.cache
def load() -> tuple[ctypes.CDLL | None, str]:
    """Return the library and what it is, or None and why there is none (asked once per process)."""
    lib, what = compiled(SOURCE)
    try:
        return (bind(lib) if lib else None), what
    except OSError as e:
        return None, str(e)


@dataclass(frozen=True)
class Costs:
    """The router's cost tables: step[layer][direction], turn[change of direction], per via, per cell of estimate."""

    step: Sequence[Sequence[float]]
    turn: Sequence[float]
    via: float
    hcell: float


@dataclass(frozen=True)
class Cells:
    """The arrays of one grid.Profile, one item per cell; hist and vhist are empty outside negotiation.

    dear: what a track costs more in a cell, on either layer.
    """

    fixed: Sequence[array[int]]
    vfixed: array[int]
    occ: Sequence[array[int]]
    vocc: array[int]
    hist: Sequence[array[float]] = ()
    vhist: array[float] | None = None
    dear: array[float] | None = None


def _scratch(size: int) -> mmap.mmap:
    """Return size zeroed bytes that take real memory only where they are used."""
    buf = mmap.mmap(-1, size, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    if hasattr(mmap, "MADV_HUGEPAGE"):   # Linux: fewer address look-ups, a tenth off the search time
        with contextlib.suppress(OSError):   # a kernel built without huge pages
            buf.madvise(mmap.MADV_HUGEPAGE)
    return buf


def _address(buf: mmap.mmap) -> int:
    """Return where buf starts (the caller keeps buf alive)."""
    return ctypes.addressof(ctypes.c_char.from_buffer(buf))


@dataclass(frozen=True)
class Area:
    """The router's grid: corner and cell size in mm, cells each way."""

    x0: float
    y0: float
    cell: float
    nx: int
    ny: int


class Searcher:
    """The C loops for one grid: their scratch memory and cost tables. Not for use from two threads at once."""

    def __init__(self, dll: ctypes.CDLL, area: Area, costs: Costs, max_expand: int) -> None:
        """Set aside the scratch memory for a grid and at most max_expand expanded states a search.

        Raise ValueError if the grid or max_expand is too big for the C code's int32, OSError if there is no memory.
        """
        self.dll, self.n = dll, area.nx * area.ny
        self._grid = _Grid(area.x0, area.y0, area.cell, area.nx, area.ny)
        queue_cap = LAYERS * self.n + (DIRS + 1) * max_expand   # every start, and what each expansion can add
        if LAYERS * self.n > INT32_MAX // 16 or queue_cap > INT32_MAX:
            raise ValueError(f"{area.nx} x {area.ny} cells and {max_expand} expansions are too many for the C search")
        self._pool, self._heap = _scratch(queue_cap * ENTRY_BYTES), _scratch(queue_cap * ENTRY_BYTES)
        self._path = _scratch((max_expand + 1) * 4)
        self._marks, self._cells = _scratch(self.n), _scratch(self.n * 4)
        a = self.args = _Args(nx=area.nx, ny=area.ny, via=costs.via, hcell=costs.hcell, max_expand=max_expand,
                              queue_cap=queue_cap, path_cap=max_expand + 1, pool=_address(self._pool),
                              heap=_address(self._heap), path=_address(self._path))
        for layer in range(LAYERS):
            a.step[layer][:] = costs.step[layer]
        a.turn[:] = costs.turn
        self._new_nodes()

    def _new_nodes(self) -> None:
        """Start on zeroed nodes: no state seen in any generation."""
        self._nodes = _scratch(LAYERS * self.n * NODE_BYTES)
        self.args.nodes, self.args.generation = _address(self._nodes), 0

    def _per_cell(self, cells: array[int] | array[float], code: str) -> int:
        """Return the address of a per-cell array, after checking its type and length."""
        address, length = cells.buffer_info()
        if cells.typecode != code or length != self.n:
            raise ValueError(f"array {cells.typecode!r} of {length}: expected {code!r} of {self.n}")
        return address

    @staticmethod
    def _list(cells: array[int]) -> tuple[int, int]:
        """Return (address, length) of a list of cells, after checking its type."""
        if cells.typecode != "I":
            raise ValueError(f"cells {cells.typecode!r}: expected 'I'")
        return cells.buffer_info()

    def count(self, counts: array[int], cells: array[int], step: int) -> None:
        """Add step (1 or -1) to counts at cells (each listed once).

        Raise ValueError, changing nothing, if a cell is off the grid or a count would leave 0 .. 65535.
        """
        if self.dll.sig_count(self._per_cell(counts, "H"), self.n, *self._list(cells), step) != 0:
            raise ValueError(f"cell outside a grid of {self.n}, or a count outside 0 .. 65535")

    def mark(self, owners: array[int], cells: array[int], owner: int) -> None:
        """Record owner as a blocker of cells, as grid.mark_cells; raise ValueError if a cell is off the grid."""
        if self.dll.sig_mark(self._per_cell(owners, "H"), self.n, *self._list(cells), owner) != 0:
            raise ValueError(f"cell outside a grid of {self.n}")

    def raise_(self, prices: array[float], cells: array[int], price: float) -> None:
        """Raise prices to price at cells where it is lower; raise ValueError if a cell is off the grid."""
        if self.dll.sig_raise(self._per_cell(prices, "f"), self.n, *self._list(cells), price) != 0:
            raise ValueError(f"cell outside a grid of {self.n}")

    def beside(self, ways: Ways, shadows: Sequence[Box], reach: float,
               lists: tuple[array[int], array[int], array[int]]) -> array[int]:
        """Return the cells copper beside a slot keeps others off, each once, in no order that means anything.

        lists: the cells the air gap alone closes, those too near by the straight line, and all that can matter.
        See sig_beside in sigsearch.c and CloseCells.past_slots.
        """
        slots = ways.slots.flat()
        core, bends, shade = (array("d", (v for row in rows for v in row))
                              for rows in (ways.core, ways.corners, shadows))
        cells = lists[0] + lists[1] + lists[2]
        address, _ = self._list(cells)
        counts = (ctypes.c_size_t * 3)(*map(len, lists))
        args = _Ways(*(a.buffer_info()[0] for a in (*slots, core, bends, shade)), reach, BLOCK, ON_SIDE, GRAZE,
                     len(slots[2]) - 1, len(core) // 4, len(bends) // 3, len(shade) // 4)
        found = self.dll.sig_beside(ctypes.byref(self._grid), ctypes.byref(args), address, counts,
                                    _address(self._marks), _address(self._cells))
        if found < 0:
            raise RuntimeError(f"sig_beside: error {found} (see ERR_ in sigsearch.c)")
        return array("I", self._cells[:4 * found])

    def cover(self, capsules: array[float]) -> array[int]:
        """Return the cells whose centre lies in one of the capsules (x1, y1, x2, y2, r, x1, ...).

        Each cell once, but in no order that means anything.
        """
        address, length = capsules.buffer_info()
        if capsules.typecode != "d" or length % 5:
            raise ValueError(f"capsules {capsules.typecode!r} of {length}: expected 'd', five for each")
        found = self.dll.sig_cover(ctypes.byref(self._grid), address, length // 5, _address(self._marks),
                                   _address(self._cells))
        if found < 0:
            raise RuntimeError(f"sig_cover: error {found} (see ERR_ in sigsearch.c)")
        return array("I", self._cells[:4 * found])

    def run(self, cells: Cells, net: int, ends: tuple[Iterable[int], Iterable[int]], tht: Iterable[int],
            soft: float | None = None, pres: float | None = None) -> list[int] | None:
        """Return the cheapest path from the states ends[0] to one of ends[1] as states, or None.

        A state is layer * n + cell. tht: cells where a layer change is free. soft: cost of a cell another route
        blocks (None: closed). pres: negotiation, cost per route keeping a cell, with the history on top.
        """
        a = self.args
        if pres is not None and (len(cells.hist) != LAYERS or cells.vhist is None):
            raise ValueError("negotiation (pres) needs the congestion history")
        for layer in range(LAYERS):
            a.fixed[layer] = self._per_cell(cells.fixed[layer], "H")
            a.occ[layer] = self._per_cell(cells.occ[layer], "H")
            a.hist[layer] = self._per_cell(cells.hist[layer], "f") if pres is not None else None
        a.vfixed, a.vocc = self._per_cell(cells.vfixed, "H"), self._per_cell(cells.vocc, "H")
        a.vhist = self._per_cell(cells.vhist or array("f"), "f") if pres is not None else None
        a.dear = self._per_cell(cells.dear, "f") if cells.dear else None
        starts, goals, free = array("i", ends[0]), array("i", ends[1]), array("i", tht)   # alive during the call
        a.starts, a.n_starts = starts.buffer_info()
        a.goals, a.n_goals = goals.buffer_info()
        a.tht, a.n_tht = free.buffer_info()
        a.net, a.negotiated = net, pres is not None
        a.soft, a.pres = -1.0 if soft is None else soft, pres or 0.0
        if a.generation + 1 >= GENERATIONS:
            self._new_nodes()
        a.generation += 1
        length = self.dll.sig_search_run(ctypes.byref(a))
        if length < 0:
            raise RuntimeError(f"sig_search_run: error {length} (see ERR_ in sigsearch.c)")
        return array("i", self._path[:4 * length]).tolist() if length else None
