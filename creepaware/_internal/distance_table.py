"""Write the measured distances of a board as a Markdown file, for the papers that go with a product.

It says what was measured and how, with the nearest place for every two net classes also where all is well, the rules
word for word, and what nothing here has looked at. It is a record, no approval.
"""
from __future__ import annotations

import argparse
import datetime
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from creepaware import __version__
from creepaware._internal import gap_check, json_report
from creepaware._internal.gap_check import CREEPAGE, Gap, Method
from creepaware._internal.kicad import board as kb
from creepaware._internal.nearest import REACH, Row

RECORD = "This is a record of a measurement, not an approval of the board."
ANOTHER = "A later version of the board has another one, and this record isn't about it"
NOT_SEEN = (
    "whether the rules are right: that the distances fit the voltages, the material and the standard",
    "component bodies, screws, washers, heatsinks, dirt",
    f"clearances under {gap_check.LEAST:g} mm, except between two filled zones: KiCad's DRC judges those",
    "a clearance set on a single pad, part or zone in KiCad",
    "net classes no rule requires a distance between: they are in no table here",
)


def add_option(ap: argparse._ActionsContainer) -> None:
    """Add --distances to a command's options."""
    ap.add_argument("--distances", type=json_report.file_type(".md"), metavar="FILE.md",
                    help="write a table of the nearest places too, for every two net classes a rule requires a "
                    "distance between, also where they are far enough; takes several times as long")


def _plain(text: str) -> str:
    """Return a name from the board as Markdown that shows it as it is: no markup, link, table edge or control code."""
    shown = "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)
    return re.sub(r"([\\`*_\[\]<>|&~#!])", r"\\\1", shown)


def _row(r: Row) -> str:
    own = r.between[0].startswith("own pads of ")
    cells = [_plain(r.between[0] if own else " / ".join(r.between)), f"{r.need:g}"]
    if r.place:
        g = r.place
        cells += [f"{g.gap:.2f}" + (" **too close**" if r.close else ""), _plain(f"{g.net} / {g.other}"),
                  f"{g.layer} ({g.x:.1f}, {g.y:.1f})"]
    else:
        cells += [f"more than {r.need * REACH[-1]:g}", "", ""]
    return "| " + " | ".join([*cells, str(r.pairs), _plain(r.rule)]) + " |"


def _table(rows: Sequence[Row]) -> list[str]:
    if not rows:
        return ["No rule requires any."]
    return ["| Between the nets of | Required, mm | Nearest, mm | Nets | Place | Net pairs | Required by |",
            "|---|---|---|---|---|---|---|", *map(_row, rows)]


def _fenced(text: str) -> list[str]:
    """Return a file's text as a block that nothing in it can end."""
    ticks = "`" * max(3, 1 + max(map(len, re.findall("`+", text)), default=0))
    return [ticks + "text", *("".join(c if c.isprintable() or c == "\t" else "\N{REPLACEMENT CHARACTER}" for c in line)
                              for line in text.splitlines()), ticks]


def text(board: Path, rows: Sequence[Row], gaps: Sequence[Gap], how: Method, classes: Mapping[str, Sequence[str]],
         warnings: Sequence[str], pours: str) -> str:
    """Return the file. pours: how the copper zones were filled."""
    bad, fine = [g for g in gaps if not g.part], [g for g in gaps if g.part]
    rules, when = board.with_suffix(".kicad_dru"), datetime.datetime.now().astimezone()
    kicad = kb.build()
    named = [f"- **{_plain(name)}:** {_plain(', '.join(nets)) or 'no net of the board'}"
             for name, nets in classes.items()]
    return "\n".join([
        f"# Distances measured on {_plain(board.name)}", "",
        f"**{len(bad)} place(s) closer than the board's own rules require.** {RECORD}", "",
        f"- Measured on {when:%Y-%m-%d %H:%M} by creepaware {__version__} with KiCad {_plain(kicad)}",
        f"- Fingerprint of the board with its project and rules: `{json_report.input_id(board)}`. {ANOTHER}",
        f"- Copper zones: {pours}",
        f"- {how.text()[0].upper()}{how.text()[1:]}",
        "- Places are KiCad's page coordinates in mm", "",
        "## Creepage, along the surface", "", *_table([r for r in rows if r.kind == CREEPAGE]), "",
        *(["Apart from the own pads of parts that have a rule of their own: those closer are listed further down.", ""]
          if fine else []),
        "## Clearance, through the air", "", *_table([r for r in rows if r.kind != CREEPAGE]), "",
        "## Places too close", "", *(["- " + _plain(gap_check.line(g)) for g in bad] or ["None."]), "",
        "## Accepted: between the own pads of a part that has a rule of its own", "",
        *(["- " + _plain(gap_check.line(g)) for g in fine] or ["None."]), "",
        "## Warnings", "", *(["- " + _plain(w) for w in warnings] or ["None."]), "",
        "## Not looked at", "", *("- " + line for line in NOT_SEEN), "",
        "## Net classes and their nets", "",
        *named, "", f"## The rules: {_plain(rules.name)}", "",
        *_fenced(rules.read_text(encoding="utf-8") if rules.is_file() else ""), ""])
