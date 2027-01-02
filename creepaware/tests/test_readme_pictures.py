"""The pictures of the README and the manual show what the commands do."""
from __future__ import annotations

import math
import re
import shutil
from pathlib import Path

import pytest

from creepaware.tests import readme_pictures as rp


@pytest.mark.parametrize("name", [rp.ROUTED, rp.CHECKED, rp.MARKED, rp.SLOT, rp.SPOKES])
def test_a_picture_draws_and_does_nothing_else(name: str) -> None:
    """No script, no event and nothing fetched from elsewhere."""
    text = (rp.FOLDER / name).read_text(encoding="utf-8")
    assert set(re.findall(r"<(\w+)", text)) <= {"svg", "title", "style", "path", "circle", "rect", "g", "text"}
    assert not re.search(r"\bon\w+=|href|url\(|@import|<!", text)
    assert len(text) < 60_000


def test_the_slot_picture_is_up_to_date() -> None:
    """The file is what the script draws: one slot too short for the rule, the other long enough."""
    assert (rp.FOLDER / rp.SLOT).read_text(encoding="utf-8") == rp.slot_picture()
    assert rp.SHORT.way()[2] < rp.SURFACE <= rp.LONG.way()[2]
    assert min(rp.SHORT.air, rp.LONG.air) >= rp.AIR


def test_the_spoke_picture_is_up_to_date() -> None:
    """The file is what the script draws: upright one spoke too few, turned all four."""
    assert (rp.FOLDER / rp.SPOKES).read_text(encoding="utf-8") == rp.spoke_picture()
    assert [len(rp.RELIEF.spokes(turn)) for turn in (0, rp.TURN)] == [3, 4]


@pytest.mark.parametrize("slot", [rp.SHORT, rp.LONG])
def test_check_measures_the_distances_drawn(slot: rp.Slot) -> None:
    """The line drawn round the slot is as long as the way the distance check finds."""
    pcbnew = pytest.importorskip("pcbnew")
    from creepaware._internal import areas, surface
    from creepaware._internal.kicad.convert import taken

    def oval(x: float, r: float, up: float = 0.0) -> areas.Area:
        """Return a circle round (x, 0), or an upright shape with round ends whose centres are up from the middle."""
        poly = pcbnew.SHAPE_POLY_SET()
        poly.NewOutline()
        for k in range(72):   # at most 0.002 mm off a circle
            turn = math.radians(5 * k)
            poly.Append(pcbnew.FromMM(x + r * math.cos(turn)),
                        pcbnew.FromMM(r * math.sin(turn) + math.copysign(up, math.sin(turn))))
        return taken(poly)

    board = areas.rectangle(*(pcbnew.FromMM(v) for v in (-20, -20, 20, 20)))
    area = board.less(oval(0, slot.width / 2, (slot.length - slot.width) / 2))
    one, two = (oval(side * slot.apart / 2, slot.pad) for side in (-1, 1))
    found = surface.Surface(area, 1.6, 1.0).way(one, two, 20.0)
    assert found is not None
    assert found[0] == pytest.approx(slot.way()[2], abs=0.02)


def test_the_demo_picture_shows_the_tracks_route_makes(tmp_path: Path) -> None:
    """Routed again, the demo board has the tracks of the picture; the pour may differ with KiCad's version."""
    pytest.importorskip("pcbnew")
    if not shutil.which("kicad-cli"):
        pytest.skip("needs kicad-cli to fill the pour")
    drawn = (rp.FOLDER / rp.ROUTED).read_text(encoding="utf-8")
    board = rp.routed_demo(tmp_path)
    assert rp.tracks(board) in drawn, "run python -m creepaware.tests.readme_pictures"
    assert rp.links() + rp.pads() in drawn
    assert "After creepaware route" in rp.demo_picture(board)   # the script still draws it


def test_the_mark_picture_shows_the_marked_copy(tmp_path: Path) -> None:
    """Marked again, the copy has the circles, lines, numbers and list of the picture."""
    pytest.importorskip("pcbnew")
    if not shutil.which("kicad-cli"):
        pytest.skip("needs kicad-cli to fill the pour")
    drawn = (rp.FOLDER / rp.MARKED).read_text(encoding="utf-8")
    shapes, rows = rp.on_the_layer(board := rp.marked_demo(tmp_path))
    assert shapes in drawn, "run python -m creepaware.tests.readme_pictures"
    assert len(rows) > 1
    shown = [line for line in rp.mark_picture(board).splitlines() if line.startswith("<text")]
    assert all(line in drawn for line in shown), "run python -m creepaware.tests.readme_pictures"


def test_the_check_picture_shows_what_check_finds(tmp_path: Path) -> None:
    """Measured again, the places, their circles and the figures are those of the picture."""
    pytest.importorskip("pcbnew")
    if not shutil.which("kicad-cli"):
        pytest.skip("needs kicad-cli to fill the pour")
    drawn = (rp.FOLDER / rp.CHECKED).read_text(encoding="utf-8")
    board, gaps = rp.faulty_demo(tmp_path)
    assert len(gaps) > 1
    assert "Place 1, close up" in rp.check_picture(board, gaps)
    assert rp.marks(gaps, 0.25) in drawn, "run python -m creepaware.tests.readme_pictures"
    assert f"{gaps[0].gap:.2f} mm, but the rule requires {gaps[0].need:g} mm" in drawn
