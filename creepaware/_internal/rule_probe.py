"""Ask KiCad whether it takes a board's custom rule file, before anyone trusts a check that depends on it.

One mistake in a .kicad_dru (a unit it doesn't know, the same constraint twice in a rule, an odd comment) makes KiCad 10
drop every rule in the file. kicad-cli says nothing of it and ends with 0, so a DRC without errors would prove nothing.
Here a tiny board with two tracks too close is checked under the same file with one rule more: when KiCad doesn't report
that rule, it dropped the file. It takes about a second, as KiCad gets a settings folder without footprint libraries.
"""
from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Iterator
from functools import cache
from pathlib import Path

from creepaware._internal import kicad_cli, notices
from creepaware._internal.errors import BoardError
from creepaware._internal.kicad_rules import QUOTED

TIMEOUT = 300   # s, one run on the tiny board; a second is normal
PROBE = "creepaware probe"
_RULE = f'\n(rule "{PROBE}" (constraint clearance (min 3mm)))\n'
_HEADER = "(version 1)"
_LAYERS = '(0 "F.Cu" signal) (2 "B.Cu" signal)'
_COPPER_LAYER = re.compile(r'\(\d+ "[^"\\]+\.Cu" (?:signal|power|mixed|jumper)(?: "[^"\\]*")?\)')
# strings first, so that a bracket in one doesn't count; a comment is a whole line
_PIECE = re.compile(rf"{QUOTED}|^[ \t]*#[^\n]*|[()]", re.MULTILINE)


def need_accepted(dru: Path, pcb: Path) -> None:
    """Raise BoardError, naming the rule at fault, when KiCad drops the rules of dru (the rule file of board pcb)."""
    text = dru.read_text(encoding="utf-8")
    layers = " ".join(_COPPER_LAYER.findall(pcb.read_text(encoding="utf-8"))) or _LAYERS
    if fault := _fault(text, layers):
        raise BoardError(f"{dru.name}: KiCad can't read {fault}, and then ignores every rule in the file without a "
                         "word: its DRC would pass whatever the rules require. Correct it; often a distance has no "
                         "unit (3mm, not 3). KiCad says more under Board Setup, Custom Rules, Check Rule Syntax")


@cache
def _fault(text: str, layers: str) -> str:
    """Return what KiCad stumbles over in a rule file, "" when it takes the file or can't be asked."""
    try:
        if _takes(text, layers):
            return ""
        if not _takes(_HEADER, layers):   # not even without the rules: the fault is not theirs
            notices.warn("could not test whether KiCad takes the rule file", "rules")
            return ""
        return _first_fault(text, layers)
    except FileNotFoundError:
        notices.warn("kicad-cli not found, so nothing tells whether KiCad takes the rule file", "rules")
        return ""


def _first_fault(text: str, layers: str) -> str:
    """Return the first form of a refused rule file that KiCad can't read, by halving the file."""
    ends = list(_ends(text))
    good, bad = 0, len(ends) + 1   # KiCad takes the first `good` forms, and not the first `bad` ones (+ 1: the rest)
    while bad - good > 1:
        half = (good + bad) // 2
        if _takes(text[:ends[half - 1]], layers):
            good = half
        else:
            bad = half
    if bad > len(ends):
        return "the end of it"
    if bad == 1:
        return f"its start, which must be {_HEADER}"
    start = ends[bad - 2]
    form = text[start:ends[bad - 1]]   # with the comments before it, as one of them may be the fault
    line = text.count("\n", 0, start + len(form) - len(form.lstrip())) + 1
    name = re.search(r'\(\s*rule\s+("[^"]*"|[^\s()]+)', form)
    return f"rule {name[1] if name else '(no name)'} (from line {line})"


def _ends(text: str) -> Iterator[int]:
    """Yield where each outermost (...) of a rule file ends."""
    depth = 0
    for piece in _PIECE.finditer(text):
        depth += {"(": 1, ")": -1}.get(piece[0], 0)
        if piece[0] == ")" and depth == 0:
            yield piece.end()


def _takes(text: str, layers: str) -> bool:
    """Return whether KiCad applies a rule added at the end of a rule file; FileNotFoundError without kicad-cli."""
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        board, report = folder / "probe.kicad_pcb", folder / "drc.json"
        board.write_text(_board(layers), encoding="utf-8")
        board.with_suffix(".kicad_dru").write_text(text + _RULE, encoding="utf-8")
        run = kicad_cli.drc(board, report, TIMEOUT)
        if run.returncode or not report.is_file():
            return False
        found = json.loads(report.read_text(encoding="utf-8"))["violations"]
    return any(PROBE in v["description"] for v in found)


def _board(layers: str) -> str:
    """Return a .kicad_pcb with those copper layers and two tracks of different nets 0.7 mm apart."""
    return (f'(kicad_pcb (version 20241229) (generator "creepaware") (general (thickness 1.6)) (paper "A4")\n'
            f' (layers {layers} (25 "Edge.Cuts" user))\n (setup (pad_to_mask_clearance 0))\n'
            ' (net 0 "") (net 1 "A") (net 2 "B")\n'
            ' (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts"))\n'
            ' (segment (start 5 10) (end 15 10) (width 0.3) (layer "F.Cu") (net 1))\n'
            ' (segment (start 5 11) (end 15 11) (width 0.3) (layer "F.Cu") (net 2)))\n')
