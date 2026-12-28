"""Route the signal nets of a KiCad board, keeping the board's own clearance and creepage rules.

The command "creepaware route". It reads a board and its rules (board_reader.py, router_rules.py), routes
(route_runs.py), writes the tracks and vias into a copy of the board (board_files.py), and grades the copy with KiCad's
own DRC. Then it fills the pours of a second copy and measures the safety distances there (final_checks.py): KiCad's
filling doesn't keep them. Output goes to out/ beside this folder, or where --out says. Tracks and vias already on the
board stay as they are: pads they join count as joined, and new tracks may start from them (board_model.islands). The
result is a study or a start: it shows whether, and how, the signal nets fit.

Usage (KiCad's Python):
  python creepaware route                       # every net that no power pour carries, GND left to a plane
  python creepaware route --nets SCL 'LED_*'    # only these (KiCad wildcards)
  python creepaware route out/other.kicad_pcb --out out/other-signals.kicad_pcb --cell 0.15
  python creepaware route --negotiate --planes --reserve out/plan.kicad_pcb   # GND skeleton too, pours kept clear
  python creepaware route --json out/routed.json   # the result for other programs too (json_report.py)
  python creepaware route --picture out/routed.svg # the board and each problem, drawn (picture.py)
The board, the output and the nets left to power pours (--poured) come from creepaware.toml when the options don't
name them (board_settings.py).
Each run ends with how far a GND pour would reach (plane_report): route GND as a thin skeleton (--planes) and
the pour joins nearly every GND pad; left out, the signal tracks cut the plane into islands.
Signals go in before the power pours: with the pours drawn first they box the signal pads in.
"""
from __future__ import annotations

import argparse
import collections
import time
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from creepaware._internal import explain, fitness, gap_check, json_report, notices
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_files import load_board, save, write_routes
from creepaware._internal.board_model import Board, Route
from creepaware._internal.board_reader import read_board, reserved
from creepaware._internal.errors import as_exit
from creepaware._internal.final_checks import (
    CAP,
    Distances,
    distances,
    drc,
    ignored,
    open_nets,
    unconnected,
    uncounted,
    violations,
)
from creepaware._internal.net_choice import (
    PLANE_TRACK,
    Wanted,
    carries_current,
    default_nets,
    find_planes,
    hint_ground,
    left_to_pour,
    matching,
    neck_widths,
    own_pours,
    select_nets,
    tell_no_connects,
    tell_unknown,
    tell_unpoured,
)
from creepaware._internal.one_run import Routed, track_length, unfinished
from creepaware._internal.own_pours import pours, zone_nets
from creepaware._internal.route_options import options
from creepaware._internal.route_report import draw, drawn_before, net_report, tell_why
from creepaware._internal.route_runs import reorder, route_board
from creepaware._internal.router_rules import BoardRules

PLACES = 3          # places per net a pour doesn't reach that are printed
PROBLEM_LIST = 10   # breaks of the exact check that are printed; --json has all


@dataclass
class Grade:
    """What the checks of the written board found."""

    failed: list[str] = field(default_factory=list)   # what is wrong, in json_report's fixed words
    new: list[Any] = field(default_factory=list)      # KiCad's violations the input board doesn't have
    far: Distances | None = None                      # the safety distances; None: not measured
    data: dict[str, object] = field(default_factory=lambda: {"drc": None, "distances": None})   # for the report


def load_rules(args: argparse.Namespace) -> kr.RuleBook:
    """Return the rules beside the board (gap_check.read_rules); stop when there is no creepage rule either."""
    book = gap_check.read_rules(args.pcb)
    if not (gap_check.asks(book) or args.no_creepage_rules or args.no_drc):   # a pass would seem to say too much
        raise SystemExit(f"no creepage rule in {args.pcb.with_suffix('.kicad_dru').name}, so the distances of the "
                         "routed board can't be measured: write one (MANUAL.md), or give --no-creepage-rules if it "
                         "needs none")
    return book


def load_model(board: Any, args: argparse.Namespace) -> Board:
    """Return a KiCad board as the router sees it, with the zones of the --reserve board kept clear."""
    model = read_board(board, args.degree)
    if args.reserve:
        keep = reserved(load_board(args.reserve))
        model.obstacles += keep
        print(f"reserved: {len(keep)} zone outlines from {args.reserve.name}")
    return model


def complete_nets(routes: Mapping[str, Route]) -> list[str]:
    """Return the routed nets with every pad joined."""
    return [n for n, r in routes.items() if not r.open and len(r.joined) > 1]


def tell_result(made: Routed, full: Collection[str], seconds: float) -> None:
    """Print how much was routed."""
    routes = made.routes.values()
    tracks, vias = sum(len(r.tracks) for r in routes), sum(len(r.vias) for r in routes)
    print(f"routed in {seconds:.0f} s: {len(full)} of {len(routes)} nets complete, "
          f"{sum(made.part.values())} pads open on {len(made.part)} nets; "
          f"{tracks} segments ({sum(map(track_length, routes)):.0f} mm), {vias} vias; {made.profiles} grid profiles")
    for line in made.shortfalls:
        print(line)


def warn_thin(made: Routed, rules: BoardRules, args: argparse.Namespace) -> dict[str, str]:
    """Return {net: why it carries current} for such nets that --neck left thin in places, and print a warning."""
    hot = {n: why for n, mm in made.thin.items()
           if mm and (why := carries_current(n, rules, args.full_width, args.poured))}
    for n, why in hot.items():
        notices.warn(f"{n} is thin in places, and {why}. A thin piece runs hotter; nothing here checks that")
    return hot


def tell_checks(made: Routed) -> None:
    """Print what the exact check found, how far the planes reach, and why pads stayed open."""
    print(f"exact clearance check: {len(made.problems)} problem(s)")
    for p in made.problems[:PROBLEM_LIST]:
        print("  " + p)
    for line in made.plane_lines:
        print(line)
    tell_why(made.why, made.left_out)


def routing_data(made: Routed, model: Board, full: Collection[str], necks: Mapping[str, float],
                 hot: Mapping[str, str], brief: bool) -> dict[str, object]:
    """Return the part of the JSON report on the routes; brief: only what is wrong."""
    return {
        "complete": len(full), "routed": len(made.routes), "brief": brief,
        "nets": {n: net_report(r, model.pads, made.why, brief) for n, r in made.routes.items()
                 if not brief or n not in full},
        "problems": made.problems, "open_not_explained": made.left_out,
        "necks": {n: {"width_mm": necks[n], "length_mm": round(mm, 3), "warning": hot.get(n)}
                  for n, mm in made.thin.items()},
        "plane_islands": {n: [[explain.pad_name(model.pads[i]) for i in g] for g in groups]
                          for n, groups in made.planes.items() if not brief or len(groups) > 1}}


def grade(args: argparse.Namespace, book: kr.RuleBook, board: Any, nets: Iterable[str], full: Iterable[str],
          loose: Mapping[str, int], left: Mapping[str, str]) -> Grade:
    """Return what KiCad's DRC and the safety distances say of the written board, and print it.

    board: the routed one; nets: those routed; full: those complete for the router; loose: per net, the drawn pieces of
    track that lead to no pad, which KiCad counts as unconnected; left: the nets left to pours, each with what to do if
    the pour doesn't join it, which leaves the net open; "": left to it by name, so that is only told.
    """
    if args.no_drc:
        print("not checked (--no-drc): KiCad's DRC, and the safety distances with the pours filled")
        return Grade()
    creepage = bool(gap_check.beyond_nets(book, board, small=True))   # what distances() leaves to KiCad
    before = drc(args.pcb, args.out.with_name(args.out.stem + "-input.drc.json"), creepage=creepage)
    after = drc(args.out, args.out.with_suffix(".drc.json"), creepage=creepage)
    fresh = list((violations(after) - violations(before)).elements())
    new = collections.Counter(kind for kind, _places in fresh)
    print("KiCad DRC, new against the input board: " + (", ".join(f"{k} {v}" for k, v in new.most_common())
                                                        or "none"))
    if lost := uncounted(after):
        print(f"NOT ALL COUNTED: KiCad stops at some {CAP} of a kind, so new ones may be missing: {', '.join(lost)}")
    if off := ignored(after, creepage=creepage):
        notices.warn(f"the project tells KiCad's DRC to ignore {', '.join(off)}")
    still = collections.Counter({n: len(items) for n, items in unconnected(after, set(nets)).items()})
    print(f"unconnected items on routed nets: {sum(still.values())}"
          + (" (" + ", ".join(f"{n} {k}" for n, k in still.most_common()) + ")" if still else ""))
    apart = sorted(open_nets(after, args.out, set(full), loose))
    if apart:
        print(f"NOT JOINED for KiCad, though complete here: {', '.join(apart)}")
    far = distances(args.pcb, args.out, book, args.degree, left, loose)
    print("\n".join(far.lines()))
    for doubt in far.doubts():
        notices.keep(doubt)
    for net, places in far.apart.items():
        some = ", ".join(f"{p['at']} at ({p['x_mm']:.1f}, {p['y_mm']:.1f})" for p in places[:PLACES])
        print(f"NOT JOINED by its pour once filled: {net}, {len(places)} missing: {some}"
              + (f" and {len(places) - PLACES} more" if len(places) > PLACES else "")
              + (f" ({left[net]})" if left[net] else "; not counted as open: left to a pour by name"))
        if not left[net]:
            notices.keep(f"{net}, left to a pour by name, isn't joined by it: {len(places)} missing")
    failed = [word for word, wrong in (("kicad_drc", new or lost), ("not_joined", apart),
                                  ("open_nets", any(left[n] for n in far.apart)),
                                  ("safety_distances", not far.ok)) if wrong]
    return Grade(failed, fresh, far, {
        "drc": {"new_violations": dict(new), "not_all_counted": lost, "ignored": off,
                "unconnected": dict(still), "not_joined": apart},
        "distances": far.data()})


@as_exit(1)
def main(argv: list[str] | None = None) -> int:
    """Route, write the routed copy, check it (exact check, KiCad's DRC against the input, distances), report."""
    args = options(argv)
    start = time.monotonic()
    fitness.warn()
    board = load_board(args.pcb)
    inner = fitness.inner_layers(board)
    if refused := fitness.refusal(inner, args.ignore_inner_layers):
        raise SystemExit(refused)
    book = load_rules(args)
    model = load_model(board, args)
    names = sorted({p.net for p in model.pads if p.net})
    tell_unknown(names, args.poured, args.full_width, book.classes)
    planes = find_planes(names, args.plane_nets)
    zoned = {} if args.nets or args.ignore_zones else zone_nets(board, model)
    own = own_pours(zoned, {*args.poured, *planes, *matching(names, args.exclude)})
    nets = select_nets(names, default_nets(model, {*args.poured, *own}, planes), args.nets, args.exclude,
                       planes if args.planes else ())
    if args.nets and not nets:
        raise SystemExit("no net left to route: see --nets and --exclude")
    # the narrowest neck of a plane; one named in --nets is routed as a signal, at its own width
    rules = BoardRules(book, {n: args.planes or PLANE_TRACK for n in planes if args.planes or n not in nets})
    print(f"{args.pcb.name}: {len(model.pads)} pads, {len(model.obstacles)} obstacles; routing {len(nets)} nets "
          + ("on the best grid" if args.auto else f"on a {args.cell} mm grid"))
    left, drawn = left_to_pour(planes, nets), drawn_before(model, nets)
    have = {z.GetNetname() for z in pours(board)}
    planned = {ob.net for ob in model.obstacles if ob.kind == "zone"}   # those of the --reserve board
    tell_unpoured(model, {*left, *args.poured} - set(nets), have | planned)
    hint_ground(nets, planes, args.plane_nets)
    tell_no_connects(model, nets)
    necks = neck_widths(args.neck, nets, rules)

    made = route_board(model, rules, Wanted(nets, planes, necks), args)
    model = reorder(model, made.order)   # the pad numbers of the result are those of its order
    full = complete_nets(made.routes)
    tell_result(made, full, time.monotonic() - start)
    hot = warn_thin(made, rules, args)
    tell_checks(made)

    n_tracks, n_vias = write_routes(board, made.routes, rules)
    save(board, args.pcb, args.out)
    print(f"wrote {args.out} ({n_tracks} tracks, {n_vias} vias)")
    halves = set(made.part) - set(unfinished(made.part, made.planes))   # plane nets that need a pour to be whole
    if bare := sorted(halves - have):
        print(f"OPEN: {', '.join(bare)}: a pour could join the pads left, but the board has no zone of it yet")
    theirs = {n: "--ignore-zones routes the net" if n in own else ""
              for n in {*left, *own, *args.poured} - set(nets) if n in have}
    theirs |= dict.fromkeys(halves & have, "the tracks don't join them either: make its zone larger, or more of them")
    graded = grade(args, book, board, nets, full, drawn["loose"], theirs)
    failed = [word for word, wrong in (("open_nets", bare or unfinished(made.part, made.planes)),
                                       ("exact_check", made.problems)) if wrong]
    failed += [word for word in graded.failed if word not in failed]
    failed += notices.verdict(args.strict)
    if args.picture:   # first, as the report stands for a finished run
        draw(args, made, model.pads, graded.new, graded.far)
    json_report.write(args.json, "route_signals", args.pcb, failed, {
        "out": args.out.name, "left_to_pour": [*left, *own], "drawn_before": drawn,
        "cell_mm": made.cell, "order": made.order,
        "pollution_degree": args.degree, "layers_ignored": inner, "warnings": notices.told(),
        **routing_data(made, model, full, necks, hot, args.json_brief), **graded.data})
    return 1 if failed else 0
