"""Areas and the geometry done with them, by one of two libraries that must give the same answers.

KiCad's own (kicad/shapes.py) is used unless CREEPAWARE_GEOMETRY=pyclipper asks for the other (own_areas.py), which
needs no pcbnew: KiCad 11 no longer has that. Only then is pyclipper loaded, so nobody has to install it. The choice is
made once, when this module is first imported, and a library that is asked for but missing stops the run: to measure
with the other one without a word could hide a difference.
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from creepaware._internal.errors import BoardError

CHOICE = "CREEPAWARE_GEOMETRY"
KICAD, PYCLIPPER = "kicad", "pyclipper"
USED = os.environ.get(CHOICE) or KICAD

if USED not in {KICAD, PYCLIPPER}:
    raise BoardError(f"{CHOICE} is {USED!r}: it can be {KICAD} or {PYCLIPPER}, or left out")

if TYPE_CHECKING or USED == KICAD:   # test_own_areas.py compares the two: names, arguments and answers
    from creepaware._internal.kicad.shapes import FINE, Area, Bounds, Ring, piece_of, polygon, rectangle, side_by_side
else:
    try:
        import pyclipper as _pyclipper  # noqa: F401 (asked for here, where its absence can be explained)
    except ImportError as e:
        raise BoardError(f"{CHOICE}={PYCLIPPER} needs the Python package pyclipper, which doesn't load here ({e}). "
                         "Ubuntu and Debian: sudo apt install python3-pyclipper. Elsewhere, with the Python that runs "
                         f"creepaware: python -m pip install pyclipper. Or leave {CHOICE} out: KiCad's geometry is "
                         "used then, and nothing has to be installed") from e
    from creepaware._internal.own_areas import (
        FINE,
        Area,
        Bounds,
        Ring,
        piece_of,
        polygon,
        rectangle,
        side_by_side,
    )

__all__ = ["CHOICE", "FINE", "KICAD", "PYCLIPPER", "USED", "Area", "Bounds", "Ring", "note", "piece_of", "polygon",
           "rectangle", "side_by_side"]


def note() -> str:
    """Return what to tell the user about the geometry in use, "" for KiCad's."""
    return "" if USED == KICAD else f"geometry by {USED}, on trial, not by KiCad ({CHOICE})"
