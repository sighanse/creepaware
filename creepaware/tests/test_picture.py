"""Tests for picture.py: a well-formed drawing that shows each problem at its place (the board tests need pcbnew)."""
from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from creepaware._internal import board_files, check_board, demo_board, explain, gap_check, json_report, picture
from creepaware._internal.board_model import Pad
from creepaware._internal.geometry import Circle
from creepaware._internal.route_report import open_places
from creepaware._internal.route_signals import main

SVG = "{http://www.w3.org/2000/svg}"


def parsed(drawing: str) -> ET.Element:
    """Return a drawing as XML; it must be well-formed."""
    return ET.fromstring(drawing)  # noqa: S314 (our own drawing)


def words(drawing: str) -> list[str]:
    """Return the lines of text of a drawing."""
    return [t.text or "" for t in parsed(drawing).iter(SVG + "text")]


def test_only_an_svg_file_is_replaced() -> None:
    """--picture board.kicad_pcb would overwrite a board."""
    assert json_report.file_type(".svg")("a/b.svg") == Path("a/b.svg")
    with pytest.raises(argparse.ArgumentTypeError, match=r"\.svg"):
        json_report.file_type(".svg")("board.kicad_pcb")


def test_the_check_draws_what_it_prints(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The pour too near the mains side: each place is numbered at its own spot, and the file is always the same."""
    pytest.importorskip("pcbnew")
    board, file = tmp_path / "b.kicad_pcb", tmp_path / "new" / "p.svg"
    demo_board.make(board, demo_board.CLOSE_X)
    gap_check.fill(board)
    assert check_board.main([str(board), "--picture", str(file)]) == 1
    told = [x for x in capsys.readouterr().out.splitlines() if x.startswith("TOO CLOSE")]
    drawing = file.read_text(encoding="utf-8")
    lines = words(drawing)
    assert told
    for text in told:
        assert text.split(" at (")[0].removeprefix("TOO CLOSE: ") in " ".join(lines)
    assert "Too close" in " ".join(lines)
    check_board.main([str(board), "--picture", str(file)])
    assert file.read_text(encoding="utf-8") == drawing


def test_marks_are_at_the_places_in_the_window(tmp_path: Path) -> None:
    """A problem's circle has the size of the distance asked for and stands in the middle of its close-up."""
    pcbnew = pytest.importorskip("pcbnew")
    path = tmp_path / "b.kicad_pcb"
    demo_board.make(path, demo_board.POUR_X)
    board = pcbnew.LoadBoard(str(path))
    via = pcbnew.PCB_VIA(board)   # its hole is drawn another way than a pad's
    via.SetDrill(pcbnew.FromMM(0.4))
    board.Add(via)
    problem = picture.of_gap(gap_check.Gap("GND", "\x1b<b>&", "bottom", 6.4, 5.0, 10.0, 20.0), "Too close")
    root = parsed(picture.draw(board, "a < b", [problem], []))
    holes = next(p.attrib["d"] for p in root.iter(SVG + "path") if p.get("id") == "h")
    assert "M-0.200,0.000a0.200,0.200 0 1 0 0.400,0" in holes
    window = root.findall(SVG + "svg")[1]
    x, y, w, h = map(float, window.attrib["viewBox"].split())
    circle = window.findall(SVG + "circle")[0].attrib
    assert (float(circle["cx"]), float(circle["cy"]), float(circle["r"])) == (10, 20, 6.4)
    assert x + w / 2 == pytest.approx(10, abs=0.01)
    assert y + h / 2 == pytest.approx(20, abs=0.01)
    assert h > 2 * 6.4


def test_one_place_is_one_problem() -> None:
    """A pad too close on both sides is shown once with both lines; another place, or another net, is its own."""
    one = picture.Problem("T", "top line", 10, 10, 0, 6.0, ("A", "B"))
    under = picture.Problem("T", "bottom line", 10.2, 10, 1, 6.4, ("A", "B"))
    far = picture.Problem("T", "far", 12, 10, 0, 6.0, ("A", "B"))
    other = picture.Problem("T", "other", 10, 10, 0, 6.0, ("A", "C"))
    both, *rest = picture.merged([one, under, far, other])
    assert (both.text, both.layer, both.need) == ("top line\nbottom line", None, 6.4)
    assert rest == [far, other]


def test_many_problems_keep_their_text(tmp_path: Path) -> None:
    """Past the last close-up a problem has its number on the board and its text; none at all is said too."""
    pcbnew = pytest.importorskip("pcbnew")
    path = tmp_path / "b.kicad_pcb"
    demo_board.make(path, demo_board.POUR_X)
    board = pcbnew.LoadBoard(str(path))
    many = [picture.Problem("T", f"text {k}", 100 + k, 100) for k in range(picture.MOST + 3)]
    drawing = picture.draw(board, "x", many, [])
    assert len(parsed(drawing).findall(SVG + "svg")) == picture.MOST + 1
    assert f"{picture.MOST + 3}  T. text {picture.MOST + 2}" in words(drawing)
    assert any("No problem to show" in w for w in words(picture.draw(board, "x", [], [])))


def test_an_open_pad_is_shown_where_the_trouble_is() -> None:
    """The tight place first, else the track in the way, else the pad itself."""
    pad = Pad("A", frozenset({0}), Circle(1, 2, 0.5), 1, 2, "U1", name="3")
    spot = explain.Spot("track", 1, 5, 6, ("pad X", "pad Y"), 1.0, 1.2, 0.5, (0.3, 0.4), ("a", "b"))
    way = explain.InWay("B", "bottom", 7, 8)

    def place(**more: object) -> tuple[float, float, int | None, float, tuple[str, ...]]:
        reason = explain.Reason("A", ("U1.3",), "other_tracks", **more)  # type: ignore[arg-type]
        got, = open_places([reason], [pad])
        return got.x, got.y, got.layer, got.need, got.nets
    assert place(spots=(spot,), nets_in_way=(way,)) == (5, 6, 1, 0.6, ("A",))
    assert place(nets_in_way=(way,)) == (7, 8, 1, 0.0, ("A", "B"))
    assert place() == (1, 2, None, 0.0, ("A",))


def test_the_router_draws_its_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A picture is made only when asked for, and an old one never stays behind."""
    pytest.importorskip("pcbnew")
    board, file = tmp_path / "b.kicad_pcb", tmp_path / "p.svg"
    demo_board.make(board, demo_board.POUR_X)
    monkeypatch.setattr(board_files, "OUT_DIR", tmp_path)
    args = ["--pcb", str(board), "--out", str(tmp_path / "out.kicad_pcb"), "--poured", "--planes", "--no-drc"]
    assert main(args) == 0
    assert list(tmp_path.glob("*.svg")) == []
    file.write_text("old", encoding="utf-8")
    assert main([*args, "--picture", str(file)]) == 0
    assert any("No problem to show" in w for w in words(file.read_text(encoding="utf-8")))
