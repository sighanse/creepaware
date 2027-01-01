"""Use creepaware from Python: open a board for the router, measure its distances, run KiCad's DRC.

    from creepaware import api

    opened = api.open_board(Path("my-board.kicad_pcb"))
    routes = opened.router.negotiate(opened.nets(poured={"+24V"}))
    problems = opened.check(routes.values())                  # nothing is written: opened.board is as it was
    close = api.distances(Path("my-board-filled.kicad_pcb"))   # what is too close on a filled board
    fit = api.check_board(Path("my-board-filled.kicad_pcb")).ok   # and KiCad's DRC finds nothing wrong either

Only the names in __all__ are meant for other programs. Of the classes, these members:
    Router      grid, routes, pads_of; negotiate(), run(), pad_cells(), plane_cells(), plane_islands()
    Grid        x0, y0, cell, nx, ny, n; centre(), nearest(), cells_within()
    BoardRules  width(), via(), least_width()
    Board       area, obstacles, pads
    Verdict     faults, errors, failed, cosmetic, excluded, lost, off
the fields of Checked, Fault, Gap, Obstacle, Pad, Route, Settings and the shapes, Checked.ok, and all of OpenBoard.
MANUAL.md says how long they stay the same. The modules in _internal/ are the parts of the tool: any of them may change
at any time.

Lengths are in mm. Places are KiCad's page coordinates. A board that can't be read or judged raises BoardError, a
setting no search can work with ValueError. Warnings on this computer and on what is unclear in a board's rules go to
stderr.

An OpenBoard is for one run: negotiate() and run() return the router's own routes, and a second call adds to them. The
net of a ground plane is known by its name: PLANE_NETS, unless open_board() is given others. One it doesn't know is
routed as any other, unless poured; opened.plane_nets are those found on the board. nets() doesn't look at the board's
zones, as the route command does: name the nets they carry as poured.

check_board() is `check --drc`. It prints nothing of what KiCad finds, so look at the Verdict: `off` are the types of
fault the project has KiCad ignore, and `faults` holds the warnings too, which don't fail a board.

zone_filled(zone, layer) tells whether a pcbnew zone has copper on a layer. drc(pcb, report) runs kicad-cli, writes its
JSON report to the file named, replacing it, and returns what is in it; creepage=False leaves out KiCad's creepage
check, which can take very long. compiled(source) builds a C file of your own as the package builds its own: (library,
name), or (None, why there is none). Never give it a source you didn't read.

A board file may come from anyone: it is read, never run. KiCad's own code reads it, so SECURITY.md applies here too.
"""
from __future__ import annotations

import sys
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creepaware._internal import board_copper, exact_check, fitness, gap_check, kicad_verdict
from creepaware._internal.board_files import load_board
from creepaware._internal.board_model import LAYERS, Board, Obstacle, Pad, Route
from creepaware._internal.board_reader import read_board, reserved
from creepaware._internal.errors import BoardError
from creepaware._internal.final_checks import drc
from creepaware._internal.gap_check import Gap
from creepaware._internal.geometry import Capsule, Circle, Polygon, arc_points
from creepaware._internal.grid import Grid
from creepaware._internal.kicad import board as kb
from creepaware._internal.kicad_rules import RuleBook
from creepaware._internal.kicad_verdict import Fault, Verdict
from creepaware._internal.net_choice import PLANE_NETS, PLANE_TRACK, default_nets, find_planes, select_nets
from creepaware._internal.router_rules import BoardRules
from creepaware._internal.router_settings import DEFAULTS, Settings
from creepaware._internal.sigroute import Router
from creepaware._internal.sigsearch import compiled
from creepaware._internal.surface import DEGREE, GROOVES

__all__ = [
    "LAYERS", "PLANE_NETS", "Board", "BoardError", "BoardRules", "Capsule", "Checked", "Circle", "Fault", "Gap", "Grid",
    "Obstacle", "OpenBoard", "Pad", "Polygon", "Route", "Router", "Settings", "Verdict", "arc_points", "check_board",
    "compiled", "distances", "drc", "open_board", "zone_filled",
]


@dataclass(frozen=True)
class OpenBoard:
    """A KiCad board ready to be routed: the board itself, its rules, and a router with nothing routed yet."""

    board: Any            # pcbnew.BOARD; the router works on its own model and never changes it
    rules: BoardRules
    router: Router
    plane_nets: tuple[str, ...] = ()   # those on the board

    @property
    def model(self) -> Board:
        """Return the board as the router sees it."""
        return self.router.board

    def nets(self, poured: Collection[str] = (), planes: bool = False) -> list[str]:
        """Return the nets to route: those with two or more pads but the poured ones; plane_nets only with planes."""
        if isinstance(poured, str):   # it would count as nets of one letter each
            raise TypeError("poured: a set or list of nets, not one name")
        names = sorted({p.net for p in self.model.pads if p.net})
        return select_nets(names, default_nets(self.model, set(poured), self.plane_nets), None, [],
                           self.plane_nets if planes else ())

    def check(self, routes: Iterable[Route]) -> list[str]:
        """Return where routes come too close to the board or each other, measured without the grid."""
        return list(exact_check.check(self.model, routes, self.rules))


def zone_filled(zone: Any, layer: int) -> bool:
    """Return True if a pcbnew zone has copper on a layer: KiCad says "has fills" of an emptied zone too."""
    return kb.Zone(zone).filled(layer)


def _load(pcb: Path) -> Any:
    """Return a board file as a pcbnew board; raise BoardError for one with copper layers these tools don't see."""
    board = load_board(pcb)
    if inner := kb.inner_layers(board):
        raise BoardError(f"{pcb} has {len(inner) + 2} copper layers; these tools see only the top and the bottom")
    return board


def open_board(pcb: Path, reserve: Path | None = None, settings: Settings = DEFAULTS,
               plane_nets: Collection[str] = PLANE_NETS, degree: int = DEGREE) -> OpenBoard:
    """Return a board file with its rules (.kicad_pro and .kicad_dru beside it) and a router for it.

    reserve: a board whose zone outlines are kept clear, such as a plan of the power pours.
    plane_nets: the names of ground planes, KiCad wildcards allowed; one of your own that matches no net is told on
    stderr. They get a width of 0.5 mm: a skeleton, or the narrowest neck of their pour.
    degree: the pollution degree, 1 to 3: how wide a slot must be to count.
    """
    if isinstance(plane_nets, str):
        raise TypeError("plane_nets: a set or list of nets, not one name")
    _need_degree(degree)
    fitness.warn()
    board = _load(pcb)
    board_copper.outline(board)   # raises for one not closed: it would be routed without a distance to the edge
    model = read_board(board, degree)
    planes = find_planes({p.net for p in model.pads if p.net}, plane_nets)
    book = gap_check.read_rules(pcb)
    if not gap_check.asks(book):
        print(f"rules: no creepage rule beside {pcb.name}: only clearances are kept", file=sys.stderr)
    rules = BoardRules(book, dict.fromkeys(planes, PLANE_TRACK))
    if reserve is not None:
        model.obstacles += reserved(_load(reserve))
    return OpenBoard(board, rules, Router(model, rules, settings), planes)


def _need_degree(degree: int) -> None:
    """Raise ValueError for a pollution degree there is no slot width for."""
    if degree not in GROOVES:
        raise ValueError(f"degree: a pollution degree of {', '.join(map(str, GROOVES))}, not {degree!r}")


def distances(pcb: Path, degree: int = DEGREE) -> list[Gap]:
    """Return every place on a filled board closer than its rules ask, along the surface or through the air.

    `kind` tells which: "creepage" or "clearance". With `part` set, the place is between a part's own pads and the
    rules accept it: no fault. `without_tracks` is True where the place is as close without tracks, vias and pours:
    only moving or changing a part helps there. An empty list is a pass of these rules, not an approval of the board.
    A board without creepage rules or with a zone not filled raises BoardError: no answer is no pass. A rule that fits
    no copper of the board, and what else to know of the rules, is told on stderr. degree: the pollution degree, 1 to
    3: how wide a slot must be to count.
    """
    return _distances(pcb, _load(pcb), gap_check.rules_of(pcb), degree)


def _distances(pcb: Path, board: Any, book: RuleBook, degree: int) -> list[Gap]:
    """Return what distances() does, of a board and its rules that are read already."""
    _need_degree(degree)
    fitness.warn()
    for note in gap_check.notes(book, board, gap_check.idle_rules(book, board)):
        print(f"rules: {note}", file=sys.stderr)
    return gap_check.tell_apart(gap_check.check(board, book, degree=degree), pcb, book, degree)


@dataclass(frozen=True)
class Checked:
    """What the distance check and KiCad's DRC say of the same board."""

    gaps: list[Gap]    # as distances() returns them
    kicad: Verdict

    @property
    def ok(self) -> bool:
        """Return True if neither found anything wrong: no approval of the board."""
        return not self.kicad.failed and all(gap.part for gap in self.gaps)


def check_board(pcb: Path, degree: int = DEGREE) -> Checked:
    """Return every place too close on a filled board, as distances() does, and what KiCad's DRC says of it.

    Every error KiCad lists fails the board, whether it is new or not, and so does every missing connection. It needs
    kicad-cli and takes minutes on a big board. BoardError when either of the two gives no answer.
    """
    board, book = _load(pcb), gap_check.rules_of(pcb)
    creepage = bool(gap_check.beyond_nets(book, board, small=True))   # what only KiCad can measure
    with kicad_verdict.alongside(pcb, creepage=creepage) as verdict:
        return Checked(_distances(pcb, board, book, degree), verdict())
