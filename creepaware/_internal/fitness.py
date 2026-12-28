"""Say when a board or this computer is outside what these tools were made for and tried on."""
from __future__ import annotations

import argparse
import sys
from typing import Any

from creepaware._internal import notices

KICAD = 10          # the major version the tools are tried with
TRIED_ON = "linux"  # sys.platform
IGNORE = "--ignore-inner-layers"


def add_option(ap: argparse.ArgumentParser) -> None:
    """Add the option that lets a board with inner copper layers through."""
    ap.add_argument(IGNORE, action="store_true", help="take a board with more than two copper layers all the same, "
                    "as if its inner layers were empty: a via may then hit copper there, and no distance is measured")


def caution(version: str) -> str:
    """Return a warning when the KiCad version (as "10.0") is not the one tried, else ""; it stops no run."""
    if version.split(".", 1)[0] == str(KICAD):
        return ""
    return f"this is KiCad {version}, and only KiCad {KICAD} is tried: check the result with care"


def warn() -> None:
    """Say what on this computer hasn't been tried."""
    import pcbnew
    if text := caution(pcbnew.GetMajorMinorVersion()):
        notices.warn(text)
    if sys.platform != TRIED_ON:   # a note: as a warning, --strict could never pass there
        print("note: tried on Linux only so far", file=sys.stderr)


def inner_layers(board: Any) -> list[str]:
    """Return the names of a board's inner copper layers."""
    import pcbnew
    return [board.GetLayerName(x) for x in board.GetEnabledLayers().CuStack() if x not in (pcbnew.F_Cu, pcbnew.B_Cu)]


def refusal(inner: list[str], ignore: bool) -> str:
    """Return why a board with these inner layers is refused, "" when it isn't; with ignore, warn instead."""
    if not inner:
        return ""
    if ignore:
        notices.warn(f"inner copper layers not looked at ({IGNORE}): {', '.join(inner)}. A via may hit copper there, "
                     "and no distance to it is measured")
        return ""
    return (f"this board has {len(inner) + 2} copper layers ({', '.join(inner)} inside); these tools see only the top "
            f"and the bottom. {IGNORE} takes it all the same")
