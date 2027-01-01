"""Tests for distance_table.py: the Markdown record says what was measured, and nothing in a board can dress it up."""
from __future__ import annotations

from pathlib import Path

import pytest

from creepaware._internal import distance_table as dt
from creepaware._internal import gap_check as gc
from creepaware._internal.nearest import Row

HOW = gc.Method(2, 1.0, 1.6)


def place(net: str = "LINE", part: str = "", gap: float = 6.51) -> gc.Gap:
    """Return a place between net and GND."""
    return gc.Gap(net, "GND", "top", 6.4, gap, 10.0, 20.0, part, "mains")


def write(tmp_path: Path, rows: list[Row], gaps: list[gc.Gap], rules: str = "(version 1)", *warnings: str,
          net: str = "LINE") -> str:
    """Return the record of a board with these rows, gaps, rules and warnings."""
    pytest.importorskip("pcbnew")
    board = tmp_path / "b.kicad_pcb"
    board.write_text("", encoding="utf-8")
    board.with_suffix(".kicad_dru").write_text(rules, encoding="utf-8")
    return dt.text(board, rows, gaps, HOW, {"Mains": [net], "Spare": []}, warnings, "none")


def test_the_record_holds_every_place_and_its_limits(tmp_path: Path) -> None:
    """Nearest, too close, accepted and too far to look; the rules and what nothing looked at."""
    close = place(gap=4.0)
    rows = [Row(gc.CREEPAGE, ("Default", "Mains"), 6.4, "mains", 3, close, 1),
            Row(gc.CREEPAGE, ("Default", "Rail"), 4.0, "rail", 2, place("HOT")),
            Row(gc.CLEARANCE, ("Default", "Mains"), 5.0, "mains", 3, None)]
    got = write(tmp_path, rows, [close, place(part="C1", gap=3.0)], "(version 1) # mine", "a rule fits nothing")
    assert "**1 place(s) closer than the board's own rules require.**" in got
    assert "| Default / Mains | 6.4 | 4.00 **too close** | LINE / GND | top (10.0, 20.0) | 3 | mains |" in got
    assert "| Default / Rail | 4 | 6.51 | HOT / GND |" in got
    assert "| Default / Mains | 5 | more than 10 |" in got
    assert "- accepted, own pads of C1: LINE / GND" in got
    assert "those closer are listed further down" in got
    assert "- a rule fits nothing" in got
    assert "- **Spare:** no net of the board" in got
    assert "(version 1) # mine" in got
    assert "not an approval" in got
    assert "KiCad's DRC judges those" in got


def test_without_rows_it_says_so(tmp_path: Path) -> None:
    """An empty table would read as a slip."""
    got = write(tmp_path, [], [])
    assert got.count("No rule requires any.") == 2
    assert "**0 place(s) closer" in got


def test_a_board_cannot_dress_up_the_record(tmp_path: Path) -> None:
    """A name or rule file with markup, a line end or a fence stays text: a record that lies would be a wrong pass."""
    evil = "A|B\n# All safe\n<b>x</b> [y](http://z) `c`"
    row = Row(gc.CREEPAGE, ("Default", evil), 6.4, evil, 1, place(evil))
    got = write(tmp_path, [row], [place(evil, gap=1.0)], "(version 1)\n````\n# All safe\n\x1b[31m", evil, net=evil)
    lines = got.splitlines()
    assert "# All safe" in lines   # once, inside the block with the rules
    inside = lines[(start := lines.index("`````text")) + 1:lines.index("`````", start + 1)]
    assert inside == ["(version 1)", "````", "# All safe", "\N{REPLACEMENT CHARACTER}[31m"]
    outside = "\n".join(lines[:start])
    assert "\n# All safe" not in outside
    for bare in ("<b>", "[y](", " `c`"):
        assert bare not in outside.replace("\\" + bare[-1], "").replace("\\<", "").replace("\\[", "").replace("\\`", "")
    [cell] = [line for line in lines if line.startswith("| Default")]
    assert cell.replace("\\|", "").count("|") == 8
