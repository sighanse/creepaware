"""Measure the safety distances of a filled board: the command "creepaware check" (needs pcbnew).

  python creepaware check BOARD           # any filled board; a big one takes some seconds
  python creepaware check                 # the board named in creepaware.toml (board_settings.py)
  python creepaware check BOARD --fill    # the zones filled anew first, in a copy
  python creepaware check BOARD --json out/gaps.json   # the result for other programs too (json_report.py)
  python creepaware check BOARD --pollution-degree 3   # dust and damp: a slot counts from 1.5 mm, not 1
  python creepaware check BOARD --picture out/gaps.svg # the board and each place too close, drawn (picture.py)
  python creepaware check BOARD --mark out/marked.kicad_pcb   # each place marked in a copy, for KiCad (marked_copy.py)
  python creepaware check BOARD LINE GND  # only how near these two nets come, and what is asked
  python creepaware check BOARD --distances out/distances.md   # the nearest places too, where all is well
  python creepaware check BOARD --drc     # KiCad's DRC as well, and one verdict on both (kicad_verdict.py)
  python creepaware check BOARD --fill --drc --strict   # for automatic checks: any warning fails the run

gap_check.py measures. Exit 1 on a gap too small or a fault KiCad's DRC finds (--drc), 2 on a board it can't judge, such
as one with more than two copper layers (fitness.py).
"""
from __future__ import annotations

import argparse
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creepaware._internal import board_copper as bc
from creepaware._internal import (
    board_settings,
    distance_table,
    fitness,
    gap_check,
    json_report,
    kicad_verdict,
    marked_copy,
    nearest,
    notices,
    picture,
    progress,
    show_rules,
)
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_files import load_board
from creepaware._internal.errors import BoardError, as_exit
from creepaware._internal.kicad import board as kb
from creepaware._internal.net_choice import find


@dataclass(frozen=True)
class Input:
    """A board as it is measured."""

    board: Any                  # pcbnew.BOARD
    book: kr.RuleBook
    zones: bc.Zones | None      # see board_copper.copper_of()
    inner: list[str]            # copper layers left out on demand
    pours: str                  # how the copper zones were filled
    file: Path                  # the board itself, or the copy that was filled
    said: dict[str, Any] | None   # KiCad's DRC report of the fill, creepage left out


def options(argv: list[str] | None) -> argparse.Namespace:
    """Return the command line's options, checked; stop on a wrong one."""
    ap = argparse.ArgumentParser(
        prog="creepaware check", usage="%(prog)s BOARD [NET NET] [options]",
        description="Measure creepage and clearance between the nets of a finished board, and compare them with what "
        "the board's own rules require. The board itself is never changed.")
    try:
        own = board_settings.load("check")
    except ValueError as e:
        raise BoardError(str(e)) from None
    ap.add_argument("pcb", type=Path, nargs="?" if own.pcb else None, default=own.pcb,
                    metavar="BOARD", help="the board, its copper zones filled"
                    + (f" (default: {str(own.pcb).replace('%', '%%')})" if own.pcb else ""))
    ap.add_argument("nets", nargs="*", metavar="NET", help="two nets: only how near they come. The board must be named "
                    "then. Before a name that starts with a minus put --: check BOARD -- -HV GND")
    what = ap.add_argument_group("what is checked")
    what.add_argument("--fill", action="store_true", help="fill the copper zones anew before measuring, in a copy "
                      "(kicad-cli); without it they are taken as they were last filled and saved")
    kicad_verdict.add_option(what)
    notices.add_option(what)
    board_settings.add_degree(what, own.degree)
    fitness.add_option(what)
    results = ap.add_argument_group("results")
    marked_copy.add_option(results)
    results.add_argument("--overwrite", action="store_true", help="let --mark replace a board from an earlier run "
                         "outside out/")
    picture.add_option(results)
    distance_table.add_option(results)
    json_report.add_options(results, "accepted gaps, the way between two nets and KiCad's warnings")
    args = ap.parse_args(argv)
    json_report.begin(args.json, "gap_check", args.pcb)
    json_report.clear(args.picture)
    json_report.clear(args.distances)
    json_report.check_options(ap, args)
    if len(args.nets) not in (0, 2):
        ap.error("name two nets after the board, or none")
    if args.nets and (args.picture or args.mark or args.distances or args.drc):
        ap.error("--picture, --mark, --distances and --drc are about the whole board: leave the two nets out")
    if not args.pcb.is_file():
        raise BoardError(f"no such board: {args.pcb}")
    if args.overwrite and not args.mark:
        ap.error("--overwrite needs --mark FILE.kicad_pcb")
    marked_copy.begin(args, [args.pcb])
    return args


def read(args: argparse.Namespace, folder: Path) -> Input:
    """Return the board and its rules, with --fill of a filled copy in folder; stop on a board that can't be judged."""
    fitness.warn()
    book = gap_check.read_rules(args.pcb) if args.nets else gap_check.rules_of(args.pcb)
    board = load_board(args.pcb)
    inner = kb.inner_layers(board)
    if why := fitness.refusal(inner, args.ignore_inner_layers):
        raise BoardError(why)
    zones, pours = None, "none"
    file, said = args.pcb, None
    if args.fill:
        board, zones, said = gap_check.filled_copy(args.pcb, folder)
        file = folder / args.pcb.name
        print("zones filled anew in a copy; the board file is as it was")
        pours = "filled anew in a copy"
    elif any(zone.filled(layer) for zone, layer in bc.zones_of(board)):
        print("pours measured as they were last filled and saved; after a change of rules or parts use --fill")
        pours = "as they were last filled and saved"
    return Input(board, book, zones, inner, pours, file, said)


def one_pair(args: argparse.Namespace, got: Input) -> int:
    """Print how near two nets come; exit 1 when that is closer than asked."""
    nets = sorted(gap_check.nets_of(got.board))
    a, b = (find(n, nets) for n in args.nets)
    if a == b:
        raise BoardError(f"{a} is one net: name two")
    ways = nearest.pair(gap_check.Ruler(got.board, got.book, got.zones, args.degree), a, b)
    how = gap_check.method_of(got.board, args.degree)
    print(f"{a} / {b} on {args.pcb.name}:", *(line for way in ways for line in way.lines()), sep="\n")
    print("only this pair was measured: no verdict on the board")
    print(how.text())
    close = [g for way in ways for g in way.close]
    failed = (["too_close"] if close else []) + notices.verdict(args.strict)
    json_report.write(args.json, "gap_check", args.pcb, failed, {
        "only_pair": [a, b], **{way.kind: way.data() for way in ways}, "too_close": len(close),
        "layers_ignored": got.inner, "warnings": notices.told(), "measuring": how.data(), "filled_anew": args.fill,
        "gaps": [gap_check.data(g, args.json_brief) for way in ways
                 for g in (*way.close, *(() if args.json_brief else way.accepted))]})
    return 1 if failed else 0


def judge(args: argparse.Namespace, got: Input,
          ruler: gap_check.Ruler) -> tuple[list[gap_check.Gap], kicad_verdict.Verdict | None]:
    """Return the gaps that are too small and, with --drc, what KiCad says of the same board."""
    def gaps() -> list[gap_check.Gap]:
        return gap_check.tell_apart(gap_check.gaps_of(ruler), args.pcb, got.book, args.degree)

    if not args.drc:
        return gaps(), None
    creepage = bool(gap_check.beyond_nets(got.book, got.board, small=True))   # what is left to KiCad
    if got.said is not None and not creepage:   # KiCad said it when it filled the zones
        return gaps(), kicad_verdict.Verdict.of(got.said, creepage=False)
    with kicad_verdict.alongside(got.file, creepage=creepage) as verdict:
        return gaps(), verdict()


def to_show(gaps: Sequence[gap_check.Gap], kicad: kicad_verdict.Verdict | None) -> list[picture.Problem]:
    """Return every place to draw or mark, those a track or pour can mend first."""
    bad = [g for g in gaps if not g.part]
    shown = [picture.of_gap(g, "Too close") for g in bad if not g.without_tracks]
    shown += [picture.of_gap(g, "Too close, also without tracks and pours") for g in bad if g.without_tracks]
    faults = kicad.errors if kicad else []
    shown += [picture.Problem(f"KiCad's DRC, {f.kind}", f.text, f.x, f.y)
              for f in faults if f.x is not None and f.y is not None]
    return shown + [picture.of_gap(g, "Accepted") for g in gaps if g.part]


def whole_board(args: argparse.Namespace, got: Input) -> int:
    """Print the gaps that are too small and the tally; exit 1 when one is not accepted."""
    ruler = gap_check.Ruler(got.board, got.book, got.zones, args.degree)
    gaps, kicad = judge(args, got, ruler)
    how = gap_check.method_of(got.board, args.degree)
    idle = gap_check.idle_rules(got.book, got.board)
    for note in gap_check.notes(got.book, got.board, idle):
        notices.warn(note, "rules")
    bad = [g for g in gaps if not g.part]
    for g in gaps:
        print(gap_check.line(g))
    todo = gap_check.pairs(got.book, gap_check.nets_of(got.board))
    print(f"{args.pcb.name}: {len(todo)} net pairs with a creepage rule measured, "
          f"{len(bad)} place(s) too close" + (" (x, y: as KiCad shows them, mm)" if gaps else ""))
    if parts := sum(bool(g.without_tracks) for g in bad):
        print(f"{parts} of them also without tracks and pours: the parts, or drawings on copper, are too close")
    print(how.text())
    if kicad:
        kicad.tell()
    failed = (["too_close"] if bad else []) + (["kicad_drc"] if kicad and kicad.failed else [])
    failed += notices.verdict(args.strict)
    if args.picture:   # these first, as the report stands for a finished run
        picture.write(args.picture, picture.draw(got.board, f"{args.pcb.name}: safety distances",
                                                 to_show(gaps, kicad), got.zones))
    if args.mark:
        marked_copy.write(got.file, args.pcb, args.mark, to_show(gaps, kicad), "check", failed)
    rows: list[nearest.Row] = []
    if args.distances:
        progress.say("looking for the nearest places that are far enough", stage=True)
        rows = nearest.table(ruler, gaps)
        classes = show_rules.by_class(got.book, gap_check.nets_of(got.board))
        args.distances.parent.mkdir(parents=True, exist_ok=True)
        args.distances.write_text(distance_table.text(args.pcb, rows, gaps, how, classes, notices.told(), got.pours),
                                  encoding="utf-8")
        print(f"wrote {args.distances}")
    json_report.write(args.json, "gap_check", args.pcb, failed, {
        "pairs_measured": len(todo), "least_clearance_mm": gap_check.LEAST,
        "too_close": len(bad), "accepted": len(gaps) - len(bad),
        "layers_ignored": got.inner, "rules_idle": idle, "warnings": notices.told(), "measuring": how.data(),
        "brief": args.json_brief, "filled_anew": args.fill,
        "gaps": [gap_check.data(g, args.json_brief) for g in (bad if args.json_brief else gaps)],
        **({"drc": kicad.data(args.json_brief)} if kicad else {}),
        **({"nearest": [r.data() for r in rows]} if args.distances else {})})
    if kicad:
        print("verdict on both: " + ("nothing wrong found" if not failed else "FAILED, " + ", ".join(
            {"too_close": f"{len(bad)} place(s) too close", "kicad_drc": "KiCad's DRC", "warnings": "warnings"}[word]
            for word in failed)))
    return 1 if failed else 0


@as_exit(2)
def main(argv: list[str] | None = None) -> int:
    """Measure a board, or two of its nets."""
    args = options(argv)
    with tempfile.TemporaryDirectory() as folder:
        got = read(args, Path(folder))
        return one_pair(args, got) if args.nets else whole_board(args, got)
