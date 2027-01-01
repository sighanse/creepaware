"""KiCad's polygons as the areas the package works with, and back, whichever library those are of (areas.py)."""
from __future__ import annotations

from typing import Any

from creepaware._internal import areas
from creepaware._internal.areas import Area
from creepaware._internal.kicad import shapes


def taken(raw: Any) -> Area:
    """Return a pcbnew.SHAPE_POLY_SET, which nobody changes afterwards, as an area."""
    area = shapes.Area(raw)
    return area if areas.USED == areas.KICAD else areas.side_by_side(map(areas.piece_of, area.parts))


def given(area: Area) -> Any:
    """Return an area as a pcbnew.SHAPE_POLY_SET, which the caller must not change."""
    if areas.USED == areas.KICAD:
        return area.raw
    return shapes.side_by_side(map(shapes.piece_of, area.parts)).raw
