"""Route a board on one grid, or on several and in several orders of the nets, and keep the best run."""
from __future__ import annotations

import argparse
import random
from dataclasses import dataclass, replace

from creepaware._internal import progress, tries
from creepaware._internal.board_model import Board
from creepaware._internal.net_choice import Wanted
from creepaware._internal.one_run import Attempt, Routed, attempt, cost, finish
from creepaware._internal.router_rules import BoardRules
from creepaware._internal.router_settings import Settings
from creepaware._internal.sigroute import Router

MIN_CELL, MAX_CELL = 0.02, 2.0   # mm, --cell range: finer is slower than useful, coarser misses the gaps
AUTO_CELLS = (0.2, 0.127, 0.1, 0.0635, 0.05)   # mm, --auto: the grids tried; 0.127 and 0.0635 fit inch pin spacings
AUTO_ROUNDS = 80        # --auto without --negotiate
# Memory of a run, measured on boards with 2 to 58 net profiles, with some to spare: a fixed part, bytes per grid
# cell of a layer, and per cell and net profile, without and with the history --negotiate keeps.
RUN_BYTES, CELL_BYTES, PROFILE_BYTES, HISTORY_BYTES = 0.2 * 2 ** 30, 400, 12, 24


def reorder(model: Board, seed: int) -> Board:
    """Return the model with its pads in another order, the same for the same seed; 0: as it is, by reference.

    The router settles ties by pad order, and one order can end in a much worse route than most.
    """
    if not seed:
        return model
    order = list(range(len(model.pads)))
    random.Random(seed).shuffle(order)  # noqa: S311 (a tie-break, not crypto)
    place = {old: new for new, old in enumerate(order)}
    return replace(model, obstacles=[replace(o, pad=place.get(o.pad, o.pad)) for o in model.obstacles],
                   pads=[model.pads[old] for old in order])


@dataclass(frozen=True)
class Way:
    """One way to route the board: a grid step (mm) and an order of the nets and pads (--order)."""

    cell: float
    order: int


def tell_grid(way: Way, got: tries.Outcome) -> None:
    """Print how one grid step of --auto went."""
    print(f"  {way.cell:g} mm grid: " + (got.refused or f"{got.undone} pads open, {got.seconds:.0f} s"), flush=True)


def memory(model: Board, rules: BoardRules, nets: list[str], negotiated: bool) -> float:
    """Return about how many bytes a run takes on a 1 mm grid, over RUN_BYTES.

    Asked before the runs start, it also leaves them the answers of the rules, which each would work out again.
    """
    x0, y0, x1, y1 = model.area
    profiles = Router(model, rules, Settings(cell=MAX_CELL)).profiles_for(nets)
    return (x1 - x0) * (y1 - y0) * (CELL_BYTES + (HISTORY_BYTES if negotiated else PROFILE_BYTES) * profiles)


def route_board(model: Board, rules: BoardRules, want: Wanted, args: argparse.Namespace) -> Routed:
    """Route the nets wanted as the options say: on one grid step or the best of several (--auto), then --tries."""
    rounds = args.negotiate or (AUTO_ROUNDS if args.auto else 0)

    def once(way: Way) -> Attempt:
        head = (f"{way.cell:g} mm grid: " if args.auto else "") + (f"order {way.order}: " if args.tries else "")
        progress.about(head)

        def log(line: str) -> None:
            print(head + line, flush=True)
        settings = Settings(cell=way.cell, order=way.order, tidy=not args.no_tidy, edge_room=args.edge_room)
        return attempt(reorder(model, way.order), rules, want, settings, rounds, log if args.verbose else None)

    try:
        # with necks a run may keep two routers
        per_mm2 = memory(model, rules, want.nets, bool(rounds)) * (2 if want.necks else 1)
    except ValueError as e:   # sizes no grid can hold
        raise SystemExit(f"this board can't be routed: {e}") from None
    free = tries.free_memory()

    def fitting(way: Way) -> Attempt:
        """Route one way, or raise ValueError where the memory won't hold it: a stray line far out is enough."""
        if free and size(way) > free:
            raise ValueError(f"it would take about {size(way) / 2 ** 30:.1f} GB of memory, "
                             f"{free / 2 ** 30:.1f} are free")
        return once(way)

    def size(way: Way) -> float:
        return RUN_BYTES + per_mm2 / way.cell ** 2

    def done(way: Way, made: Attempt) -> Routed:
        return replace(finish(made, reorder(model, way.order), rules, want), order=way.order)

    # a run and the way it was made, which its result has to name
    job = tries.Job(lambda way: (way, fitting(way)), lambda made: sum(made[1].left.values()),
                    lambda made: done(*made), size)
    if args.auto:
        best = tries.first_good([Way(cell, args.order) for cell in AUTO_CELLS], job, args.jobs, tell_grid)
        if best is None:
            raise SystemExit("no grid step fits this board")
        if best.left and best.left <= sum(len(r.pads) for r in best.why if r.cause == "too_narrow"):
            print("  a finer grid is unlikely to help: at each open pad fixed parts leave less room than the "
                  "rules require")
    else:
        try:
            best = done(*job.run(Way(args.cell, args.order)))
        except ValueError as e:
            raise SystemExit(f"{args.cell:g} mm grid: {e}") from None
    if not args.tries:
        return best
    job = replace(job, cost=lambda made: cost(made[1].router.routes.values(), made[1].thin))
    return other_orders(best, job, args.tries, args.jobs, rounds)


def other_orders(best: Routed, job: tries.Job[Way, tuple[Way, Attempt], Routed], count: int, jobs: int,
                 rounds: int) -> Routed:
    """Return the best of a run and of count more in other orders; stop at one that leaves only the hopeless pads.

    Of those that leave as many open, the one with the shortest tracks and fewest vias and bends is the best.
    rounds: of negotiation, to tell how the best is made again.
    """
    if best.left <= best.hopeless:
        if best.left:
            print(f"  other orders not tried: fixed parts keep all {best.left} open pads out on this grid")
        return best
    floor = best.hopeless
    print(f"  order {best.order}: {best.left} pads open"
          + (f", {floor} of them kept out by fixed parts" if floor else ""))

    def tell(way: Way, got: tries.Outcome) -> None:
        print(f"  order {way.order}: " + (got.refused or f"{got.undone + floor} pads open, {got.seconds:.0f} s"),
              flush=True)
    ways = [Way(best.cell, k) for k in range(count + 1) if k != best.order][:count]
    found = tries.first_good(ways, replace(job, undone=lambda made: max(job.undone(made) - floor, 0)), jobs, tell)
    if found is None or (found.left, found.cost) >= (best.left, best.cost):
        print(f"  no better order: kept order {best.order}")
        return best
    same = " (as many pads open, but tidier)" if found.left == best.left else ""
    print(f"  kept order {found.order}{same}; the same again: --cell {found.cell:g} --order {found.order}"
          + (f" --negotiate {rounds}" if rounds else ""))
    return found
