"""What a routing run may be tuned with (standard library only)."""
from __future__ import annotations

import math
from dataclasses import dataclass

from creepaware._internal import sigsearch
from creepaware._internal.board_model import LAYERS
from creepaware._internal.grid import DIRS, SQRT2


@dataclass(frozen=True)
class Settings:
    """What a routing run may be tuned with; the defaults suit a hand-soldered two-layer board. Costs are mm of track.

    Negotiated congestion (Router.negotiate, after PathFinder, McMurchie & Ebeling 1995): in each round every net may
    cross other nets' keep-outs at a price, price_start per other net and cell, growing by price_growth a round; a
    cell still fought over after a round gets history_step more lasting cost.
    """

    cell: float = 0.2                               # mm, grid step: finer finds more ways and takes longer
    layer_cost: tuple[float, float] = (1.0, 1.2)    # per mm on the top and the bottom layer
    turn_cost: float = 0.4                          # per 45 deg of direction change
    via_cost: float = 6.0                           # per via
    soft_cost: float = 25.0      # for entering a cell blocked only by another net's track (rip-up probe)
    max_expand: int | None = None   # A* states expanded per connection before giving up; None: BlockedCells.limit
    rounds: int = 24             # of negotiation, at most: it stops at the first round with no conflict
    price_start: float = 0.5
    price_growth: float = 1.7
    history_step: float = 0.3
    escape_mm: float = 3.0       # longest stub out of a tight pin
    roomy: int = 400             # cells a pad must reach on its layer (16 mm2 at 0.2 mm) not to count as walled in
    start_tries: int = 3         # pads route_net tries as a net's start when the first joins nothing (walled in)
    rip_max: int = 3             # nets ripped at once for one failing net
    rips_per_net: int = 2        # times one net may be ripped
    edge_room: float = 0.0       # mm beside the board's edge where a track costs more, to leave room for a pour
    edge_cost: float = 3.0       # more per mm of track there
    tidy: bool = True            # whether a finished run is tidied (tidy.py)
    order: int = 0               # 0: nets with the shortest span first; any other number: another order, see stretch()

    def __post_init__(self) -> None:
        """Raise ValueError, naming the setting, for a value no search can work with."""
        if len(self.layer_cost) != len(LAYERS):
            raise ValueError(f"layer_cost {self.layer_cost}: one cost per layer, {len(LAYERS)} in all")
        for name, value, least in (
                ("cell", self.cell, None), *(("layer_cost", c, None) for c in self.layer_cost),
                ("turn_cost", self.turn_cost, 0), ("via_cost", self.via_cost, 0), ("soft_cost", self.soft_cost, 0),
                ("price_start", self.price_start, 0), ("price_growth", self.price_growth, 1),
                ("history_step", self.history_step, 0), ("escape_mm", self.escape_mm, 0),
                ("edge_room", self.edge_room, 0), ("edge_cost", self.edge_cost, 0),
                ("max_expand", 1 if self.max_expand is None else self.max_expand, 1),
                ("rounds", self.rounds, 0), ("roomy", self.roomy, 1),
                ("start_tries", self.start_tries, 1), ("rip_max", self.rip_max, 0),
                ("rips_per_net", self.rips_per_net, 0)):
            if not math.isfinite(value) or (value <= 0 if least is None else value < least):
                raise ValueError(f"{name} {value}: must be {'over 0' if least is None else f'{least} or more'}")


DEFAULTS = Settings()


def cost_tables(use: Settings) -> sigsearch.Costs:
    """Return the costs of a search with these settings: one table for the Python and the C version."""
    return sigsearch.Costs(
        step=[[use.cell * (SQRT2 if dx and dy else 1.0) * use.layer_cost[layer] for dx, dy in DIRS]
              for layer in LAYERS],
        turn=[use.turn_cost * min(k, 8 - k) for k in range(8)], via=use.via_cost, hcell=use.cell * min(use.layer_cost))
