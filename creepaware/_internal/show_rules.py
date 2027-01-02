"""Show what a board's own rules require between two nets, and which rule does (needs pcbnew).

  python creepaware rules BOARD               # every kind of net pair a custom rule requires something of
  python creepaware rules BOARD LIVE GND      # one pair: the distances, every rule that fits, the nets' sizes
  python creepaware rules BOARD LIVE GND --json out/rules.json   # for other programs too (json_report.py)

To look at before trusting a pass: the router and the distance check read the rules the same way (kicad_rules.py), so a
rule that is missing here, or fits the wrong nets, is one they don't keep. Nothing on the board is measured.
"""
from __future__ import annotations

import argparse
import collections
import itertools
import textwrap
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from creepaware._internal import fitness, gap_check, json_report, notices
from creepaware._internal import kicad_rules as kr
from creepaware._internal.board_files import load_board
from creepaware._internal.errors import as_exit
from creepaware._internal.kicad import board as kb
from creepaware._internal.net_choice import find

WHAT = {"clearance": "through the air", "creepage": "along the surface"}   # the distances between nets


@dataclass(frozen=True)
class Fit:
    """A custom rule that fits some copper of two nets: its distance, and where it fits, "" for all copper."""

    rule: str
    kind: str
    mm: float
    where: str = ""

    def data(self) -> dict[str, object]:
        """Return the rule for the JSON report."""
        return {"rule": self.rule, "constraint": self.kind, "min_mm": self.mm, "only_for": self.where or None}


@dataclass(frozen=True)
class Asked:
    """What the rules ask between two nets, in mm, and what sets it; creepage 0: no rule asks any."""

    clearance: float
    clearance_from: str
    creepage: float
    creepage_from: str
    fits: tuple[Fit, ...]


def _copper(a: str, b: str) -> Iterator[tuple[str, kr.Item, kr.Item, str]]:
    """Yield every kind of copper of two nets on both layers: (what it is, one item, the other, layer)."""
    for layer in kr.COPPER_LAYERS:
        for x, y in itertools.product(gap_check.KINDS, repeat=2):
            yield f"{x}/{y} on {layer}", kr.Item(a, x), kr.Item(b, y), layer


def _fitting(book: kr.RuleBook, one: kr.Item, two: kr.Item, layer: str) -> set[int]:
    """Return which rules (their numbers in the file) with a distance between nets fit two items, either way round."""
    fits = {id(r) for pair in ((one, two), (two, one)) for r in book.matching(*pair, layer)}
    return {k for k, r in enumerate(book.rules) if id(r) in fits and WHAT.keys() & r.mins.keys()}


def ask(book: kr.RuleBook, a: str, b: str, parts: Mapping[str, Collection[str]] | None = None) -> Asked:
    """Return what the rules ask between nets a and b: the most for any copper of theirs, on either layer.

    parts: the nets of each part on the board; a rule that fits only pads of some parts on these nets is listed, but
    doesn't count in the distances.
    """
    places = list(_copper(a, b))
    where: dict[int, list[str]] = collections.defaultdict(list)
    for what, one, two, layer in places:
        for k in _fitting(book, one, two, layer):
            where[k].append(what)
    clearance, air_from = max(((book.clearance(one, two, layer), book.clearance_source(one, two, layer))
                               for _what, one, two, layer in places), key=lambda asked: asked[0])
    creepage = max(book.creepage(one, two, layer) for _what, one, two, layer in places)

    fits = [(k, _where(found, len(places))) for k, found in where.items()]
    named: dict[int, dict[str, None]] = collections.defaultdict(dict)   # rule -> the parts it is for, in order
    for ref, nets in (parts or {}).items():
        if not book.names_part(ref):
            continue
        pads = [(x, y) for x, y in ((ref, ref), (ref, ""), ("", ref)) if (not x or a in nets) and (not y or b in nets)]
        for (x, y), layer in itertools.product(pads, kr.COPPER_LAYERS):
            for k in _fitting(book, kr.Item(a, "Pad", x), kr.Item(b, "Pad", y), layer) - where.keys():
                named[k][ref] = None
    fits += [(k, "pads of " + ", ".join(found)) for k, found in named.items()]

    along_from = next((f"rule '{book.rules[k].name}'" for k in sorted(where)
                       if book.rules[k].mins.get("creepage") == creepage), "no rule requires any")
    return Asked(clearance, air_from.removeprefix("clearance "), creepage, along_from,
                 tuple(Fit(book.rules[k].name, kind, mm, what) for k, what in sorted(fits)
                       for kind, mm in book.rules[k].mins.items() if kind in WHAT))


def _where(found: list[str], every: int) -> str:
    """Return the copper a rule fits in words, "" when it is all of it."""
    if len(found) == every:
        return ""
    return ", ".join(found[:4]) + (f" and {len(found) - 4} more" if len(found) > 4 else "")


def groups(book: kr.RuleBook, nets: Sequence[str]) -> list[tuple[Asked, list[tuple[str, str]]]]:
    """Return the net pairs a custom rule requires something of, by what is asked, the largest creepage first."""
    known: dict[tuple[str, str], Asked] = {}   # nets no rule can tell apart share an answer
    pairs: dict[Asked, list[tuple[str, str]]] = collections.defaultdict(list)   # by the distances and what sets them
    fits: dict[Asked, dict[Fit, None]] = collections.defaultdict(dict)          # every rule behind them, in order
    for a, b in itertools.combinations(sorted(nets), 2):
        key = book.alias(a), book.alias(b)
        if key not in known:
            known[key] = ask(book, a, b)
        alike = replace(known[key], fits=())
        pairs[alike].append((a, b))
        fits[alike].update(dict.fromkeys(known[key].fits))
    out = [(replace(alike, fits=tuple(fits[alike])), found) for alike, found in pairs.items() if fits[alike]]
    return sorted(out, key=lambda g: (-g[0].creepage, -g[0].clearance, g[1]))


def by_class(book: kr.RuleBook, nets: Iterable[str]) -> dict[str, list[str]]:
    """Return the nets by the net classes they are in, "Default" for those in no other; every class of the board."""
    out: dict[str, list[str]] = {name: [] for name in sorted(book.classes) if name != "Default"}
    for net in sorted(nets):
        out.setdefault(gap_check.class_of(book, net), []).append(net)
    shared = {name for label in out if label not in book.classes for name in label.split(", ")}
    return {label: found for label, found in out.items() if found or label not in shared}


def class_lines(classes: Mapping[str, Sequence[str]]) -> list[str]:
    """Return by_class() as text."""
    out = ["net classes and their nets; one in the wrong class keeps the wrong distances:"]
    for label, nets in classes.items():
        head = f"  {label} (no class given)" if label == "Default" else f"  {label}"
        out += textwrap.wrap(f"{head}: {', '.join(nets) or 'no net of the board'}", 118, subsequent_indent="    ",
                             break_long_words=False, break_on_hyphens=False)
    return out


def pair_lines(book: kr.RuleBook, a: str, b: str, got: Asked) -> list[str]:
    """Return what is asked between two nets as text."""
    out = [f"{a} to {b}:",
           f"  clearance {got.clearance:g} mm, {WHAT['clearance']}: {got.clearance_from}",
           (f"  creepage {got.creepage:g} mm, {WHAT['creepage']}: {got.creepage_from}" if got.creepage
            else f"  creepage: {got.creepage_from}")]
    if got.fits:
        out.append("custom rules that fit, in the order of the file:")
        out += [f"  '{f.rule}': {f.kind} {f.mm:g} mm" + (f", only {f.where}" if f.where else "") for f in got.fits]
    for kind in WHAT:
        if len({f.mm for f in got.fits if f.kind == kind and not f.where.startswith("pads of ")}) > 1:
            out.append(f"  several require a {kind}: " + (
                "the last that fits copper decides, as in KiCad" if kind == "clearance" else
                "the largest counts here, KiCad takes the last that fits"))
    if got.creepage < gap_check.TINY and got.clearance < gap_check.LEAST:
        out.append(f"the distance check leaves this pair out: no creepage and under {gap_check.LEAST:g} mm clearance "
                   "(clearance between two pours is measured all the same)")
    for net in (a, b):
        dia, drill = book.via(net)
        out.append(f"{net}: net class {', '.join(book.net_classes(net))}; track {book.width(net):g} mm, "
                   f"via {dia:g} mm with a {drill:g} mm hole")
    return out


@as_exit(2)
def main(argv: list[str] | None = None) -> int:
    """Print what the rules ask of one pair of nets, or of every pair a custom rule fits."""
    ap = argparse.ArgumentParser(
        prog="creepaware rules", usage="%(prog)s BOARD [NET NET] [--json FILE]",
        description="Show which distances a board's own rules require between two nets, and which rule does. Look at "
        "this before you trust a pass. Nothing on the board is measured.")
    ap.add_argument("pcb", type=Path, metavar="BOARD",
                    help="the board; its .kicad_pro and .kicad_dru are read from beside it")
    ap.add_argument("nets", nargs="*", metavar="NET", help="two nets; without them: each net class with its nets, and "
                    "every kind of pair a custom rule fits. Before a name that starts with a minus put --: "
                    "rules BOARD -- -HV GND")
    ap.add_argument("--json", type=json_report.json_file, metavar="FILE",
                    help="write the result for other programs too")
    args, unknown = ap.parse_known_args(argv)
    if unknown:
        ap.error(f"no option {' '.join(unknown)}; before a net whose name starts with a minus put --: "
                 "rules BOARD -- -HV GND")
    json_report.begin(args.json, "show_rules", args.pcb)
    if len(args.nets) not in (0, 2):
        ap.error("name two nets, or none")
    if not args.pcb.is_file():
        ap.error(f"no such board: {args.pcb}")
    fitness.warn()
    book, board = gap_check.read_rules(args.pcb), load_board(args.pcb)
    nets = sorted(gap_check.nets_of(board))
    parts: dict[str, set[str]] = {}
    for part in sorted(kb.parts(board), key=lambda part: part.name):
        parts.setdefault(part.ref, set()).update(pad.net for pad in part.pads)
    classes: dict[str, list[str]] = {}
    if args.nets:
        a, b = (find(n, nets) for n in args.nets)
        if a == b:
            ap.error(f"{a} is one net: name two")
        shown = [(ask(book, a, b, parts), [(a, b)])]
        print("\n".join(pair_lines(book, a, b, shown[0][0])))
    else:
        shown = groups(book, nets)
        print(f"{args.pcb.name}: {len(book.rules)} custom rules, {len(nets)} nets")
        print("clearance of the net classes: " + ", ".join(
            f"{name} {c.clearance:g} mm" for name, c in book.classes.items() if "clearance" not in c.left_out))
        classes = by_class(book, nets)
        print("\n".join(class_lines(classes)))
        for got, pairs in shown:
            along = f"creepage {got.creepage:g} mm ({got.creepage_from})" if got.creepage else "no creepage"
            print(f"{along}, clearance {got.clearance:g} mm "
                  f"({got.clearance_from}): {len(pairs)} net pairs, as {' / '.join(pairs[0])}")
        print("every other pair keeps the clearance of its net classes" if shown else
              "no custom rule requires a distance between two nets: every pair keeps the clearance of its net classes")
        unused = [r.name for r in book.rules if WHAT.keys() & r.mins.keys()
                  and not any(f.rule == r.name for got, _ in shown for f in got.fits)]
        if unused:
            print(f"rules that fit no two nets as such (a part's own, or none here): {', '.join(unused)}")
    json_report.write(args.json, "show_rules", args.pcb, [], {"pairs": [
        {"nets": pairs[0], "net_pairs": len(pairs), "clearance_mm": got.clearance, "clearance_from": got.clearance_from,
         "creepage_mm": got.creepage, "creepage_from": got.creepage_from if got.creepage else None,
         "rules": [f.data() for f in got.fits]} for got, pairs in shown], "net_classes": classes or None,
        "warnings": notices.told()})
    return 0
