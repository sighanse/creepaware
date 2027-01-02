"""Draw a pour that keeps creepage distances: the command "creepaware pour" (needs pcbnew).

  python creepaware pour out/my-board-signals.kicad_pcb            # GND, into out/my-board-signals-poured.kicad_pcb
  python creepaware pour BOARD --net /GND --pitch 8                # another net, its vias further apart (mm)
  python creepaware pour BOARD --replace                           # instead of the net's zones on the board
  python creepaware pour BOARD --keep-outline                      # the same, but no further than those zones went
  python creepaware pour BOARD --mark out/marked.kicad_pcb         # each problem marked in a copy (marked_copy.py)
  python creepaware pour BOARD --json out/pour.json --strict       # for automatic checks (json_report.py)

KiCad fills a zone to the clearance, not to the creepage. So this draws the zones themselves no nearer to other copper
than the rules ask, along the surface too: on both sides, round everything on the board and the outlines of the other
nets' zones (pour_plan.py, pour_draw.py). Stitching vias join the sides. Each pad's thermal spokes are turned to where
most of them reach the pour (thermal_spokes.py), and what takes the missing ones is named (few_spokes.py).
The copy is filled, and KiCad's DRC and the distance check judge it (final_checks.py). Exit 0 only when the pour joins
every pad of the net and nothing new is too close.
"""
from __future__ import annotations

import argparse
import collections
import math
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creepaware._internal import (
    board_settings,
    fitness,
    gap_check,
    json_report,
    marked_copy,
    notices,
    problem_places,
    progress,
)
from creepaware._internal import kicad_rules as kr
from creepaware._internal.areas import Area
from creepaware._internal.board_files import check_out, copy_rules, default_out, fresh, load_board, need_file, save
from creepaware._internal.board_model import Board, islands
from creepaware._internal.board_reader import outline_rings, read_board, reserved
from creepaware._internal.errors import BoardError, as_exit
from creepaware._internal.few_spokes import Few, few_spokes
from creepaware._internal.final_checks import Distances, Drc, against, drc, open_nets
from creepaware._internal.kicad import board as kb
from creepaware._internal.net_choice import PLANE_TRACK, find, find_planes
from creepaware._internal.own_pours import pours
from creepaware._internal.pour_draw import draw
from creepaware._internal.pour_plan import plan
from creepaware._internal.pour_shape import outlines, within
from creepaware._internal.route_options import cell_size, positive
from creepaware._internal.route_runs import RUN_BYTES, memory
from creepaware._internal.router_rules import BoardRules
from creepaware._internal.router_settings import Settings
from creepaware._internal.sigroute import Router
from creepaware._internal.thermal_spokes import FULL, fill
from creepaware._internal.tries import free_memory

CELL = 0.2          # mm
PITCH = 5.0         # mm between stitching vias: far below a wavelength of anything on a two-layer board
PITCHES = (1.0, 100.0)
PLACES = 10         # pads not joined that are printed; --json has all


def _pitch(text: str) -> float:
    """Return text as a distance between vias (argparse type)."""
    v = positive(text)
    if not PITCHES[0] <= v <= PITCHES[1]:
        raise argparse.ArgumentTypeError(f"must be {PITCHES[0]:g} to {PITCHES[1]:g} mm, got {text}")
    return v


def options(argv: list[str] | None) -> argparse.Namespace:
    """Return the command line's options, checked; stop on a wrong one."""
    ap = argparse.ArgumentParser(
        prog="creepaware pour", usage="%(prog)s BOARD [options]",
        description="Draw a ground pour that keeps creepage as well as clearance, on both sides of the board, with its "
        "vias. The board itself is never changed: the result is a copy. If the board has a ground zone, choose "
        "--keep-outline or --replace.")
    try:
        own = board_settings.load("route")   # what a ground plane is called is the same for both commands
    except ValueError as e:
        raise BoardError(str(e)) from None
    ap.add_argument("pcb", type=Path, metavar="BOARD", help="the board to draw the pour on, its signals routed")
    where = ap.add_argument_group("where the pour goes")
    where.add_argument("--net", help="the net of the pour (default: the ground plane, "
                       f"{' or '.join(own.plane_nets).replace('%', '%%') or 'none named'})")
    where.add_argument("--keep-outline", action="store_true", help="put the new pour in place of the net's own zones "
                       "and keep it inside their outlines, on each side of the board")
    where.add_argument("--replace", action="store_true", help="take the net's own zones off first (not those of parts) "
                       "and pour wherever the rules let it; without this or --keep-outline they stay, and may be too "
                       "close themselves")
    shape = ap.add_argument_group("how it is drawn")
    shape.add_argument("--pitch", type=_pitch, default=PITCH, metavar="MM", help="about how far apart the vias stand "
                       "that join the two sides (default: %(default)s)")
    shape.add_argument("--width", type=positive, default=PLANE_TRACK, metavar="MM", help="the narrowest neck of copper "
                       "(default: %(default)s, or what the board's rules require of the net's tracks if that is more)")
    shape.add_argument("--cell", type=cell_size, default=CELL, metavar="MM", help="grid step, at most 0.7 of --width: "
                       "a finer one finds narrower ways and takes longer (default: %(default)s)")
    results = ap.add_argument_group("results")
    results.add_argument("--out", type=Path, help="the copy with the pour, filled (default: "
                         "out/<board>-poured.kicad_pcb)")
    results.add_argument("--overwrite", action="store_true", help="let --out and --mark replace files from an earlier "
                         "run outside out/ too (never the input board)")
    marked_copy.add_option(results)
    results.add_argument("--json", type=json_report.json_file, metavar="FILE", help="write the result for other "
                         "programs too")
    what = ap.add_argument_group("what is checked")
    notices.add_option(what)
    board_settings.add_degree(what, own.degree)
    what.add_argument("--no-creepage-rules", action="store_true", help="take a board without any creepage rule too; "
                      "its distances are then not measured")
    args = ap.parse_args(argv)
    args.plane_nets = own.plane_nets
    args.replace = args.replace or args.keep_outline
    json_report.begin(args.json, "pour_board", args.pcb)
    if args.cell > args.width / math.sqrt(2):   # else the squares of a neck would reach past it
        ap.error(f"--cell {args.cell:g} is too coarse for a neck of {args.width:g} mm: at most "
                 f"{math.floor(args.width / math.sqrt(2) * 1000) / 1000:g}")
    args.out = args.out or default_out(args.pcb, "poured")
    files = [args.out.with_suffix(ext) for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru")]
    check_out(args.out, [args.pcb], args.overwrite, files)
    marked_copy.begin(args, [args.pcb], files)
    need_file(args.pcb, "board")
    return args


def net_of(args: argparse.Namespace, names: set[str]) -> str:
    """Return the net to pour: the one named, else the only ground plane of the board; names: the nets with pads."""
    if args.net:
        return find(args.net, names)
    planes = find_planes(names, args.plane_nets)
    if len(planes) != 1:
        raise BoardError(f"{'several ground planes: ' + ', '.join(planes) if planes else 'no net called '}"
                         f"{'' if planes else ' or '.join(args.plane_nets)}: name the net to pour with --net")
    return planes[0]


def read_rules(args: argparse.Namespace) -> kr.RuleBook:
    """Return the rules beside the board; stop when none asks creepage, unless that is meant."""
    book = gap_check.read_rules(args.pcb)
    if not args.no_creepage_rules and not gap_check.asks(book):
        raise BoardError(f"no creepage rule in {args.pcb.with_suffix('.kicad_dru').name}, so the distances of the "
                         "pour can't be measured: write one (MANUAL.md), or give --no-creepage-rules if the board "
                         "needs none")
    return book


def own_zones(board: Any, net: str, args: argparse.Namespace) -> tuple[int, list[Area] | None]:
    """Take the net's own zones off board if asked.

    Return how many it had, and with --keep-outline what the pour has to stay in, per layer.
    """
    own = [z for z in pours(board) if z.net == net and not z.ref]
    if args.keep_outline and not own:
        raise BoardError(f"no zone of {net} on the board whose outline the pour could keep to: draw one in KiCad, or "
                         "leave --keep-outline out")
    limits = outlines(own) if args.keep_outline else None
    if args.replace:
        kb.delete(board, own)
        print(f"zones of {net} taken off: {len(own)}" + ("; the pour stays inside their outlines" if limits else ""))
    elif own:
        print(f"note: the board's own {len(own)} zone(s) of {net} stay as they are (--replace takes them off)")
    return len(own), limits


def missing(places: list[dict[str, Any]]) -> str:
    """Return the first places a pour doesn't reach as text."""
    return ", ".join(f"{p['at']} at ({p['x_mm']:.1f}, {p['y_mm']:.1f})" for p in places[:PLACES]) + (
        f" and {len(places) - PLACES} more" if len(places) > PLACES else "")


def loose_pieces(model: Board) -> dict[str, int]:
    """Return {net: pieces of track or vias drawn on the board that lead to no pad}, which KiCad calls unconnected."""
    return collections.Counter(isl.laid[0].net for isl in islands(model) if not isl.pads)


def laid_out(model: Board, rules: BoardRules, net: str, cell: float) -> Router:
    """Return the board on a grid of this step; stop where no grid, or not the memory, holds it."""
    try:   # a stray line far out is enough
        need = RUN_BYTES + memory(model, rules, [net], negotiated=False) / cell ** 2
        if (free := free_memory()) and need > free:
            raise BoardError(f"it would take about {need / 2 ** 30:.1f} GB of memory, {free / 2 ** 30:.1f} are free: "
                             "try a larger --cell")
        return Router(model, rules, Settings(cell=cell))
    except ValueError as e:
        raise BoardError(f"this board can't be poured: {e}") from None


def distances(start: Any, filled: Path, book: kr.RuleBook, args: argparse.Namespace) -> Distances:
    """Return the safety distances of the filled board; start: the board as it was."""
    known = Distances(notes=gap_check.notes(book, start, gap_check.idle_rules(book, start)))
    if not gap_check.asks(book):
        known.skipped = "the board has no creepage rule"
        return known
    try:
        return against(start, filled, book, args.degree, known)
    except BoardError as e:
        known.failed = str(e)
        return known


@dataclass
class Judged:
    """What KiCad and the distance check say of the filled board."""

    kicad: Drc
    apart: list[dict[str, Any]]    # what KiCad finds not joined to the net's other pads
    far: Distances
    turned: dict[str, float]       # pads with other spokes than before, degrees
    few: list[Few]                 # pads that got fewer spokes than KiCad draws, and why


def fill_and_judge(board: Any, net: str, loose: dict[str, int], book: kr.RuleBook, args: argparse.Namespace) -> Judged:
    """Fill the board with its pour, write it to --out and return what the checks say of it."""
    with tempfile.TemporaryDirectory() as folder:   # so that no board stays that isn't filled
        work, before = Path(folder) / args.out.name, Path(folder) / "before.kicad_pcb"
        save(board, args.pcb, work)
        shutil.copyfile(args.pcb, before)
        copy_rules(args.pcb, before)
        old = gap_check.settle(before)
        new, turned = fill(work, net, book)
        apart = open_nets(new, work, {net}, loose).get(net, [])
        few = few_spokes(load_board(work), net, book, args.width + args.cell)
        start = load_board(args.pcb)
        far = distances(start, work, book, args)
        creepage = bool(gap_check.beyond_nets(book, start, small=True))   # what distances() leaves to KiCad
        if creepage:
            old, new = (drc(pcb, pcb.with_suffix(".drc.json")) for pcb in (before, work))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(work, fresh(args.out))
        copy_rules(args.pcb, args.out)
    return Judged(Drc.between(old, new, creepage=creepage), apart, far, turned, few)


def verdict(judged: Judged, net: str, own_stay: bool, strict: bool) -> list[str]:
    """Print what the checks say; return the words for what failed. own_stay: the net's older zones are still there."""
    kicad, far = judged.kicad, judged.far
    if judged.turned:
        print("thermal spokes turned: " + ", ".join(f"{pad} to {angle:g} deg"
                                                    for pad, angle in sorted(judged.turned.items())))
    if judged.few:
        print(f"pads with fewer than {FULL} whole thermal spokes: {len(judged.few)}")
        print("\n".join(f"  {few}" for few in judged.few[:PLACES]))
        if len(judged.few) > PLACES:
            print(f"  and {len(judged.few) - PLACES} more; --json has all")
    kicad.tell()
    print(f"NOT JOINED: {net}, {len(judged.apart)} missing: {missing(judged.apart)}" if judged.apart
          else f"every pad of {net} is joined")
    print("\n".join(far.lines()))
    for doubt in far.doubts():
        notices.keep(doubt)
    if own_stay and (kicad.fresh or any(net in {g.net, g.other} for g in far.new)):
        print(f"the board's own zones of {net} may be the cause: they can be too close themselves, and KiCad counts "
              "the spokes of a pad between two zones for each: try --replace")
    return [word for word, wrong in (("kicad_drc", kicad.failed), ("not_joined", judged.apart),
                                     ("safety_distances", not far.ok)) if wrong] + notices.verdict(strict)


@as_exit(2)
def main(argv: list[str] | None = None) -> int:
    """Draw the pour into a copy, fill it, judge it and report; exit 1 when it isn't right."""
    args = options(argv)
    fitness.warn()
    board = load_board(args.pcb)
    if inner := kb.inner_layers(board):   # no option lets it through: every stitching via would go through them
        raise BoardError(f"this board has {len(inner) + 2} copper layers ({', '.join(inner)} inside), and the "
                         "stitching vias would go through copper there: only two-layer boards can be poured")
    book, rings = read_rules(args), outline_rings(board)
    net = net_of(args, {p.net for p in kb.pads(board)} - {""})
    own, limits = own_zones(board, net, args)
    progress.say("planning the pour", stage=True)
    model = read_board(board, args.degree)
    loose = loose_pieces(model)
    model.obstacles += reserved(board)   # where other pours will be: a fill may leave a corner free just now
    router = laid_out(model, BoardRules(book, {net: args.width}), net, args.cell)
    planned = plan(router, net, rings, args.pitch, within(limits, router, net) if limits else None)
    if not any(any(cells) for cells in planned.cells):
        raise BoardError(f"no room for a pour of {net} that reaches a pad of it")
    zones = draw(board, router, net, planned, rings, limits)
    if planned.missed:
        far_off = [f"{model.pads[i].ref}.{model.pads[i].name}" for i in planned.missed]
        print(f"pads the pour itself doesn't touch: {' '.join(far_off)}")

    judged = fill_and_judge(board, net, loose, book, args)
    print(f"wrote {args.out}: {zones} zones and {len(planned.vias)} stitching vias of {net}, filled")
    if limits and judged.apart:
        print("a pad outside the outlines gets no copper of the pour: draw a track to it, or the zone larger")
    failed = verdict(judged, net, bool(own) and not args.replace, args.strict)
    if args.mark:   # first, as the report stands for a finished run
        places = problem_places.found(judged.far, judged.kicad.fresh, {net: judged.apart})
        marked_copy.write(args.out, args.pcb, args.mark, places, "pour", failed)
    json_report.write(args.json, "pour_board", args.pcb, failed, {
        "out": args.out.name, "net": net, "zones": zones, "stitching_vias": len(planned.vias),
        "zones_taken_off": own if args.replace else 0, "spokes_turned": judged.turned,
        "few_spokes": [few.data() for few in judged.few], "not_joined": judged.apart,
        "cell_mm": args.cell, "pollution_degree": args.degree, "warnings": notices.told(),
        "drc": judged.kicad.data(), "distances": judged.far.data()})
    return 1 if failed else 0
