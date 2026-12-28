"""Tests for json_report.py: the result files of route_signals.py and gap_check.py."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from creepaware import __version__
from creepaware._internal import check_board, demo_board, explain, picture
from creepaware._internal import json_report as jr
from creepaware._internal.board_model import Pad, Route
from creepaware._internal.geometry import Capsule, Circle
from creepaware._internal.route_report import net_report
from creepaware._internal.route_signals import main


def test_only_a_json_file_is_replaced() -> None:
    """--json board.kicad_pcb would overwrite a board."""
    assert jr.json_file("a/b.json") == Path("a/b.json")
    with pytest.raises(argparse.ArgumentTypeError, match=r"\.json"):
        jr.json_file("board.kicad_pcb")


def test_a_report_says_what_it_is(tmp_path: Path) -> None:
    """Every report has the same head; its folder is made; without a path nothing happens."""
    file = tmp_path / "new" / "r.json"
    jr.write(file, "tool", Path("x/b.kicad_pcb"), [], {"n": 1, "net": "Ω"})
    text = file.read_text(encoding="utf-8")
    assert json.loads(text) == {"format": jr.FORMAT, "version": __version__, "tool": "tool",
                                "board": "b.kicad_pcb", "input_id": jr.input_id(Path("x/b.kicad_pcb")), "ok": True,
                                "failed": [], "n": 1, "net": "Ω"}
    jr.write(None, "tool", Path("b"), [], {})
    with pytest.raises(ValueError, match="JSON"):   # NaN is no JSON
        jr.write(file, "tool", Path("b"), [], {"n": float("nan")})
    jr.write(file, "tool", Path("b"), ["too_close"], {})
    assert json.loads(file.read_text(encoding="utf-8"))["ok"] is False


def test_a_line_per_entry() -> None:
    """Lists and tables of entries get a line for each, all else one line; it reads back as it was."""
    data = {"a": [], "nets": {"N 1": {"why": []}, "N2": {"why": [1]}}, "gaps": [{"x": 1}, {"x": "\n"}],
            "flat": {"n": 1}}
    text = jr.layout(data)
    assert json.loads(text) == data
    assert len(text.splitlines()) == 12


def test_the_fingerprint_follows_the_board_and_its_rules(tmp_path: Path) -> None:
    """Another rule file makes another report; the same files give the same one."""
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)", encoding="utf-8")
    before = jr.input_id(board)
    assert before == jr.input_id(board)
    board.with_suffix(".kicad_dru").write_text("(version 1)", encoding="utf-8")
    assert jr.input_id(board) != before


def test_a_brief_report_needs_a_report() -> None:
    """--json-brief alone would do nothing; it is a usage error of both commands."""
    pytest.importorskip("pcbnew")
    for command in (check_board.main, main):
        with pytest.raises(SystemExit) as stop:
            command([*(["b.kicad_pcb"] if command is check_board.main else ["--pcb", "b.kicad_pcb"]), "--json-brief"])
        assert stop.value.code == 2


def test_a_run_that_stops_says_why(tmp_path: Path) -> None:
    """The check gives up on a board without a project file: its report says so, the last run's "ok" is gone."""
    pytest.importorskip("pcbnew")
    board, file = tmp_path / "b.kicad_pcb", tmp_path / "r.json"
    board.write_text("(kicad_pcb)", encoding="utf-8")
    file.write_text('{"ok": true}', encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        check_board.main([str(board), "--json", str(file)])
    assert stop.value.code == 2
    said = json.loads(file.read_text(encoding="utf-8"))
    assert (said["tool"], said["ok"], said["failed"]) == ("gap_check", False, ["stopped"])
    assert "no project file" in said["stopped"]


def test_an_open_net_names_its_pads() -> None:
    """The pads a route could not reach are listed as reference and pad number."""
    pads = [Pad("A", frozenset({0}), Circle(x, 0, 0.5), x, 0, "U1", name=str(x)) for x in (1, 2, 3)]
    route = Route("A", [(0, Capsule(1, 0, 2, 0, 0.1))], [], {0, 1}, [2])
    why = explain.Reason("A", ("U1.3",), "search_limit")
    other = explain.Reason("B", ("U2.1",), "crossing")
    assert net_report(route, pads, [why, other]) == {
        "complete": False, "open_pads": ["U1.3"], "why": [why.data()], "segments": 1, "vias": 0, "length_mm": 1.0}


def test_no_text_of_a_report_can_steer_a_terminal() -> None:
    """A net name may hold an old control code (C1), which JSON lets through: it is spelled out, and reads the same."""
    data = {"net": "A\u009b2J", "ok": "\u2126 5 k\u03a9", "far": "\U000e0041"}
    text = jr.layout(data)
    assert text.replace("\n", "").isprintable()
    assert "\u2126 5 k\u03a9" in text
    assert json.loads(text) == data


def test_a_picture_that_fails_leaves_no_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The run ends without a verdict then, so a report that says "ok" must not lie there."""
    pytest.importorskip("pcbnew")
    board, file = tmp_path / "b.kicad_pcb", tmp_path / "r.json"
    demo_board.make(board)

    def fail(*_args: object) -> None:
        raise OSError("disk full")
    monkeypatch.setattr(picture, "write", fail)
    with pytest.raises(OSError, match="disk full"):
        check_board.main([str(board), "--fill", "--json", str(file), "--picture", str(tmp_path / "p.svg")])
    assert not file.exists()
