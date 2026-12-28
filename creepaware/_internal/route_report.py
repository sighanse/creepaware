"""Say what became of a run: on the screen, in the JSON report and as a picture."""
from __future__ import annotations

import argparse
import collections
import textwrap
from collections.abc import Iterable
from typing import Any

from creepaware._internal import board_copper, explain, picture
from creepaware._internal.board_files import FILLED, load_board
from creepaware._internal.board_model import Board, Pad, Route, islands
from creepaware._internal.final_checks import Distances
from creepaware._internal.one_run import Routed, track_length


def drawn_before(model: Board, nets: list[str]) -> dict[str, Any]:
    """Return which nets to route the board's own tracks complete, or lead to some pads of, and say so.

    Also {net: pieces of track on the board that lead to no pad}: KiCad calls each of them unconnected.
    """
    count = collections.Counter(p.net for p in model.pads)
    most: dict[str, int] = {}
    loose: collections.Counter[str] = collections.Counter()
    for isl in islands(model):
        net = isl.laid[0].net
        if isl.pads:
            most[net] = max(most.get(net, 0), len(isl.pads))
        else:
            loose[net] += 1
    whole = [n for n in nets if most.get(n) == count[n]]
    some = [n for n in nets if n in most and n not in whole]
    if whole or some:
        print(f"tracks already on the board: {len(whole)} of the nets are complete with them, {len(some)} have some; "
              "they stay as they are")
    if loose:
        print("loose pieces of track on the board, leading to no pad: "
              + ", ".join(f"{n} {k}" for n, k in sorted(loose.items())))
    return {"complete": whole, "partly": some, "loose": dict(loose)}


def tell_why(why: list[explain.Reason], left_out: int) -> None:
    """Print why pads are open; left_out: how many were not looked into."""
    if why:
        print("why they stay open" + (f" ({left_out} more pads not looked into)" if left_out else "") + ":")
    for reason in why:
        print(textwrap.indent(reason.text(), "  "))


def net_report(route: Route, pads: list[Pad], why: list[explain.Reason],
               brief: bool = False) -> dict[str, object]:
    """Return what became of one net, for the JSON report; why: the reasons of all nets; brief: without their text."""
    reasons = [r.data() for r in why if r.net == route.net]
    if brief:
        reasons = [{k: v for k, v in r.items() if k != "text"} for r in reasons]
    return {"complete": not route.open and len(route.joined) > 1,
            "open_pads": [explain.pad_name(pads[i]) for i in route.open],
            "why": reasons,
            "segments": len(route.tracks), "vias": len(route.vias), "length_mm": round(track_length(route), 3)}


def open_places(why: Iterable[explain.Reason], pads: Iterable[Pad]) -> list[picture.Problem]:
    """Return where to look for each open pad: the tight places, else the tracks in the way, else the pads."""
    at = {explain.pad_name(p): p for p in pads}
    out = []
    for reason in why:
        title = f"Open: {reason.net}, {', '.join(reason.pads)}"
        text = reason.text()
        if reason.spots:
            advice = "".join("\ntry: " + a for a in reason.advice)
            out += [picture.Problem(title, f"{reason.cause}: {s.text()}{advice}", s.x, s.y,
                                    s.layer if s.mover == "track" else None, s.need / len(s.between), (reason.net,))
                    for s in reason.spots]
        elif reason.nets_in_way:
            out += [picture.Problem(title, text, n.x, n.y,
                                    explain.SIDES.index(n.side) if n.side in explain.SIDES else None, 0.0,
                                    (reason.net, n.net)) for n in reason.nets_in_way]
        else:
            out += [picture.Problem(title, text, at[p].x, at[p].y, None, 0.0, (reason.net,)) for p in reason.pads]
    return out


def draw(args: argparse.Namespace, made: Routed, pads: list[Pad], new: Iterable[tuple[str, Any]],
         far: Distances | None) -> None:
    """Draw the routed board (pours filled, where that was done) with every problem of the run."""
    copy = args.out.with_name(args.out.stem + FILLED)
    board = load_board(copy if far and not far.skipped and not far.failed else args.out)
    shown = [picture.of_gap(g, "Too close, pours filled") for g in (far.new if far else [])]
    shown += [picture.Problem("Too close, exact check", str(p), p.x, p.y, p.layer, p.need, p.nets)
              for p in made.problems]
    shown += [picture.Problem("KiCad DRC, new", kind, *places[0]) for kind, places in new if places]
    shown += open_places(made.why, pads)
    shown += [picture.of_gap(g, "Too close before routing") for g in (far.before if far else [])]
    full = [z for z in board_copper.zones_of(board) if board_copper.filled(*z)]
    picture.write(args.picture, picture.draw(board, f"{args.pcb.name}, routed", shown, full))
