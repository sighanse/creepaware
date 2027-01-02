"""Tests for marked_copy.py: the marks are where the check says, and the copy is otherwise the same board."""
from __future__ import annotations

import itertools
import math
from pathlib import Path
from typing import Any

import pytest

from creepaware._internal import board_files, check_board, demo_board, gap_check, marked_copy, picture
from creepaware._internal.errors import BoardError

pcbnew = pytest.importorskip("pcbnew")
GAP = gap_check.Gap("GND", "A\x1b", "bottom", 6.4, 5.0, 70.0, 60.0,
                    path=((70.0, 60.0, "bottom"), (72.0, 61.0, "bottom")))


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the demo board without its pour, which needs kicad-cli; files beside it are only replaced on demand."""
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path / "out")
    monkeypatch.chdir(tmp_path)   # no creepaware.toml here
    path = tmp_path / "b.kicad_pcb"
    demo_board.make(path)
    made = pcbnew.LoadBoard(str(path))
    for zone in list(made.Zones()):
        made.Delete(zone)
    pcbnew.SaveBoard(str(path), made)
    return path


def marks(path: Path) -> tuple[list[Any], list[str]]:
    """Return the shapes and the texts on the layer of the marks."""
    drawn = [d for d in pcbnew.LoadBoard(str(path)).GetDrawings() if d.GetLayerName() == marked_copy.LAYER]
    return ([d for d in drawn if d.GetClass() == "PCB_SHAPE"],
            [d.GetText() for d in drawn if d.GetClass() == "PCB_TEXT"])


def test_a_mark_is_at_its_place(board: Path, tmp_path: Path) -> None:
    """The circle is as large as the distance asked for, the line is the measured way, and the list has the text."""
    out = tmp_path / "m.kicad_pcb"
    marked_copy.write(board, board, out, [picture.of_gap(GAP, "Too close")])
    shapes, texts = marks(out)
    circle = next(s for s in shapes if s.GetShape() == pcbnew.SHAPE_T_CIRCLE)
    line = next(s for s in shapes if s.GetShape() == pcbnew.SHAPE_T_SEGMENT)
    assert (circle.GetCenter().x / 1e6, circle.GetCenter().y / 1e6, circle.GetRadius() / 1e6) == (70, 60, 6.4)
    assert math.dist(line.GetStart(), line.GetEnd()) / 1e6 == pytest.approx(math.hypot(2, 1))
    assert "1" in texts
    assert any("TOO CLOSE: GND / A\N{REPLACEMENT CHARACTER}, bottom, 5.00 mm of 6.4" in t for t in texts)


def test_numbers_and_list_go_together_and_can_be_read(board: Path, tmp_path: Path) -> None:
    """Each number stands just right of its own circle; the list has the same one and lies right of the board."""
    places = [picture.Problem("First", "one\nmore", 70.0, 60.0, need=6.4), picture.Problem("Second", "two", 70.0, 85.0)]
    out = tmp_path / "m.kicad_pcb"
    marked_copy.write(board, board, out, places)
    made = pcbnew.LoadBoard(str(out))
    drawn = [d for d in made.GetDrawings() if d.GetLayerName() == marked_copy.LAYER and d.GetClass() == "PCB_TEXT"]
    boxes = {d.GetText(): d.GetBoundingBox() for d in drawn}
    for number, title, x, y, r in (("1", "First", 70, 60, 6.4), ("2", "Second", 70, 85, marked_copy.SPOT)):
        assert any(text.startswith(f"{number}  {title}") for text in boxes)
        box = boxes[number]
        assert 0 <= box.GetLeft() / 1e6 - (x + r) < marked_copy.HIGH
        assert box.GetTop() / 1e6 < y < box.GetBottom() / 1e6
    edge = made.GetBoardEdgesBoundingBox()
    rows = sorted((b for text, b in boxes.items() if text not in ("1", "2")), key=lambda b: b.GetTop())
    assert len(rows) == 4
    assert all(row.GetLeft() > edge.GetRight() for row in rows)
    assert all(1.3 < (b.GetTop() - a.GetTop()) / 1e6 / marked_copy.HIGH < 2 for a, b in itertools.pairwise(rows))
    assert edge.GetTop() - 2e6 < rows[0].GetTop() < edge.GetBottom()


def test_places_side_by_side_share_a_number(board: Path, tmp_path: Path) -> None:
    """Two places a letter's height apart would write their numbers over each other; further apart each has its own."""
    for dy, said in ((1.0, {"1, 2"}), (4.0, {"1", "2"})):
        out = tmp_path / f"{dy}.kicad_pcb"
        places = [picture.Problem("A", "a", 70, 60), picture.Problem("B", "b", 70, 60 + dy)]
        marked_copy.write(board, board, out, places)
        assert said == {text for text in marks(out)[1] if text[0].isdigit() and "  " not in text}


def test_marks_are_replaced_and_never_on_copper(board: Path, tmp_path: Path) -> None:
    """A marked copy that is marked again has the new marks only, on the same layer, and the copper is as before."""
    once, twice = tmp_path / "1.kicad_pcb", tmp_path / "2.kicad_pcb"
    marked_copy.write(board, board, once, [picture.of_gap(GAP, "Too close")])
    marked_copy.write(once, once, twice, [])
    shapes, texts = marks(twice)
    assert (shapes, len(texts)) == ([], 1)
    assert "none marked" in texts[0]
    new, old = (pcbnew.LoadBoard(str(p)) for p in (once, board))
    layer = next(k for k in new.GetEnabledLayers().Seq() if new.GetLayerName(k) == marked_copy.LAYER)
    assert not old.IsLayerEnabled(layer)
    assert not pcbnew.IsCopperLayer(layer)
    assert len(list(new.GetDrawings())) - len(list(old.GetDrawings())) == len([*marks(once)[0], *marks(once)[1]])
    assert twice.with_suffix(".kicad_dru").read_bytes() == board.with_suffix(".kicad_dru").read_bytes()


def test_a_layer_of_that_name_that_holds_something_else(board: Path, tmp_path: Path) -> None:
    """Nothing is deleted from a copper layer that happens to have the name; the run stops."""
    b = pcbnew.LoadBoard(str(board))
    b.SetLayerName(pcbnew.F_Cu, marked_copy.LAYER)
    pcbnew.SaveBoard(str(board), b)
    with pytest.raises(BoardError, match="no user layer free"):
        marked_copy.write(board, board, tmp_path / "m.kicad_pcb", [])
    assert not (tmp_path / "m.kicad_pcb").exists()


def test_the_command_marks_what_it_prints(board: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Every place on the screen is in the list; the board itself stays as it was, and the copy measures the same."""
    rules = board.with_suffix(".kicad_dru")
    rules.write_text(rules.read_text(encoding="utf-8").replace("6.4mm", "14mm"), encoding="utf-8")
    before, out = board.read_bytes(), tmp_path / "m.kicad_pcb"

    def told(argv: list[str]) -> list[str]:
        assert check_board.main(argv) == 1
        return [x for x in capsys.readouterr().out.splitlines() if x.startswith(("TOO CLOSE", "accepted"))]

    lines = told([str(board), "--mark", str(out)])
    assert lines
    listed = "\n".join(marks(out)[1])
    assert all(line in listed for line in lines)
    assert board.read_bytes() == before
    assert told([str(out)]) == lines


def test_no_board_is_replaced_unasked(board: Path, tmp_path: Path) -> None:
    """The input never, another board only with --overwrite; a run that stops leaves no old copy behind."""
    other = tmp_path / "other.kicad_pcb"
    other.write_text("mine", encoding="utf-8")
    for argv in ([str(board), "--mark", str(board), "--overwrite"], [str(board), "--mark", str(other)],
                 [str(board), "--overwrite"], [str(board), "--mark", "m.svg"],
                 [str(board), "LINE", "GND", "--mark", str(tmp_path / "m.kicad_pcb")]):
        with pytest.raises(SystemExit) as stop:
            check_board.main(argv)
        assert stop.value.code
    assert other.read_text(encoding="utf-8") == "mine"
    board.with_suffix(".kicad_dru").write_text("(version 1) (rule", encoding="utf-8")
    with pytest.raises(SystemExit):
        check_board.main([str(board), "--mark", str(other), "--overwrite"])
    assert not other.exists()
