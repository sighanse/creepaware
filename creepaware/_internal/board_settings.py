"""Read creepaware.toml: the defaults a project gives the board tools (route_signals.py, gap_check.py).

The file is optional and lies beside this folder. It has a table per command and one for both;
paths in it start at its own folder:
  [board]
  pollution_degree = 2                    # --pollution-degree of both commands: 1, 2 or 3
  [route]
  pcb = "out/my-board.kicad_pcb"          # --pcb
  out = "out/my-board-routed.kicad_pcb"   # --out
  poured = ["GND", "+48V"]                # --poured: nets left to power pours, not routed as tracks
  plane_nets = ["/GND"]                   # --plane-nets: nets of a ground plane, instead of GND
  full_width = ["Mains", "+48V"]          # --full-width: nets or net classes that carry current
  [check]
  pcb = "my-board.kicad_pcb"              # the board gap_check.py measures
Without it, or without a line of it, the command line must say it, or the script's own default holds.
"""
from __future__ import annotations

import argparse
import tomllib
from dataclasses import dataclass
from pathlib import Path

from creepaware._internal import BESIDE, surface
from creepaware._internal.net_choice import PLANE_NETS

FILE = BESIDE / "creepaware.toml"
KEYS: dict[str, dict[str, type]] = {"route": {"pcb": str, "out": str, "poured": list, "plane_nets": list,
                                              "full_width": list},
                                    "check": {"pcb": str}, "board": {"pollution_degree": int}}


@dataclass(frozen=True)
class Defaults:
    """What one command uses when its options don't say otherwise; None: the project gives no default."""

    pcb: Path | None = None
    out: Path | None = None
    poured: tuple[str, ...] = ()
    full_width: tuple[str, ...] = ()
    degree: int = surface.DEGREE
    plane_nets: tuple[str, ...] = PLANE_NETS


def load(table: str, file: Path = FILE) -> Defaults:
    """Return the defaults of one table of file, empty ones when there is no file.

    Raise ValueError, naming the file, on anything it can't read or doesn't know: a misspelt key would otherwise
    leave its default out without a word.
    """
    if not file.is_file():
        return Defaults()
    try:
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except ValueError as e:   # not TOML, or not UTF-8
        raise ValueError(f"{file}: {e}") from None
    for name, body in data.items():
        if name not in KEYS or not isinstance(body, dict):
            raise ValueError(f"{file}: unknown table or key {name!r} (known tables: {', '.join(KEYS)})")
        for key, value in body.items():
            kind = KEYS[name].get(key)
            if kind is None:
                raise ValueError(f"{file}: unknown key {name}.{key} (known: {', '.join(KEYS[name])})")
            if kind is int:
                if type(value) is not int or value not in surface.GROOVES:   # True is an int as well
                    raise ValueError(f"{file}: {name}.{key} must be one of {', '.join(map(str, surface.GROOVES))}")
                continue
            good = isinstance(value, kind)
            if isinstance(value, list):
                good = good and all(isinstance(v, str) for v in value)
            if not good:
                raise ValueError(f"{file}: {name}.{key} must be a {'list of strings' if kind is list else 'string'}")
    own = data.get(table, {})
    paths = {key: file.parent / own[key] for key in ("pcb", "out") if key in own}
    return Defaults(paths.get("pcb"), paths.get("out"), tuple(own.get("poured", ())),
                    tuple(own.get("full_width", ())),
                    data.get("board", {}).get("pollution_degree", surface.DEGREE),
                    tuple(own.get("plane_nets", PLANE_NETS)))


def add_degree(ap: argparse._ActionsContainer, default: int) -> None:
    """Add --pollution-degree to a command's options."""
    ap.add_argument("--pollution-degree", type=int, choices=surface.GROOVES, default=default, dest="degree",
                    help="how much dirt and damp the board meets (IEC 60664-1): a slot counts from "
                    + ", ".join(f"{mm:g} mm at {n}" for n, mm in surface.GROOVES.items())
                    + " (default: %(default)s). It doesn't change the distances: those are in the board's rules")
