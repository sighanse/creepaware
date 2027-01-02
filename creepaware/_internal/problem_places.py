"""Gather the places that the checks of a routed or poured board complain of, to draw or mark them (picture.py)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from creepaware._internal import picture
from creepaware._internal.final_checks import Distances


def found(far: Distances | None, new: Iterable[tuple[str, Any]], apart: Mapping[str, Iterable[Mapping[str, Any]]],
          more: Iterable[picture.Problem] = ()) -> list[picture.Problem]:
    """Return every place to show, what was so before the run last.

    far: the safety distances, None where they weren't measured; new: KiCad's violations as final_checks.Drc.fresh has
    them; apart: {net: places not joined} as open_nets() tells them; more: what the command itself found.
    """
    shown = [picture.of_gap(g, "Too close, pours filled") for g in (far.new if far else [])]
    shown += [picture.Problem("KiCad DRC, new", kind, *places[0]) for kind, places in new if places]
    shown += [picture.Problem(f"Not joined: {net}", str(p["at"]), p["x_mm"], p["y_mm"], nets=(net,))
              for net, places in apart.items() for p in places]
    return [*shown, *more, *(picture.of_gap(g, "Too close before") for g in (far.before if far else []))]
