"""Compare what the rule reader asks between two pieces of copper with what KiCad's DRC asks, under random rules.

A few boards run with the other tests. For many more, from the folder that holds creepaware/ (about 3 s each):
  python -m creepaware.tests.test_random_rules 0 200     # seeds 0 to 199: a line for each, exit 1 if one is bad
The router may ask for more than KiCad (a rule it can't read in full, the largest creepage rule), never for less. The
distance check takes the same clearance as KiCad.
"""
from __future__ import annotations

import collections
import json
import re
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pcbnew = pytest.importorskip("pcbnew")

from creepaware._internal import board_copper, board_files, gap_check, kicad_cli, rule_probe  # noqa: E402 (after the skip)
from creepaware._internal import kicad_rules as kr  # noqa: E402
from creepaware._internal.board_model import Obstacle  # noqa: E402
from creepaware._internal.board_reader import read_board  # noqa: E402
from creepaware._internal.geometry import bbox  # noqa: E402
from creepaware._internal.router_rules import BoardRules  # noqa: E402
from creepaware.tests import random_rules  # noqa: E402
from creepaware.tests.random_rules import DRILL, NETS, PITCH, SIDE, TRACK, VIA, Pair  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs KiCad's DRC")

ASKED = re.compile(r"\((.*?) ?(?:clearance|creepage|min|hole clearance|hole to hole) ([\d.]+) mm; actual")
NEAR = 1.5e-3   # mm: KiCad prints four decimals and rounds lengths to a nanometre
Said = dict[str, tuple[float, str]]   # kind of violation -> the most KiCad asks (mm), and by which rule or class


def kicad_asks(board: Path, pairs: list[Pair]) -> list[Said]:
    """Return what KiCad's DRC asks of each pair of a board."""
    report = board.with_name("drc.json")
    kicad_cli.drc(board, report, 600).check_returncode()
    place = {uuid: i for i, p in enumerate(pairs) for uuid in (p.first, p.other)}
    out: list[Said] = [{} for _ in pairs]
    for v in json.loads(report.read_text(encoding="utf-8"))["violations"]:
        found, cells = ASKED.search(v["description"]), {place.get(item["uuid"]) for item in v["items"]}
        if found and len(v["items"]) == 2 and len(cells) == 1 and (cell := cells.pop()) is not None:
            out[cell][v["type"]] = max(out[cell].get(v["type"], (0.0, "")), (float(found[2]), found[1]))
    return out


def obstacles(board: Path, pairs: list[Pair]) -> list[list[Obstacle]]:
    """Return what the router sees of the second item of each pair."""
    loaded: Any = pcbnew.LoadBoard(str(board))
    for item in [t for t in loaded.GetTracks() if t.m_Uuid.AsString() in {p.first for p in pairs}]:
        loaded.Delete(item)
    out: list[list[Obstacle]] = [[] for _ in pairs]
    for ob in read_board(loaded).obstacles:
        if ob.kind != "edge":
            x0, y0, x1, y1 = bbox(ob.shape)
            out[int((x0 + x1) / 2 // PITCH) + SIDE * int((y0 + y1) / 2 // PITCH)].append(ob)
    return out


def router_asks(rules: BoardRules, pair: Pair, seen: list[Obstacle]) -> dict[str, float]:
    """Return the gaps (mm) the router keeps from the second item of a pair, by KiCad's kind of violation."""
    out: dict[str, float] = collections.defaultdict(float)
    mover, half = ("via", VIA / 2) if pair.via else ("track", TRACK / 2)
    for ob in seen:
        far, keep = rules.inflate(pair.net, ob, mover), rules.via_keep(pair.net, ob)
        if ob.kind in {"hole", "npth"}:
            out["hole_clearance"] = max(out["hole_clearance"], rules.inflate(pair.net, ob, "track") - TRACK / 2)
            if pair.via:
                out["hole_to_hole"] = max(out["hole_to_hole"], keep - DRILL / 2, far - DRILL / 2)
            continue
        out["clearance"] = max(out["clearance"], rules.air(pair.net, ob, mover) - half)
        out["creepage"] = max(out["creepage"], far - half)
        if pair.via:
            out["hole_clearance"] = max(out["hole_clearance"], far - DRILL / 2, keep - DRILL / 2)
    return out


def misread(book: kr.RuleBook, asked: list[str], pair: Pair, said: Said) -> list[str]:
    """Return the clearance rules that surely fit a pair for the reader, while KiCad applies none: a wrong reading.

    asked: the names of the rules with a plain clearance; KiCad may not show a physical_clearance below the class's.
    """
    if pair.net == pair.other_net or not pair.other_net:
        return []
    others = {"via": "Via", "drawing": "Graphic", "text": "Graphic"}
    kind = "Pad" if pair.kind in random_rules.PADS else others.get(pair.kind, "Track")
    hole = {"tht": 1.0, "npth": 1.0, "via": 0.6}.get(pair.kind, 0.0)
    one = kr.Item(pair.net, "Via" if pair.via else "Track")
    two = kr.Item(pair.other_net, kind, pair.ref, pair.kind in {"tht", "via"}, random_rules.PADS.get(pair.kind, ""),
                  (hole, hole))
    layers = kr.COPPER_LAYERS if pair.via and pair.kind in {"tht", "via"} else (kr.COPPER_LAYERS[pair.layer],)
    sure = [rule.name for rule in book.rules if rule.name in asked and all(
        kr._layer_applies(rule.layer, layer) for layer in layers) and (
            rule.test is None or any(rule.test(a, b, book) is True for a, b in ((one, two), (two, one))))]
    return sure if not said.get("clearance", (0, ""))[1].startswith("rule ") else []


def check_asks_otherwise(board: Path, book: kr.RuleBook, pairs: list[Pair], said: list[Said]) -> Iterator[str]:
    """Yield where the distance check asks another clearance than KiCad.

    It may ask more only by a rule that may fit or not for the reader, and for a text: that has no class to KiCad.
    """
    loaded = board_files.load_board(board)
    things = {thing.m_Uuid.AsString(): board_copper.item_of(thing) for thing in
              [*(pad for part in loaded.GetFootprints() for pad in part.Pads()), *loaded.GetTracks()]}
    for pair, kicad in zip(pairs, said, strict=True):
        if pair.net == pair.other_net or "clearance" not in kicad:
            continue
        one = things[pair.first]
        two = things.get(pair.other) or kr.Item(pair.other_net, "Graphic", plated=False)
        both = pair.via and pair.kind in {"tht", "npth", "via"}   # KiCad may tell of one layer only
        ours = [book.asked_clearance(one, two, layer)
                for layer in (kr.COPPER_LAYERS if both else (kr.COPPER_LAYERS[pair.layer],))]
        asked = kicad["clearance"][0]
        answers = ({r.test(one, two, book), r.test(two, one, book)} for r in book.rules if r.air and r.test)
        unsure = pair.kind == "text" or any(None in a and True not in a for a in answers)
        if not any(abs(mm - asked) <= NEAR or (unsure and mm > asked) for mm, _by in ours):
            yield f"clearance: KiCad {kicad['clearance']}, the check {ours}: {pair}"


def faults(folder: Path, seed: int) -> list[str]:
    """Make the board of a seed in folder; return where the reader asks less than KiCad, or reads a rule wrongly."""
    folder.mkdir(parents=True, exist_ok=True)
    board = folder / "board.kicad_pcb"
    pairs = random_rules.make(board, seed)
    rule_probe.need_accepted(board.with_suffix(".kicad_dru"), board)   # else KiCad would apply none of the rules
    book = gap_check.read_rules(board)
    rules = BoardRules(book, dict.fromkeys(NETS, TRACK))
    text = board.with_suffix(".kicad_dru").read_text(encoding="utf-8")
    asked = re.findall(r'\(rule "(r\d)"(?:(?!\(rule).)*?constraint clearance ', text, re.DOTALL)
    out: list[str] = []
    answers = kicad_asks(board, pairs)
    out += check_asks_otherwise(board, book, pairs, answers)
    for pair, said, seen in zip(pairs, answers, obstacles(board, pairs), strict=True):
        ours = router_asks(rules, pair, seen)
        same = pair.net == pair.other_net
        for kind, (gap, source) in said.items():
            # within one net the physical_ rules are left to the DRC, but for a via at a pad
            if ours[kind] < gap - NEAR and (not same or kind == "hole_to_hole"):
                out.append(f"{kind}: KiCad {gap:g} mm ({source}), the router {ours[kind]:g}: {pair}")
        if not same and gap_check.needed(book, pair.net, pair.other_net) < said.get("creepage", (0.0, ""))[0] - NEAR \
                and not pair.ref:   # rules for one part: beyond_nets() stops the check
            out.append(f"creepage: the check asks less than KiCad's {said['creepage']}: {pair}")
        out += [f"clearance: KiCad doesn't apply rule {name}: {pair}" for name in misread(book, asked, pair, said)]
    return out


@pytest.mark.parametrize("seed", range(6))
def test_never_less_than_kicad(seed: int, tmp_path: Path) -> None:
    """Under random rules the reader asks at least what KiCad's DRC asks, and applies no rule KiCad doesn't."""
    assert faults(tmp_path, seed) == []


def main(start: int, end: int) -> int:
    """Compare the boards of seeds start to end - 1 and print a line for each; return 1 if one is bad."""
    bad = 0
    for seed in range(start, end):
        wrong = faults(board_files.OUT_DIR / "random-rules" / str(seed), seed)
        bad += bool(wrong)
        print(f"{seed}: {len(wrong) or 'ok'}", *wrong[:3], sep="\n    ", flush=True)
    print(f"{bad} of {end - start} boards bad")
    return int(bad > 0)


if __name__ == "__main__":
    raise SystemExit(main(int(sys.argv[1]), int(sys.argv[2])))
