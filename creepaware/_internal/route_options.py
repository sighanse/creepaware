"""The options of "creepaware route"."""
from __future__ import annotations

import argparse
import math
from pathlib import Path

from creepaware._internal import board_settings, fitness, json_report, marked_copy, notices, picture, tries
from creepaware._internal.board_files import check_out, default_out, need_file, written
from creepaware._internal.net_choice import PLANE_TRACK, WIDE
from creepaware._internal.route_runs import AUTO_CELLS, AUTO_ROUNDS, MAX_CELL, MIN_CELL
from creepaware._internal.router_settings import DEFAULTS

AUTO_JOBS = 4           # --auto, --tries: runs at once, where there are as many processors
TRIES = 8               # --tries without a number
MAX_ROUNDS = 500        # --negotiate: the default is 24, more than a few hundred only costs time
EDGE_ROOM = 2.0   # mm: room for a strip of ground with its gap to the track, and the pour's gap to the edge


def positive(text: str) -> float:
    """Return text as a float > 0 (argparse type for sizes in mm)."""
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a number of mm, such as 0.2, got {text}") from None
    if not v > 0 or math.isinf(v):
        raise argparse.ArgumentTypeError(f"must be a positive number of mm, got {text}")
    return v


def cell_size(text: str) -> float:
    """Return text as a grid step (argparse type): MIN_CELL to MAX_CELL mm."""
    v = positive(text)
    if not MIN_CELL <= v <= MAX_CELL:
        raise argparse.ArgumentTypeError(f"grid step must be {MIN_CELL} to {MAX_CELL} mm, got {text}")
    return v


def _jobs(text: str) -> int:
    """Return text as a number of processes, 1 or more (argparse type)."""
    v = int(text)
    if v < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, got {text}")
    return v


def _rounds(text: str) -> int:
    """Return text as a whole number of negotiation rounds, 0 or more (argparse type)."""
    v = int(text)
    if not 0 <= v <= MAX_ROUNDS:
        raise argparse.ArgumentTypeError(f"rounds must be 0 to {MAX_ROUNDS}, got {text}")
    return v


def _neck(text: str) -> tuple[str, float]:
    """Return NET=MM as (net or pattern, width) (argparse type)."""
    name, sep, width = text.rpartition("=")
    if not sep or not name:
        raise argparse.ArgumentTypeError(f"must be NET=MM, got {text}")
    return name, positive(width)


def _shown(*defaults: object) -> str:
    """Return defaults as text for a help line, where argparse gives % a meaning."""
    return " ".join(map(str, defaults)).replace("%", "%%") or "none"


def _which_nets(ap: argparse._ActionsContainer, own: board_settings.Defaults) -> None:
    """Add the options that say what is routed; own: the project's defaults."""
    ap.add_argument("--nets", nargs="+", metavar="NET", help="route only these nets")
    ap.add_argument("--exclude", nargs="+", default=[], metavar="NET", help="leave these nets out")
    ap.add_argument("--poured", nargs="*", default=list(own.poured), metavar="NET",
                    help="nets you will draw as pours: not routed unless --nets names them "
                    f"(default: {_shown(*own.poured)})")
    ap.add_argument("--ignore-zones", action="store_true", help="route the nets that the board's own copper zones join "
                    "too; without it they are left to those")
    ap.add_argument("--plane-nets", nargs="*", default=list(own.plane_nets), metavar="NET",
                    help="nets of a ground plane, left to their pour unless --planes or --nets says otherwise; no name "
                    f"after the option: every net is a signal (default: {_shown(*own.plane_nets)})")
    ap.add_argument("--planes", type=positive, nargs="?", const=PLANE_TRACK, default=0.0, metavar="MM",
                    help="also route the --plane-nets, as tracks this wide (%(const)s without a number), for a pour to "
                    "thicken later")


def _tracks(ap: argparse._ActionsContainer) -> None:
    """Add the options that say where tracks may go and how they look."""
    ap.add_argument("--reserve", type=Path, metavar="BOARD", help="keep the signals off the copper zones of this "
                    "board, where you have planned the power pours")
    ap.add_argument("--edge-room", type=positive, nargs="?", const=EDGE_ROOM, default=0.0, metavar="MM",
                    help="keep tracks this far off the board's edge (%(const)s without a number) where another way "
                    "isn't much longer, so that a ground pour can run along the edge")
    ap.add_argument("--no-tidy", action="store_true", help="leave the tracks as they were found: without it each net "
                    "is routed once more at the end and its lines are straightened, where every distance is kept")


def _open_nets(ap: argparse._ActionsContainer, own: board_settings.Defaults) -> None:
    """Add the options that help a net that finds no way."""
    grid = ap.add_mutually_exclusive_group()
    grid.add_argument("--auto", action="store_true", help="try grid steps from coarse to fine "
                      f"({', '.join(f'{c:g}' for c in AUTO_CELLS)} mm) until every net is complete, and keep the best; "
                      f"negotiates {AUTO_ROUNDS} rounds unless --negotiate says otherwise")
    grid.add_argument("--cell", type=cell_size, default=DEFAULTS.cell, metavar="MM", help="one grid step instead: a "
                      "finer one finds narrower ways and takes longer (default: %(default)s)")
    ap.add_argument("--tries", type=_jobs, nargs="?", const=TRIES, default=0, metavar="N",
                    help="route again in up to N other orders of the nets (%(const)s without a number) while pads stay "
                    "open, and keep the best, of equals the tidiest; each takes as long as the first run. Not done "
                    "where only fixed parts are in the way")
    ap.add_argument("--order", type=int, default=0, metavar="N",
                    help="one other order of the nets, each number its own (default: %(default)s, shortest first)")
    ap.add_argument("--negotiate", type=_rounds, nargs="?", const=DEFAULTS.rounds, default=0, metavar="ROUNDS",
                    help="let nets cross at first and sort it out in rounds (%(const)s without a number), instead of "
                    "routing one net at a time")
    ap.add_argument("--jobs", type=_jobs, default=min(AUTO_JOBS, tries.cpus()), metavar="N",
                    help="how many runs of --auto or --tries go at once, as far as the memory allows (default here: "
                    "%(default)s; Linux only); the result is the same")
    ap.add_argument("--neck", type=_neck, nargs="+", default=[], metavar="NET=MM",
                    help="nets that may be this thin where their own width doesn't fit; only used for a net that stays "
                    "open otherwise, and never below the board's or a rule's minimum")
    ap.add_argument("--full-width", nargs="*", default=list(own.full_width), metavar="NAME",
                    help="nets or net classes that carry current: a warning when --neck leaves one thin, as for the "
                    f"--poured nets and those {WIDE:g} mm wide or more (default: {_shown(*own.full_width)})")


def _results(ap: argparse._ActionsContainer, own: board_settings.Defaults) -> None:
    """Add the options that say what is written, and where."""
    ap.add_argument("--out", type=Path, default=own.out,
                    help="the routed copy, anywhere (default: "
                    f"{_shown(own.out or 'out/<board>-signals.kicad_pcb')}); "
                    "a filled copy, KiCad's reports and copies of the rules go beside it")
    ap.add_argument("--overwrite", action="store_true", help="let --out and --mark replace files from an earlier run "
                    "outside out/ too (never the input boards)")
    marked_copy.add_option(ap)
    picture.add_option(ap)
    json_report.add_options(ap, "complete nets, whole planes and the reasons' text (their fields say the same)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print what is done with each net; without it "
                    "a long run only says now and then how far it is")


def _checks(ap: argparse._ActionsContainer, own: board_settings.Defaults) -> None:
    """Add the options that say what is judged, and how strictly."""
    notices.add_option(ap)
    board_settings.add_degree(ap, own.degree)
    ap.add_argument("--no-creepage-rules", action="store_true", help="route a board without any creepage rule too, "
                    "such as one with low voltages only; its distances are then not measured")
    ap.add_argument("--no-drc", action="store_true", help="skip KiCad's DRC of the result and the check of its safety "
                    "distances with the pours filled")
    fitness.add_option(ap)


def options(argv: list[str] | None) -> argparse.Namespace:
    """Return the command line's options, checked; stop on a wrong one."""
    ap = argparse.ArgumentParser(
        prog="creepaware route", usage="%(prog)s BOARD [options]",
        description="Route the signal nets of a KiCad board so that they keep the clearance and creepage its own rules "
        "require. The board itself is never changed: the result is a copy.")
    try:
        own = board_settings.load("route")
    except ValueError as e:
        raise SystemExit(str(e)) from None
    ap.add_argument("board", type=Path, nargs="?", metavar="BOARD", help="the board to route"
                    + (f" (default: {_shown(own.pcb)})" if own.pcb else ""))
    ap.add_argument("--pcb", type=Path, metavar="BOARD", help="the same; for scripts, as it can stand anywhere")
    _which_nets(ap.add_argument_group("which nets", "names may hold the wildcards * and ?"), own)
    _tracks(ap.add_argument_group("how the tracks run"))
    _open_nets(ap.add_argument_group("when a net stays open"), own)
    _results(ap.add_argument_group("results"), own)
    _checks(ap.add_argument_group("what is checked"), own)
    args = ap.parse_intermixed_args(argv)   # BOARD may stand after options too
    if args.board and args.pcb:
        ap.error("name the board once: BOARD or --pcb BOARD")
    if taken := next((n for names in (args.nets, args.exclude, args.poured, args.full_width,
                                            args.plane_nets) for n in names or ()
                      if n.endswith(".kicad_pcb")), None):   # else the project's own board would be routed instead
        ap.error(f"{taken} was read as a net: put the board before the options that take a list, or use --pcb")
    args.pcb = args.board or args.pcb or own.pcb
    if not args.pcb:
        ap.error("name the board to route: route BOARD")
    json_report.check_options(ap, args)
    if args.strict and args.no_drc:
        ap.error("--strict needs the last checks, which --no-drc leaves out")
    json_report.begin(args.json, "route_signals", args.pcb)
    json_report.clear(args.picture)
    args.out = args.out or default_out(args.pcb)
    inputs = [p for p in (args.pcb, args.reserve) if p]
    check_out(args.out, inputs, args.overwrite)
    marked_copy.begin(args, inputs, written(args.out))
    need_file(args.pcb, "board")
    if args.reserve:
        need_file(args.reserve, "--reserve board")
    return args
